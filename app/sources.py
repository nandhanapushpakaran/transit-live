"""Vehicle position sources.

Every source returns a list of vehicle dicts with the same fields, so the
broadcast hub and the PWA do not care where positions come from:

  ScheduleSource : where the timetable says each running trip should be now
                   (real network, real timetable; not measured positions).
  Further sources (recorded replay, live feed) plug in through the same
  interface:  .snapshot(now) -> list[dict]  and  .delay_s(trip_id) -> int | None
"""

from __future__ import annotations

from datetime import datetime

from .gtfs import Gtfs


class ScheduleSource:
    name = "schedule"
    live = False

    def __init__(self, gtfs: Gtfs):
        self.gtfs = gtfs

    def snapshot(self, now: datetime) -> list[dict]:
        return self.gtfs.snapshot(now)

    def delay_s(self, trip_id: str) -> int | None:
        return None   # a timetable has no delay information
