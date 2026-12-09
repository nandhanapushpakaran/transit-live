"""WebSocket broadcast model (event queue).

Every connected client gets a small bounded queue. A tick is serialized to JSON
once and the same string is pushed to every queue. If a client is too slow to
keep up, its oldest frame is dropped instead of letting memory grow: for live
positions only the newest frame matters.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections import deque

from fastapi import WebSocket

QUEUE_SIZE = 2


class Client:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.dropped = 0
        self.connected_at = time.time()


class Metrics:
    def __init__(self) -> None:
        self.started = time.time()
        self.frames_broadcast = 0
        self.messages_sent = 0
        self.bytes_sent = 0
        self.frames_dropped = 0
        self.connections_total = 0
        self.poll_requests = 0
        self.client_latency_ms: deque[float] = deque(maxlen=10_000)
        self.client_rtt_ms: deque[float] = deque(maxlen=10_000)

    @staticmethod
    def _stats(values) -> dict:
        v = sorted(values)
        if not v:
            return {"n": 0}
        pick = lambda q: v[min(len(v) - 1, int(q * len(v)))]
        return {"n": len(v), "mean": round(statistics.fmean(v), 2), "p50": round(pick(0.5), 2),
                "p95": round(pick(0.95), 2), "max": round(v[-1], 2)}

    def as_dict(self, active_clients: int) -> dict:
        return {
            "uptime_s": round(time.time() - self.started, 1),
            "active_clients": active_clients,
            "connections_total": self.connections_total,
            "frames_broadcast": self.frames_broadcast,
            "messages_sent": self.messages_sent,
            "bytes_sent": self.bytes_sent,
            "frames_dropped": self.frames_dropped,
            "poll_requests": self.poll_requests,
            "client_reported_latency_ms": self._stats(self.client_latency_ms),
            "client_reported_rtt_ms": self._stats(self.client_rtt_ms),
        }


class Hub:
    def __init__(self, metrics: Metrics):
        self.clients: set[Client] = set()
        self.metrics = metrics

    def register(self, ws: WebSocket) -> Client:
        c = Client(ws)
        self.clients.add(c)
        self.metrics.connections_total += 1
        return c

    def unregister(self, c: Client) -> None:
        self.clients.discard(c)

    def broadcast(self, message: str) -> None:
        self.metrics.frames_broadcast += 1
        for c in list(self.clients):
            if c.queue.full():
                try:
                    c.queue.get_nowait()
                    c.dropped += 1
                    self.metrics.frames_dropped += 1
                except asyncio.QueueEmpty:
                    pass
            c.queue.put_nowait(message)

    async def sender(self, c: Client) -> None:
        """Drain one client's queue into its socket until it disconnects."""
        try:
            while True:
                msg = await c.queue.get()
                await c.ws.send_text(msg)
                self.metrics.messages_sent += 1
                self.metrics.bytes_sent += len(msg)
        except asyncio.CancelledError:
            raise
        except Exception:  # socket closed mid-send; the receive loop cleans up
            self.unregister(c)
