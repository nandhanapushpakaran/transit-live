# PWA audit — 2026-12-17 06:22:38 (chromium 158.0.8127.88)

| Scenario | Measure | Result | Threshold | Verdict |
|---|---|---|---|---|
| A Normal | Browser latency p95 | 6.3 ms | ≤ 500 ms | PASS |
| A Normal | Frames rendered / expected | 1.0 | ≥ 0.95 | |
| A Normal | Buses on map / on server | 302 / 302 | equal | |
| B Offline | Reload with no network | shell from cache, 80 lines, 1655 stops, 302 last-known buses, 30 timetable rows | app usable | PASS |
| B Offline | Time to show offline state (max of 5) | 30.0 ms | ≤ 2000 ms | PASS |
| B Offline | Time to be live again (max of 5) | 45.5 ms | ≤ 5000 ms | |
| B Offline | Silent stall (no offline event): detected / live again | 7756 ms / 1120 ms | ≤ 10000 ms / ≤ 5000 ms | PASS |
| C Install | Chrome installability errors | 0 | 0 | PASS |
| D Cross-device | Device/engine runs passing | 100% | 100% | PASS |

**Hypothesis supported:** True
