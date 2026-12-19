"""Compact wire format for the vehicle stream.

A naive frame repeats every field name and the long trip id of every vehicle
on every tick. The compact format sends

  add : [key, trip_id, route_id, headsign]   once, when a vehicle first appears
  rows: [key, lat*1e5, lon*1e5, bearing, speed_kmh, status]   only if changed
  del : [key, ...]                           vehicles that left the network

A frame with full=1 contains every vehicle and lets a client (re)start from
scratch. The server sends one on connect, every KEYFRAME_EVERY frames, and on
request ("resync"), so a client that missed a delta (slow network, dropped
frame) recovers within seconds.
"""

from __future__ import annotations

import json

KEYFRAME_EVERY = 12


class FleetEncoder:
    def __init__(self) -> None:
        self.keys: dict[str, int] = {}
        self.next_key = 1
        self.prev: dict[int, tuple] = {}
        self.meta: dict[int, list] = {}
        self.seq = 0

    @staticmethod
    def _row(k: int, v: dict) -> tuple:
        return (k, round(v["lat"] * 1e5), round(v["lon"] * 1e5), int(v["bearing"]),
                int(v["speed_kmh"]), 1 if v["status"] == "at_stop" else 0)

    def encode(self, vehicles: list[dict], ts_ms: float, source: str, live: bool) -> tuple[str, str]:
        """Return (frame to broadcast, full frame for new/resyncing clients)."""
        self.seq += 1
        cur: dict[int, tuple] = {}
        for v in vehicles:
            k = self.keys.get(v["id"])
            if k is None:
                k = self.keys[v["id"]] = self.next_key
                self.next_key += 1
            cur[k] = self._row(k, v)
            if k not in self.meta:
                self.meta[k] = [k, v["id"], v["route"], v["headsign"]]
        gone = [k for k in self.prev if k not in cur]
        new = [k for k in cur if k not in self.prev]
        keyframe = self.seq % KEYFRAME_EVERY == 1
        head = {"type": "v", "seq": self.seq, "ts": ts_ms, "src": source, "live": int(live)}
        full = {**head, "full": 1, "add": [self.meta[k] for k in cur], "rows": list(cur.values()), "del": []}
        if keyframe:
            delta = full
        else:
            changed = [r for k, r in cur.items() if self.prev.get(k) != r]
            delta = {**head, "full": 0, "add": [self.meta[k] for k in new], "rows": changed, "del": gone}
        self.prev = cur
        dump = lambda o: json.dumps(o, separators=(",", ":"))
        return dump(delta), dump(full)
