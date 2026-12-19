"""Static timetable generator.

The timetable is the data a passenger still needs when the connection drops,
so the Service Worker pre-caches it at install time.
"""

from .network import ROUTES, STOPS
from .simulator import AVG_DWELL_S, haversine

SERVICE_START_MIN = 5 * 60 + 30   # 05:30
SERVICE_END_MIN = 23 * 60 + 30    # 23:30


def _fmt(minutes: float) -> str:
    m = int(round(minutes)) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def build_timetables() -> dict[str, list[dict]]:
    """Return {stop_id: [{route, headsign, times: ["HH:MM", ...]}, ...]}."""
    table: dict[str, list[dict]] = {sid: [] for sid in STOPS}
    for r in ROUTES:
        for direction in (1, -1):
            seq = list(r.stops) if direction == 1 else list(reversed(r.stops))
            offsets = [0.0]  # minutes from first stop
            for a, b in zip(seq, seq[1:]):
                d = haversine(STOPS[a][1], STOPS[a][2], STOPS[b][1], STOPS[b][2])
                offsets.append(offsets[-1] + (d / r.cruise_speed_ms + AVG_DWELL_S) / 60)
            departures = range(SERVICE_START_MIN, SERVICE_END_MIN + 1, r.headway_min)
            headsign = STOPS[seq[-1]][0]
            for stop_id, off in zip(seq[:-1], offsets[:-1]):  # no departures at terminus
                table[stop_id].append({
                    "route": r.id,
                    "headsign": headsign,
                    "times": [_fmt(dep + off) for dep in departures],
                })
    return table
