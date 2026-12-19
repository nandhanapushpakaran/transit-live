# PWA audit — 2026-12-05 03:05:35 (chromium 158.0.8127.88)

| Scenario | Measure | Result | Threshold | Verdict |
|---|---|---|---|---|
| A Normal | Browser latency p95 | 1.3 ms | ≤ 500 ms | PASS |
| A Normal | Frames rendered / expected | 1.0 | ≥ 0.95 | |
| A Normal | Buses on map / on server | 9 / 9 | equal | |
| B Offline | Reload with no network | shell from cache, 3 lines, 18 stops, 9 last-known buses, 2 timetable rows | app usable | PASS |
| B Offline | Time to show offline state (max of 5) | 10.5 ms | ≤ 2000 ms | PASS |
| B Offline | Time to be live again (max of 5) | 27.3 ms | ≤ 5000 ms | |
| B Offline | Silent stall (no offline event): detected / live again | 4358 ms / 1027 ms | ≤ 7000 ms / ≤ 5000 ms | PASS |
| C Install | Chrome installability errors | 0 | 0 | PASS |
| D Cross-device | Device/engine runs passing | 100% | 100% | PASS |

**Hypothesis supported:** True
