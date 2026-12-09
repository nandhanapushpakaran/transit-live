"""Scenario A (Normal) — update latency: WebSocket push vs HTTP polling.

Start the server first:   uvicorn app.main:app --port 8000
Then run:                 python experiments/latency_benchmark.py

For each number of concurrent WebSocket clients it measures, per received frame,
  latency_ms = time the client received the frame - time the server generated it
and the share of frames delivered. For HTTP polling at several intervals it
measures the *data age* the user sees (time since the shown positions were
generated) and the bytes transferred, which is the cost that WebSockets avoid.

Note: clients and server run on the same machine, so clocks are shared and
network delay is near zero. Real mobile networks add their own delay on top.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import statistics
import time
from pathlib import Path

import httpx
import websockets

RESULTS = Path(__file__).resolve().parent.parent / "results"


def summarize(values: list[float]) -> dict:
    v = sorted(values)
    if not v:
        return {"n": 0}
    q = lambda p: v[min(len(v) - 1, int(p * len(v)))]
    return {"n": len(v), "mean": round(statistics.fmean(v), 2), "p50": round(q(0.50), 2),
            "p95": round(q(0.95), 2), "p99": round(q(0.99), 2), "max": round(v[-1], 2)}


async def ws_client(url: str, duration: float, samples: list, cid: int, counters: dict):
    async with websockets.connect(url, max_size=None) as ws:
        end = time.time() + duration
        seqs, prev = [], None
        while time.time() < end:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.time()))
            except asyncio.TimeoutError:
                break
            now = time.time() * 1000
            msg = json.loads(raw)
            if msg.get("type") != "vehicles" or msg.get("initial"):
                continue
            counters["bytes"] += len(raw)
            seqs.append(msg["seq"])
            lat = now - msg["server_ts"]
            samples.append((cid, msg["seq"], lat))
            if prev:  # previous frame stayed on screen until now: average its age over that span
                counters["shown"].append(prev[1] + (now - prev[0]) / 2)
            prev = (now, lat)
        if len(seqs) > 1:
            expected = seqs[-1] - seqs[0] + 1
            counters["expected"] += expected
            counters["received"] += len(set(seqs))


async def run_ws(base_ws: str, n_clients: int, duration: float) -> tuple[dict, list]:
    samples: list = []
    counters = {"bytes": 0, "expected": 0, "received": 0, "shown": []}
    await asyncio.gather(*(ws_client(base_ws, duration, samples, i, counters) for i in range(n_clients)))
    lat = [s[2] for s in samples]
    summary = {
        "mode": "websocket", "clients": n_clients, "interval_s": None, "duration_s": duration,
        "latency_ms": summarize(lat),
        "mean_data_age_on_screen_ms": round(statistics.fmean(counters["shown"]), 1) if counters["shown"] else None,
        "delivery_ratio": round(counters["received"] / counters["expected"], 4) if counters["expected"] else None,
        "bytes_per_client_per_min": round(counters["bytes"] / n_clients / duration * 60),
        "requests_per_client_per_min": 0,
    }
    return summary, samples


async def poll_client(http: httpx.AsyncClient, url: str, interval: float, duration: float, samples: list,
                      counters: dict, cid: int):
    end = time.time() + duration
    await asyncio.sleep(interval * (cid % 10) / 10)  # spread clients like real users
    while time.time() < end:
        t0 = time.time()
        r = await http.get(url)
        now = time.time() * 1000
        body = r.content
        counters["bytes"] += len(body) + sum(len(k) + len(v) + 4 for k, v in r.headers.items()) + 120
        counters["requests"] += 1
        frame = json.loads(body)
        samples.append((cid, frame["seq"], now - frame["server_ts"]))
        # Until the next poll the user keeps looking at this frame: sample the age it reaches.
        await asyncio.sleep(max(0.0, interval - (time.time() - t0)))
        counters["age_at_next_poll"].append(time.time() * 1000 - frame["server_ts"])


async def run_poll(base_http: str, n_clients: int, interval: float, duration: float) -> tuple[dict, list]:
    samples: list = []
    counters = {"bytes": 0, "requests": 0, "age_at_next_poll": []}
    async with httpx.AsyncClient(base_url=base_http, timeout=10) as http:
        await asyncio.gather(*(poll_client(http, "/api/vehicles", interval, duration, samples, counters, i)
                               for i in range(n_clients)))
    ages = [s[2] for s in samples]
    # Average age of what is on screen = mean of (age at receipt, age just before next poll).
    shown = [(a + b) / 2 for a, b in zip(ages, counters["age_at_next_poll"])]
    summary = {
        "mode": "polling", "clients": n_clients, "interval_s": interval, "duration_s": duration,
        "latency_ms": summarize(ages),
        "mean_data_age_on_screen_ms": round(statistics.fmean(shown), 1) if shown else None,
        "delivery_ratio": None,
        "bytes_per_client_per_min": round(counters["bytes"] / n_clients / duration * 60),
        "requests_per_client_per_min": round(counters["requests"] / n_clients / duration * 60, 1),
    }
    return summary, samples


async def main(args):
    RESULTS.mkdir(exist_ok=True)
    base_http = args.url.rstrip("/")
    base_ws = base_http.replace("http", "ws", 1) + "/ws"
    async with httpx.AsyncClient() as h:
        health = (await h.get(base_http + "/api/health")).json()
    print(f"Server OK: {health}")

    summaries, rows = [], []
    for n in args.clients:
        print(f"WebSocket  clients={n:<4} duration={args.duration}s ...", flush=True)
        s, samples = await run_ws(base_ws, n, args.duration)
        summaries.append(s)
        rows += [("websocket", n, "", *x) for x in samples]
        print("   ", s["latency_ms"], "delivery", s["delivery_ratio"])
    for interval in args.poll_intervals:
        print(f"Polling    clients={args.poll_clients:<4} interval={interval}s ...", flush=True)
        s, samples = await run_poll(base_http, args.poll_clients, interval, args.duration)
        summaries.append(s)
        rows += [("polling", args.poll_clients, interval, *x) for x in samples]
        print("   ", s["latency_ms"], "on-screen age", s["mean_data_age_on_screen_ms"])

    async with httpx.AsyncClient() as h:
        server_metrics = (await h.get(base_http + "/api/metrics")).json()

    with open(RESULTS / "latency_samples.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["mode", "clients", "poll_interval_s", "client_id", "seq", "latency_ms"])
        w.writerows(rows)
    report = {"server": health, "server_metrics": server_metrics, "results": summaries,
              "generated": time.strftime("%Y-%m-%d %H:%M:%S")}
    (RESULTS / "latency_summary.json").write_text(json.dumps(report, indent=2))

    lines = ["| Mode | Clients | Poll interval | Mean (ms) | p50 | p95 | Max | Delivery | Data age on screen (ms) | KB/client/min | Requests/client/min |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in summaries:
        L = s["latency_ms"]
        age = s.get("mean_data_age_on_screen_ms")
        lines.append(f"| {s['mode']} | {s['clients']} | {s['interval_s'] or '–'} | {L.get('mean')} | {L.get('p50')} | "
                     f"{L.get('p95')} | {L.get('max')} | {s['delivery_ratio'] if s['delivery_ratio'] is not None else '–'} | "
                     f"{age} | {s['bytes_per_client_per_min'] / 1024:.1f} | {s['requests_per_client_per_min']} |")
    (RESULTS / "latency_summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nSaved to {RESULTS}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--clients", type=int, nargs="+", default=[1, 10, 50, 100, 200])
    p.add_argument("--duration", type=float, default=30)
    p.add_argument("--poll-intervals", type=float, nargs="+", default=[1, 2, 5])
    p.add_argument("--poll-clients", type=int, default=10)
    asyncio.run(main(p.parse_args()))
