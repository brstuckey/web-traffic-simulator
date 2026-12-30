# Web Traffic Simulator
# Copyright (C) 2026 Brian R. Stuckey
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Web Traffic Simulator — control panel + REST API."""

from __future__ import annotations

import re
import socket
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

import network
from engine import LOG_PATH, TrafficEngine

engine = TrafficEngine()
BASE = Path(__file__).resolve().parent


def _repo_url() -> str | None:
    """Public URL of the origin remote, if it's a GitHub repo."""
    try:
        out = subprocess.run(
            ["git", "-C", str(BASE), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        return None
    m = re.match(r"git@github\.com:(.+?)(?:\.git)?$", out)
    if m:
        return "https://github.com/" + m.group(1)
    if out.startswith("https://github.com/"):
        return out.rstrip("/")
    return None


def _git_version() -> dict:
    """Deployed commit info from the app's git repo (best-effort)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(BASE), "log", "-1", "--format=%h%x1f%cI"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        h, when = out.split("\x1f")
        return {"commit": h, "committed": when, "repo": _repo_url()}
    except Exception:
        return {"commit": None, "committed": None, "repo": None}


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
    seeds: list[str] = Field(max_length=5000)


class SpeedBody(BaseModel):
    median_s: float = Field(ge=0, le=600)
    std_s: float = Field(ge=0, le=600)


class BiasBody(BaseModel):
    bias: float = Field(ge=0, le=100)


class WebNetworksBody(BaseModel):
    web: list[str] = Field(max_length=50)


class EgressBody(BaseModel):
    egress: str = Field(max_length=50)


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


@app.get("/api/seeds")
async def get_seeds():
    return {"seeds": engine.seeds}


@app.post("/api/speed")
async def set_speed(b: SpeedBody):
    await engine.set_speed(b.median_s, b.std_s)
    return engine.status()


@app.post("/api/bias")
async def set_bias(b: BiasBody):
    await engine.set_explore_bias(b.bias)
    return engine.status()


@app.post("/api/reset-stats")
async def reset_stats():
    await engine.reset_stats()
    return engine.status()


def _network_status() -> dict:
    """Current network config + detected interfaces + proxy liveness."""
    state = network.load_state()
    proxy_running = False
    try:
        with socket.create_connection(("127.0.0.1", 18080), timeout=1):
            proxy_running = True
    except Exception:
        proxy_running = False
    return {
        "interfaces": network.detect_interfaces(),
        "web": state.web,
        "egress": state.egress,
        "proxy_running": proxy_running,
    }


@app.get("/api/network")
async def get_network():
    return _network_status()


@app.post("/api/network/web")
async def set_web_networks(b: WebNetworksBody, request: Request):
    valid = {i["name"] for i in network.detect_interfaces()}
    web = [w for w in b.web if w in valid]
    if not web:
        return JSONResponse({"error": "need at least one valid network"}, status_code=400)
    state = network.load_state()
    state.web = web
    network.save_state(state)
    # Always allow the caller's IP so they can't lock themselves out.
    admin_ip = request.client.host if request.client else ""
    ok, msg = network.apply_web_firewall(admin_ip)
    return {**_network_status(), "firewall_ok": ok, "firewall": msg}


@app.post("/api/network/egress")
async def set_egress(b: EgressBody):
    valid = {i["name"] for i in network.detect_interfaces()}
    egress = b.egress.strip()
    if egress and egress not in valid:
        return JSONResponse({"error": f"unknown interface: {egress}"}, status_code=400)
    state = network.load_state()
    state.egress = egress
    network.save_state(state)
    # Relaunch the browser so --proxy-server matches the new egress setting.
    await engine.reload_browser()
    return {**_network_status(), "reloaded": True}


@app.get("/api/metrics")
async def get_metrics(window: int = 5):
    return engine.metrics(max(1, min(window, 60)))


@app.get("/api/log")
async def get_log():
    if not LOG_PATH.exists():
        return PlainTextResponse("(no visits logged yet)")
    return FileResponse(
        LOG_PATH, media_type="text/plain", filename="visits.log",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
async def index():
    return FileResponse(
        BASE / "static" / "index.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/favicon.svg")
async def favicon_svg():
    return FileResponse(
        BASE / "static" / "favicon.svg",
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/favicon.png")
async def favicon_png():
    return FileResponse(
        BASE / "static" / "favicon.png",
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )