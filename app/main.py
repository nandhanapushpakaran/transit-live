"""FastAPI application: REST API, WebSocket stream and PWA asset serving.

Run with:  uvicorn app.main:app --reload
Settings (environment variables):
  BUSES_PER_ROUTE  simulated buses on each line (default 3)
  TICK_SECONDS     interval between GPS updates (default 1.0)
  SIM_SPEED        simulation time multiplier, e.g. 5 = buses move 5x faster (default 1)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .hub import Hub, Metrics
from .network import STOPS, network_payload
from .schedule import build_timetables
from .simulator import Simulator

BASE = Path(__file__).resolve().parent.parent
STATIC = BASE / "static"

BUSES_PER_ROUTE = int(os.getenv("BUSES_PER_ROUTE", "3"))
TICK_SECONDS = float(os.getenv("TICK_SECONDS", "1.0"))
SIM_SPEED = float(os.getenv("SIM_SPEED", "1.0"))

metrics = Metrics()
hub = Hub(metrics)
sim = Simulator(buses_per_route=BUSES_PER_ROUTE)
NETWORK = network_payload()
TIMETABLES = build_timetables()
state = {"seq": 0, "last": None}


def make_frame() -> dict:
    state["seq"] += 1
    return {"type": "vehicles", "seq": state["seq"], "server_ts": time.time() * 1000,
            "vehicles": sim.snapshot()}


async def simulation_loop() -> None:
    """GPS generator -> broadcast model. One JSON serialization per tick."""
    next_tick = time.perf_counter()
    while True:
        sim.step(TICK_SECONDS * SIM_SPEED)
        frame = make_frame()
        state["last"] = frame
        hub.broadcast(json.dumps(frame, separators=(",", ":")))
        next_tick += TICK_SECONDS
        await asyncio.sleep(max(0.0, next_tick - time.perf_counter()))


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(simulation_loop())
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


app = FastAPI(title="Real-Time Transit PWA", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

NO_STORE = {"Cache-Control": "no-store"}


# ------------------------------------------------------------------ PWA shell
@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    # Served from the root so its scope covers the whole app.
    return FileResponse(STATIC / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/manifest.webmanifest", include_in_schema=False)
async def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


# ------------------------------------------------------------------- REST API
@app.get("/api/health")
async def health():
    return {"status": "ok", "vehicles": len(sim.buses), "tick_s": TICK_SECONDS}


@app.get("/api/network")
async def network():
    """Routes and stops. Pre-cached by the Service Worker for offline use."""
    return NETWORK


@app.get("/api/timetables")
async def timetables():
    """Scheduled departures for every stop. Pre-cached for offline use."""
    return TIMETABLES


@app.get("/api/vehicles")
async def vehicles():
    """Latest positions over plain HTTP (polling fallback / comparison baseline)."""
    metrics.poll_requests += 1
    frame = state["last"] or make_frame()
    return JSONResponse(frame, headers=NO_STORE)


@app.get("/api/stops/{stop_id}/arrivals")
async def arrivals(stop_id: str):
    if stop_id not in STOPS:
        raise HTTPException(404, "Unknown stop")
    return JSONResponse({"stop": stop_id, "generated_ts": time.time() * 1000,
                         "arrivals": sim.arrivals(stop_id)}, headers=NO_STORE)


@app.get("/api/metrics")
async def get_metrics():
    return JSONResponse(metrics.as_dict(len(hub.clients)), headers=NO_STORE)


# ------------------------------------------------------------------ WebSocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    client = hub.register(ws)
    await ws.send_text(json.dumps({"type": "hello", "server_ts": time.time() * 1000,
                                   "tick_s": TICK_SECONDS, "vehicles": len(sim.buses)}))
    if state["last"]:  # immediate snapshot so the map fills at once (excluded from latency stats)
        await ws.send_text(json.dumps({**state["last"], "initial": True}, separators=(",", ":")))
    sender = asyncio.create_task(hub.sender(client))
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            kind = msg.get("type")
            if kind == "ping":
                await ws.send_text(json.dumps({"type": "pong", "t": msg.get("t"),
                                               "server_ts": time.time() * 1000}))
            elif kind == "report":
                for v in msg.get("latency_ms", [])[:500]:
                    metrics.client_latency_ms.append(float(v))
                for v in msg.get("rtt_ms", [])[:500]:
                    metrics.client_rtt_ms.append(float(v))
    except (WebSocketDisconnect, json.JSONDecodeError, RuntimeError):
        pass
    finally:
        sender.cancel()
        hub.unregister(client)
