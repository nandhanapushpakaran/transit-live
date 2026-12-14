# Transit Live — Progressive Web App for Real-Time Public Transportation Tracking

Working prototype for the Master's thesis *"Progressive Web App for Real-Time Public Transportation Tracking"*
(Riga Nordic University, 2026). It implements Objective 2 (the prototype) and provides the measurement
tools for Objective 3 (real-time streaming, offline fallback, cross-device installability).

## Live demo

Live:https://transit-live.onrender.com/

Deployed on Render from this repository (see `render.yaml`). Open the link on a phone, tap **Install app**
(Android) or Share → Add to Home Screen (iPhone), then switch on airplane mode and reopen it.
The free plan sleeps when idle; the first visit can take about a minute.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000 in Chrome or Edge. Click any stop to see live arrivals and the timetable.
To test offline mode, open DevTools → Network → choose **Offline**, then reload.
To install it, click **Install app** in the top bar, or use the install icon in the address bar.

Settings (environment variables): `BUSES_PER_ROUTE` (default 3), `TICK_SECONDS` (default 1.0),
`SIM_SPEED` (default 1, e.g. 5 makes buses move 5× faster for demos).
API documentation is generated automatically at http://localhost:8000/docs.

## Architecture (maps to Stage 3 of the research design)

| Research-design component | Implementation | File |
|---|---|---|
| GPS Data Generator | Buses move stop-to-stop with noisy speed, dwell 10–25 s at stops, turn back at termini, ±4 m GPS jitter | `app/simulator.py` |
| WebSocket Broadcast Model (Event Queue) | 1 Hz tick serialized once, pushed to a bounded queue per client (oldest frame dropped for slow clients) | `app/hub.py`, `app/main.py` |
| Client Model (Map State + Cache) | Leaflet map; last frame kept in localStorage; reconnection with exponential back-off; 5 s watchdog | `static/app.js` |
| Offline support | Service Worker: stale-while-revalidate (app shell), network-first + cache fallback (routes, timetable), cache-first (map tiles, max 400), live data never cached | `static/sw.js` |
| Installability | Web App Manifest with 192/512/maskable icons, standalone display; iOS "Add to Home Screen" hint | `static/manifest.webmanifest` |
| Offline Event Injector | Cuts the network on/off repeatedly, and simulates a silent stall | `experiments/pwa_audit.py` (B2, B3) |
| Installability Checker | Chrome's own installability check through the DevTools protocol | `experiments/pwa_audit.py` (C) |

All processing (simulation, ETA prediction, timetable generation, metrics) is in Python. JavaScript is limited to
rendering and the Service Worker (about 300 + 150 lines), because browsers only run Service Workers as JavaScript.

**Note on Reflex:** the thesis draft mentions Reflex for the front end. Reflex compiles to a Next.js/React
application and keeps every UI state on the server through its own WebSocket, so the interface stops working when
that connection drops. That conflicts with the offline requirement. A thin client served by FastAPI keeps the
Python-centric approach and still works offline. This is worth discussing under research question (d).

### REST / WebSocket API

| Endpoint | Purpose |
|---|---|
| `WS /ws` | `hello`, then `vehicles` frames every tick; client may send `ping` (gets `pong`) and `report` (latency samples) |
| `GET /api/network` | routes, shapes and stops (cached offline) |
| `GET /api/timetables` | scheduled departures for every stop (cached offline) |
| `GET /api/vehicles` | latest positions over HTTP (polling baseline) |
| `GET /api/stops/{id}/arrivals` | live ETA prediction |
| `GET /api/metrics` | server counters + client-reported latency |

## Tests and experiments (Stages 4–6)

```bash
pytest -q                                        # 7 unit/integration tests
python -m playwright install chromium firefox webkit   # once
# with the server running:
python experiments/latency_benchmark.py          # Scenario A: WebSocket vs polling (~4 min)
python experiments/pwa_audit.py                  # Scenarios A–D in a real browser (~2 min)
```

Outputs go to `results/`: `latency_summary.md/.json`, `latency_samples.csv` (raw data, one row per frame),
`audit_summary.md`, `audit_report.json` and `screenshots/`.

### Results of the included run (Chromium 158, server and clients on one machine)

**Latency — WebSocket push vs HTTP polling** (9 buses, 1 Hz updates, 30 s per run)

| Mode | Clients | Poll interval | Mean latency (ms) | p95 (ms) | Frames delivered | Avg. data age on screen (ms) | KB/client/min | Requests/client/min |
|---|---|---|---|---|---|---|---|---|
| WebSocket | 1 | – | 0.8 | 1.0 | 100% | 501 | 92 | 0 |
| WebSocket | 10 | – | 1.2 | 1.7 | 100% | 501 | 92 | 0 |
| WebSocket | 50 | – | 2.8 | 5.0 | 100% | 503 | 92 | 0 |
| WebSocket | 100 | – | 6.2 | 15.5 | 100% | 506 | 92 | 0 |
| WebSocket | 200 | – | 9.2 | 17.2 | 100% | 509 | 92 | 0 |
| Polling | 10 | 1 s | 509 | 987 | – | 1009 | 104 | 60 |
| Polling | 10 | 2 s | 532 | 936 | – | 1532 | 52 | 30 |
| Polling | 10 | 5 s | 410 | 664 | – | 2909 | 21 | 12 |

*Avg. data age on screen* is how old the displayed positions are on average, which is what the passenger
experiences. With WebSockets it is set by the 1 s tick alone (~0.5 s). Polling adds up to one extra interval.
Polling every second costs about the same bandwidth as WebSockets but shows data twice as old and needs 60 requests a minute.
Slower polling saves bandwidth but shows data 3–6 times older.

**Browser audit** (`results/audit_summary.md`)

| Scenario | Measure | Result | Threshold | Verdict |
|---|---|---|---|---|
| A Normal | Browser end-to-end latency p95 | 1.3 ms | ≤ 500 ms | PASS |
| B Offline | Reload with no network | app shell, 3 lines, 18 stops, 9 last-known buses and timetable all from cache | app usable | PASS |
| B Offline | Offline state shown / live again (5 cycles, max) | 10.5 ms / ~16 ms | ≤ 2 s / ≤ 5 s | PASS |
| B Offline | Silent stall (socket open, no data, no offline event) | detected 4.4 s, live again 1.0 s | ≤ 7 s / ≤ 5 s | PASS |
| C Install | Chrome installability errors | 0 | 0 | PASS |
| D Cross-device | Desktop, Pixel 7, iPhone 14, Galaxy Tab S4 (Chromium emulation) | 4 / 4 | 100% | PASS |

Your own run will give slightly different numbers. Use the files it produces in the thesis.

## Testing on a real phone

Service Workers only run on **HTTPS** or **localhost**, so opening `http://<your-laptop-ip>:8000` on a phone will
show the map, but offline mode and installation will not work. Options:

1. **Android + USB:** enable USB debugging, open `chrome://inspect` on the laptop → *Port forwarding* 8000 → `localhost:8000`, then open `http://localhost:8000` on the phone.
2. **HTTPS tunnel (Android and iPhone):** `cloudflared tunnel --url http://localhost:8000` (or ngrok) gives a public `https://` address.
3. **Local certificate:** create one with `mkcert`, then run `uvicorn app.main:app --host 0.0.0.0 --ssl-keyfile key.pem --ssl-certfile cert.pem`.

Manual cross-device checklist for Chapter 3:

| Device / browser | Map + live buses | Offline reload | Install | Notes |
|---|---|---|---|---|
| Android Chrome | | | install prompt | |
| iPhone Safari | | | Share → Add to Home Screen | no install prompt on iOS |
| Desktop Chrome / Edge | | | address-bar icon | |
| Desktop Firefox | | | not supported on desktop | |

## Limitations (for the thesis)

- Simulated data: the lines are placed on real Riga locations but are not real Rīgas Satiksme routes, and shapes are straight lines between stops. A GTFS-Realtime adapter would replace `simulator.py`.
- The benchmark runs server and clients on one machine, so network delay is near zero. Mobile networks add tens to hundreds of milliseconds.
- One server process holds all connections. Scaling beyond one instance would need a message broker (e.g. Redis pub/sub).
- Automated cross-device runs emulate devices in Chromium. Firefox and WebKit (Safari engine) runs are attempted automatically when installed, but real-device tests are still needed.
- No authentication or security audit. Production should use HTTPS/WSS (already required by Service Workers).
- Map tiles are cached only for areas already viewed. Unvisited areas appear blank offline.

Map data © OpenStreetMap contributors. Leaflet 1.9.4 (BSD-2) is included in `static/vendor/leaflet`.
