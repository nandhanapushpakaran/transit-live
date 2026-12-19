"""Arrival-time estimators compared in the evaluation (Scenario F).

Fixed before any recorded data was looked at.

Notation: a vehicle is on a scheduled trip. At time t it is at distance x along the
route. The timetable says it should be at x at time T(x). Its delay is d = t - T(x).
For a stop that is n stops ahead, with scheduled arrival S:

  E0  schedule only      : S                                 (what the timetable alone says)
  E1  live delay         : S + d                             (the vehicle keeps its current delay)
  E2  damped live delay  : S + d * exp(-n / H)               (delay shrinks with distance; H fitted
                                                              on the first half of the recording only)
"""

from __future__ import annotations

import bisect
import math


def scheduled_time_at(a: list[int], dep: list[int], m: list[float], dist: float) -> float:
    """Time at which the timetable puts the trip at distance `dist` metres along its shape."""
    if dist <= m[0]:
        return float(a[0])
    if dist >= m[-1]:
        return float(a[-1])
    k = max(bisect.bisect_right(m, dist) - 1, 0)
    if k >= len(m) - 1:
        return float(a[-1])
    span_m = m[k + 1] - m[k]
    if span_m <= 0:
        return float(dep[k])
    return dep[k] + (a[k + 1] - dep[k]) * (dist - m[k]) / span_m


def predict(mode: str, scheduled_arrival_s: float, delay_s: float, stops_ahead: int, horizon: float = 8.0) -> float:
    if mode == "E0":
        return scheduled_arrival_s
    if mode == "E1":
        return scheduled_arrival_s + delay_s
    if mode == "E2":
        return scheduled_arrival_s + delay_s * math.exp(-stops_ahead / horizon)
    raise ValueError(mode)
