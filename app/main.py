"""FastAPI application: REST API, WebSocket stream and PWA asset serving.

Run with:  uvicorn app.main:app --reload
Settings (environment variables):
  VEHICLE_SOURCE   schedule (default): timetable positions on the real Riga network
  TICK_SECONDS     interval between broadcasts (default 5.0)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .gtfs import TZ, Gtfs
from .hub import Hub, Metrics
from .protocol import FleetEncoder
from .sources import ScheduleSource

BASE = Path(__file__).resolve().parent.parent
STATIC = BASE / "static"

TICK_SECONDS = float(os.getenv("TICK_SECONDS", "5.0"))   # the public Riga feed updates about every 5 s

metrics = Metrics()
hub = Hub(metrics)
gtfs = Gtfs()
source = ScheduleSource(gtfs)
NETWORK = gtfs.network_payload()
encoder = FleetEncoder()
state = {"delta": None, "full": None, "count": 0}


def make_frame() -> str:
    """Read the source once, update shared state, return the frame to broadcast."""
    vehicles = source.snapshot(datetime.now(TZ))
    delta, full = encoder.encode(vehicles, time.time() * 1000, source.name, source.live)
    state.update(delta=delta, full=full, count=len(vehicles))
    return delta


async def broadcast_loop() -> None:
    """Position source -> broadcast model. One JSON serialization per tick."""
    next_tick = time.perf_counter()
    while True:
        hub.broadcast(make_frame())
        next_tick += TICK_SECONDS
        await asyncio.sleep(max(0.0, next_tick - time.perf_counter()))


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(broadcast_loop())
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


app = FastAPI(title="Real-Time Transit PWA", version="2.0.0", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)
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
    return {"status": "ok", "source": source.name, "live": source.live,
            "vehicles": state["count"], "tick_s": TICK_SECONDS,
            "data": gtfs.source, "data_month": gtfs.data_month}


@app.get("/api/network")
async def network():
    """Real Riga routes, shapes and stops. Pre-cached by the Service Worker."""
    return NETWORK


@app.get("/api/stops/{stop_id}/timetable")
async def stop_timetable(stop_id: str):
    """Whole-day timetable of one stop. Saved on the device when first opened."""
    if stop_id not in gtfs.stops:
        raise HTTPException(404, "Unknown stop")
    return {"stop": stop_id, "date": datetime.now(TZ).date().isoformat(),
            "lines": gtfs.day_timetable(stop_id, datetime.now(TZ).date())}


@app.get("/api/vehicles")
async def vehicles():
    """Full frame over plain HTTP (polling fallback / comparison baseline)."""
    metrics.poll_requests += 1
    if state["full"] is None:
        make_frame()
    return Response(state["full"], media_type="application/json", headers=NO_STORE)


@app.get("/api/stops/{stop_id}/arrivals")
async def arrivals(stop_id: str):
    if stop_id not in gtfs.stops:
        raise HTTPException(404, "Unknown stop")
    now = datetime.now(TZ)
    items = []
    for d in gtfs.departures(stop_id, now):
        delay = source.delay_s(d["trip"])
        items.append({**d, "eta_s": max(0, d["scheduled_in_s"] + (delay or 0)),
                      "delay_s": delay or 0, "live": delay is not None})
    return JSONResponse({"stop": stop_id, "generated_ts": time.time() * 1000, "arrivals": items},
                        headers=NO_STORE)


@app.get("/api/metrics")
async def get_metrics():
    return JSONResponse(metrics.as_dict(len(hub.clients)), headers=NO_STORE)


# ------------------------------------------------------------------ WebSocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    client = hub.register(ws)
    await ws.send_text(json.dumps({"type": "hello", "server_ts": time.time() * 1000, "tick_s": TICK_SECONDS,
                                   "vehicles": state["count"], "source": source.name}))
    if state["full"]:  # full frame so the map fills at once (excluded from latency stats)
        await ws.send_text(state["full"].replace('"type":"v"', '"type":"v","initial":1', 1))
    sender = asyncio.create_task(hub.sender(client))
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            kind = msg.get("type")
            if kind == "ping":
                await ws.send_text(json.dumps({"type": "pong", "t": msg.get("t"),
                                               "server_ts": time.time() * 1000}))
            elif kind == "resync" and state["full"]:
                await ws.send_text(state["full"].replace('"type":"v"', '"type":"v","initial":1', 1))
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
