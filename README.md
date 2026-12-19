# Transit Live — Progressive Web App for Riga public transport

Working prototype for the Master's thesis *"Progressive Web App for Real-Time Public Transportation Tracking"*
(Riga Nordic University, 2026). It runs on the **real Rīgas satiksme network** (open GTFS data, CC0) and measures what
live data adds compared with the timetable alone, how much mobile data it needs, and how it behaves offline.

## What is real and what is not

| Part | Source |
|---|---|
| Routes, stops, shapes, timetable (80 routes, 1,655 stops, 12,637 trips) | Rīgas satiksme GTFS, November 2026, https://data.gov.lv (CC0) |
| Vehicle positions shown by default | **Timetable positions**: where the timetable says each running trip should be now. The app says so on screen. They are not measured GPS positions. |
| Live GPS positions | Public feed of the operator, **recorded** for the evaluation (see `tools/record_riga_live.py`). The feed has no published licence; it is used for research only. |

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000 in Chrome or Edge. Click a stop (zoom in to see stops) for arrivals and its timetable.
To test offline mode: open a stop once, then DevTools → Network → Offline, and reload.
Settings (environment variables): `TICK_SECONDS` (default 5, the update rate of the public feed).
API documentation: http://localhost:8000/docs.

## Layout

| Path | Purpose |
|---|---|
| `app/gtfs.py` | Loads the real network and timetable, computes timetable positions, departures and stop timetables |
| `app/sources.py` | Vehicle position sources (timetable source; recorded or live sources use the same interface) |
| `app/protocol.py` | Compact delta stream (short keys, only changed vehicles, periodic full frames, resync) |
| `app/hub.py`, `app/main.py` | WebSocket broadcast hub with bounded per-client queues; REST API |
| `app/eta.py` | Arrival estimators E0 (timetable), E1 (live delay), E2 (damped live delay) |
| `static/` | Client (`app.js`), Service Worker (`sw.js`), manifest, Leaflet |
| `tools/build_gtfs.py` | Converts the GTFS zip in `data/` to the compact files the server loads |
| `experiments/` | `latency_benchmark.py` (latency, data use), `pwa_audit.py` (offline, install, devices) |
| `legacy/` | The first version's simulator (3 invented lines), kept for the record |
| `results/` | Measurements; `results/legacy_simulated_9_buses/` holds the first version's |

## Tests and experiments

```bash
pytest -q tests
uvicorn app.main:app --port 8000 &
python experiments/latency_benchmark.py --clients 1 10 20 30 40
python experiments/pwa_audit.py
```

## Deployment

`render.yaml` deploys the app on Render (free plan; the first visit after idle takes about a minute).
Service Workers need HTTPS, which Render provides.
