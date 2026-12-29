"""Web Traffic Simulator — control panel + REST API."""

from __future__ import annotations

import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from engine import LOG_PATH, TrafficEngine

engine = TrafficEngine()
BASE = Path(__file__).resolve().parent


def _git_version() -> dict:
    """Deployed commit info from the app's git repo (best-effort)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(BASE), "log", "-1", "--format=%h%x1f%cI"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        h, when = out.split("\x1f")
        return {"commit": h, "committed": when}
    except Exception:
        return {"commit": None, "committed": None}


VERSION = _git_version()

_version_cache: tuple[float, dict] = (0.0, VERSION)


def get_version() -> dict:
    """Deployed commit info, refreshed from git at most every 15 s."""
    global _version_cache
    now = time.monotonic()
    if now - _version_cache[0] >= 15:
        _version_cache = (now, _git_version())
    return _version_cache[1]


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine.start_metrics()
    yield
    await engine.shutdown()


app = FastAPI(title="Web Traffic Simulator", lifespan=lifespan)


class SessionTarget(BaseModel):
    sessions: int = Field(ge=0, le=200)


class SeedsBody(BaseModel):
    seeds: list[str]


class SpeedBody(BaseModel):
    median_s: float = Field(ge=0, le=600)
    std_s: float = Field(ge=0, le=600)


class BiasBody(BaseModel):
    bias: float = Field(ge=0, le=100)


@app.get("/api/status")
async def get_status():
    return {**engine.status(), "version": get_version()}


@app.post("/api/sessions")
async def set_sessions(t: SessionTarget):
    await engine.set_target(t.sessions)
    return engine.status()


@app.post("/api/pause")
async def pause():
    await engine.pause()
    return engine.status()


@app.post("/api/resume")
async def resume():
    await engine.resume()
    return engine.status()


@app.post("/api/seeds")
async def set_seeds(b: SeedsBody):
    try:
        await engine.set_seeds(b.seeds)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return engine.status()


@app.post("/api/speed")
async def set_speed(b: SpeedBody):
    await engine.set_speed(b.median_s, b.std_s)
    return engine.status()


@app.post("/api/bias")
async def set_bias(b: BiasBody):
    await engine.set_explore_bias(b.bias)
    return engine.status()


@app.get("/api/metrics")
async def get_metrics(window: int = 5):
    return engine.metrics(max(1, min(window, 60)))


@app.get("/api/log")
async def get_log():
    if not LOG_PATH.exists():
        return PlainTextResponse("(no visits logged yet)")
    return FileResponse(LOG_PATH, media_type="text/plain", filename="visits.log")


@app.get("/")
async def index():
    return FileResponse(BASE / "static" / "index.html")