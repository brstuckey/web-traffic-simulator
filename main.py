"""Web Traffic Simulator — control panel + REST API."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from engine import TrafficEngine

engine = TrafficEngine()
BASE = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await engine.shutdown()


app = FastAPI(title="Web Traffic Simulator", lifespan=lifespan)


class SessionTarget(BaseModel):
    sessions: int = Field(ge=0, le=200)


@app.get("/api/status")
async def get_status():
    return engine.status()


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


@app.get("/")
async def index():
    return FileResponse(BASE / "static" / "index.html")