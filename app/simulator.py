"""GPS data generator: moves simulated buses along their routes.

Each bus travels stop to stop with a noisy cruising speed, dwells at stops,
and turns back at the terminus. Reported positions carry GPS jitter, like a
real on-board receiver, so the client has to cope with imperfect data.
"""

from __future__ import annotations

import bisect
import math
import random
import time
from dataclasses import dataclass

from .network import ROUTES, STOPS, RouteDef

EARTH_R = 6_371_000.0
DWELL_RANGE_S = (10.0, 25.0)
GPS_NOISE_M = 4.0
AVG_DWELL_S = sum(DWELL_RANGE_S) / 2


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


class RouteGeometry:
    """Pre-computed cumulative distances so a position is a single number `s`."""

    def __init__(self, route: RouteDef):
        self.route = route
        self.points = [(STOPS[s][1], STOPS[s][2]) for s in route.stops]
        self.cum = [0.0]
        for (a, b), (c, d) in zip(self.points, self.points[1:]):
            self.cum.append(self.cum[-1] + haversine(a, b, c, d))
        self.length = self.cum[-1]
        self.stop_dist = list(self.cum)  # stops sit on the shape vertices

    def locate(self, s: float) -> tuple[float, float, float]:
        """Return (lat, lon, bearing_forward) at distance s along the route."""
        s = max(0.0, min(self.length, s))
        i = min(bisect.bisect_right(self.cum, s) - 1, len(self.points) - 2)
        seg = self.cum[i + 1] - self.cum[i]
        f = 0.0 if seg == 0 else (s - self.cum[i]) / seg
        (a, b), (c, d) = self.points[i], self.points[i + 1]
        return a + (c - a) * f, b + (d - b) * f, bearing(a, b, c, d)


@dataclass
class Bus:
    id: str
    route_id: str
    s: float
    direction: int          # +1 towards last stop, -1 towards first stop
    next_idx: int
    speed: float = 0.0
    dwell: float = 0.0


class Simulator:
    def __init__(self, buses_per_route: int = 3, seed: int | None = 42):
        self.rng = random.Random(seed)
        self.geo = {r.id: RouteGeometry(r) for r in ROUTES}
        self.buses: list[Bus] = []
        self.tick = 0
        for r in ROUTES:
            g = self.geo[r.id]
            for k in range(buses_per_route):
                direction = 1 if k % 2 == 0 else -1
                s = g.length * (k + 0.5) / buses_per_route
                idx = bisect.bisect_right(g.stop_dist, s)
                next_idx = idx if direction == 1 else idx - 1
                next_idx = max(0, min(len(g.stop_dist) - 1, next_idx))
                self.buses.append(Bus(f"{r.id}-{k + 1:02d}", r.id, s, direction, next_idx,
                                      speed=r.cruise_speed_ms))

    # ------------------------------------------------------------------ motion
    def step(self, dt: float) -> None:
        self.tick += 1
        for bus in self.buses:
            g = self.geo[bus.route_id]
            if bus.dwell > 0:
                bus.dwell -= dt
                bus.speed = 0.0
                continue
            target = min(16.0, max(3.0, self.rng.gauss(g.route.cruise_speed_ms, 1.5)))
            bus.speed += (target - bus.speed) * 0.35  # smooth acceleration
            move = bus.speed * dt
            stop_s = g.stop_dist[bus.next_idx]
            if bus.direction * (stop_s - bus.s) <= move:
                bus.s = stop_s
                bus.dwell = self.rng.uniform(*DWELL_RANGE_S)
                last = len(g.stop_dist) - 1
                if bus.direction == 1 and bus.next_idx == last:
                    bus.direction, bus.next_idx = -1, last - 1
                elif bus.direction == -1 and bus.next_idx == 0:
                    bus.direction, bus.next_idx = 1, 1
                else:
                    bus.next_idx += bus.direction
            else:
                bus.s += bus.direction * move

    # ---------------------------------------------------------------- outputs
    def snapshot(self) -> list[dict]:
        out = []
        for bus in self.buses:
            g = self.geo[bus.route_id]
            lat, lon, fwd = g.locate(bus.s)
            # GPS receiver noise (metres -> degrees)
            lat += self.rng.gauss(0, GPS_NOISE_M) / 111_320
            lon += self.rng.gauss(0, GPS_NOISE_M) / (111_320 * math.cos(math.radians(lat)))
            at_stop = bus.dwell > 0
            out.append({
                "id": bus.id,
                "route": bus.route_id,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "bearing": round(fwd if bus.direction == 1 else (fwd + 180) % 360, 1),
                "speed_kmh": round(bus.speed * 3.6, 1),
                "next_stop": g.route.stops[bus.next_idx],
                "headsign": STOPS[g.route.stops[-1 if bus.direction == 1 else 0]][0],
                "status": "at_stop" if at_stop else "in_transit",
            })
        return out

    def arrivals(self, stop_id: str, limit: int = 4) -> list[dict]:
        """Live ETA prediction for buses approaching a stop (simple speed model)."""
        now = time.time()
        result = []
        for bus in self.buses:
            g = self.geo[bus.route_id]
            if stop_id not in g.route.stops:
                continue
            idx = g.route.stops.index(stop_id)
            stop_s = g.stop_dist[idx]
            ahead = bus.direction * (stop_s - bus.s)
            if ahead < 0:
                continue  # already passed in this direction
            between = sum(1 for d in g.stop_dist if bus.direction * (d - bus.s) > 0
                          and bus.direction * (stop_s - d) > 0)
            eta = ahead / g.route.cruise_speed_ms + between * AVG_DWELL_S + max(bus.dwell, 0)
            terminus_idx = len(g.route.stops) - 1 if bus.direction == 1 else 0
            if idx == terminus_idx:
                # The bus ends here and turns back: passengers see it as a departure
                # in the opposite direction after its layover.
                headsign = STOPS[g.route.stops[0 if bus.direction == 1 else -1]][0]
                eta += AVG_DWELL_S
            else:
                headsign = STOPS[g.route.stops[terminus_idx]][0]
            result.append({
                "vehicle": bus.id,
                "route": bus.route_id,
                "headsign": headsign,
                "eta_s": round(eta),
                "arrival_ts": round((now + eta) * 1000),
                "distance_m": round(ahead),
            })
        result.sort(key=lambda r: r["eta_s"])
        return result[:limit]
