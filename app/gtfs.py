"""Real Riga network and timetable, loaded from the preprocessed GTFS files.

Data: Rīgas satiksme GTFS (CC0, data.gov.lv). Built by tools/build_gtfs.py.
This module answers three questions:
  * what does the network look like (routes, stops, shapes)?
  * where should each running trip be right now according to the timetable?
  * when does the next vehicle depart from a stop?
"""

from __future__ import annotations

import bisect
import gzip
import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

DATA = Path(__file__).resolve().parent.parent / "data"
TZ = ZoneInfo("Europe/Riga")
M_LAT = 111_320.0
M_LON = M_LAT * math.cos(math.radians(56.95))
TYPE_NAME = {0: "tram", 3: "bus", 11: "trolleybus"}


def _load(name: str) -> dict:
    with gzip.open(DATA / name, "rt", encoding="utf-8") as f:
        return json.load(f)


def hhmm(sec: int) -> str:
    sec = int(sec) % 86400
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}"


class Gtfs:
    def __init__(self) -> None:
        net = _load("network.json.gz")
        tt = _load("timetable.json.gz")
        self.source = net["source"]
        self.data_month = net["snapshot"]
        self.routes = {r["id"]: r for r in net["routes"]}
        self.stops = {s["id"]: s for s in net["stops"]}
        self.trips = tt["trips"]
        self.calendar = tt["calendar"]
        self.calendar_dates = tt["calendar_dates"]
        self.route_ids = list(self.routes)
        self.route_index = {r: i for i, r in enumerate(self.route_ids)}
        # full shapes: lat/lon arrays and cumulative metres
        self.shapes: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for sid, pts in tt["shapes"].items():
            a = np.array(pts)
            d = np.hypot(np.diff(a[:, 0]) * M_LAT, np.diff(a[:, 1]) * M_LON)
            self.shapes[sid] = (a, np.concatenate([[0.0], np.cumsum(d)]))
        # trips grouped by service, with numpy start/end for fast filtering
        by_service: dict[str, list[int]] = defaultdict(list)
        for i, t in enumerate(self.trips):
            by_service[t["sv"]].append(i)
        self._svc_trips = {
            sv: (np.array(ix), np.array([self.trips[i]["a"][0] for i in ix]),
                 np.array([self.trips[i]["a"][-1] for i in ix]))
            for sv, ix in by_service.items()
        }
        # stop -> sorted departures (dep_sec, trip_idx, position)
        self.stop_deps: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
        for i, t in enumerate(self.trips):
            for k, sid in enumerate(t["s"][:-1]):          # no departures at the terminus
                self.stop_deps[sid].append((t["dep"][k], i, k))
        for v in self.stop_deps.values():
            v.sort()
        # which routes serve each stop
        self.stop_routes: dict[str, set[str]] = defaultdict(set)
        for t in self.trips:
            for sid in t["s"]:
                self.stop_routes[sid].add(t["r"])
        self._svc_cache: dict[date, set[str]] = {}

    # ------------------------------------------------------------ calendar
    def active_services(self, d: date) -> set[str]:
        if d in self._svc_cache:
            return self._svc_cache[d]
        ds = d.strftime("%Y%m%d")
        out = {sv for sv, c in self.calendar.items()
               if c["start"] <= ds <= c["end"] and c["days"][d.weekday()]}
        for sv, ex in self.calendar_dates.items():
            for day, typ in ex:
                if day == ds:
                    (out.add if typ == 1 else out.discard)(sv)
        self._svc_cache[d] = out
        return out

    # ------------------------------------------------------------- network
    def network_payload(self) -> dict:
        return {
            "source": self.source, "snapshot": self.data_month,
            "routes": [{"id": r["id"], "short_name": r["short"], "name": r["name"],
                        "color": r["color"], "type": TYPE_NAME.get(r["type"], "bus"),
                        "shapes": [d["shape"] for d in r["dirs"]]} for r in self.routes.values()],
            "stops": [{"id": s["id"], "name": s["name"], "lat": s["lat"], "lon": s["lon"],
                       "routes": sorted(self.stop_routes.get(s["id"], []))} for s in self.stops.values()],
        }

    # ------------------------------------------------------------ geometry
    def locate(self, shape_id: str, dist: float) -> tuple[float, float, float]:
        pts, cum = self.shapes[shape_id]
        dist = min(max(dist, 0.0), float(cum[-1]))
        i = min(int(np.searchsorted(cum, dist, side="right")) - 1, len(pts) - 2)
        seg = cum[i + 1] - cum[i]
        f = (dist - cum[i]) / seg if seg > 0 else 0.0
        lat = pts[i, 0] + f * (pts[i + 1, 0] - pts[i, 0])
        lon = pts[i, 1] + f * (pts[i + 1, 1] - pts[i, 1])
        dy = (pts[i + 1, 0] - pts[i, 0]) * M_LAT
        dx = (pts[i + 1, 1] - pts[i, 1]) * M_LON
        return float(lat), float(lon), (math.degrees(math.atan2(dx, dy)) + 360) % 360

    # ----------------------------------------------- scheduled positions
    def running_trips(self, now: datetime) -> list[tuple[int, int]]:
        """(trip_idx, seconds since the trip's service-day midnight) for trips running now."""
        now = now.astimezone(TZ)
        out = []
        for back in (0, 1):                       # today, and yesterday's after-midnight trips
            d = now.date() - timedelta(days=back)
            t = (now - datetime(d.year, d.month, d.day, tzinfo=TZ)).total_seconds()
            for sv in self.active_services(d):
                if sv not in self._svc_trips:
                    continue
                ix, st, en = self._svc_trips[sv]
                for i in ix[(st <= t) & (en >= t)]:
                    out.append((int(i), t))
        return out

    def scheduled_position(self, trip_idx: int, t: float) -> dict:
        tr = self.trips[trip_idx]
        a, dep, m = tr["a"], tr["dep"], tr["m"]
        k = max(bisect.bisect_right(a, t) - 1, 0)   # last stop reached
        if k >= len(a) - 1:
            k = len(a) - 2
        if t < dep[k]:
            dist, status, speed = m[k], "at_stop", 0.0
        else:
            span = max(a[k + 1] - dep[k], 1)
            f = min((t - dep[k]) / span, 1.0)
            dist = m[k] + f * (m[k + 1] - m[k])
            status, speed = "in_transit", (m[k + 1] - m[k]) / span * 3.6
        lat, lon, brg = self.locate(tr["sh"], dist)
        return {"id": tr["id"], "route": tr["r"], "lat": round(lat, 5), "lon": round(lon, 5),
                "bearing": round(brg), "speed_kmh": round(speed), "next_stop": tr["s"][k + 1],
                "headsign": tr["h"], "status": status,
                "delay_s": 0}

    def snapshot(self, now: datetime) -> list[dict]:
        return [self.scheduled_position(i, t) for i, t in self.running_trips(now)]

    # ------------------------------------------------------ stop services
    def departures(self, stop_id: str, now: datetime, limit: int = 6, horizon_s: int = 3600) -> list[dict]:
        """Next scheduled departures from a stop."""
        now = now.astimezone(TZ)
        res = []
        for back in (0, 1):
            d = now.date() - timedelta(days=back)
            t = (now - datetime(d.year, d.month, d.day, tzinfo=TZ)).total_seconds()
            svcs = self.active_services(d)
            deps = self.stop_deps.get(stop_id, [])
            j = bisect.bisect_left(deps, (int(t), -1, -1))
            for dep, ti, k in deps[j:]:
                if dep - t > horizon_s:
                    break
                tr = self.trips[ti]
                if tr["sv"] in svcs:
                    res.append({"trip": tr["id"], "route": tr["r"], "headsign": tr["h"],
                                "scheduled_in_s": round(dep - t),
                                "scheduled_ts": round((now.timestamp() + dep - t) * 1000)})
        res.sort(key=lambda r: r["scheduled_in_s"])
        return res[:limit]

    def day_timetable(self, stop_id: str, d: date) -> list[dict]:
        """Whole-day timetable of one stop, grouped by line and direction."""
        svcs = self.active_services(d)
        groups: dict[tuple[str, str], list[int]] = defaultdict(list)
        for dep, ti, _ in self.stop_deps.get(stop_id, []):
            tr = self.trips[ti]
            if tr["sv"] in svcs:
                groups[(tr["r"], tr["h"])].append(dep)
        return [{"route": r, "headsign": h, "times": [hhmm(x) for x in sorted(v)]}
                for (r, h), v in sorted(groups.items(), key=lambda kv: (self.routes[kv[0][0]]["short"], kv[0][1]))]
