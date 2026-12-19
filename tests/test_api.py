"""Tests for the real-network backend (Riga GTFS, timetable-based positions)."""
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.gtfs import TZ, Gtfs
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def g():
    return Gtfs()


NOON = datetime(2026, 12, 16, 12, 0, tzinfo=TZ)  # a Wednesday


def test_network_is_the_real_riga_network(client):
    net = client.get("/api/network").json()
    types = {r["type"] for r in net["routes"]}
    assert types == {"bus", "trolleybus", "tram"}
    assert len(net["routes"]) >= 70 and len(net["stops"]) > 1500
    assert all(r["shapes"] and all(len(p) == 2 for p in r["shapes"][0][:3]) for r in net["routes"])
    assert "CC0" in net["source"]


def _dist_to_polyline_m(pts, lat, lon):
    import numpy as np
    xy = np.column_stack([(pts[:, 1] - lon) * 62500, (pts[:, 0] - lat) * 111320])
    a, b = xy[:-1], xy[1:]
    ab = b - a
    t = np.clip(-(a * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-9), 0, 1)
    proj = a + ab * t[:, None]
    return float(np.hypot(proj[:, 0], proj[:, 1]).min())


def test_vehicles_are_on_their_route_shape(g):
    running = g.running_trips(NOON)
    assert len(running) > 100
    for i, t in running:
        v = g.scheduled_position(i, t)
        pts, _ = g.shapes[g.trips[i]["sh"]]
        assert _dist_to_polyline_m(pts, v["lat"], v["lon"]) < 15   # rounding of coordinates only


def test_many_vehicles_run_at_noon_and_few_at_night(g):
    assert len(g.snapshot(NOON)) > 150
    night = len(g.snapshot(datetime(2026, 12, 16, 3, 0, tzinfo=TZ)))
    assert night < len(g.snapshot(NOON)) / 5


def test_departures_sorted_and_inside_horizon(g):
    stop = next(s for s in g.stops if g.stop_deps.get(s))
    d = g.departures(stop, NOON, limit=10, horizon_s=7200)
    assert d == sorted(d, key=lambda x: x["scheduled_in_s"])
    assert all(0 <= x["scheduled_in_s"] <= 7200 for x in d)


def test_day_timetable_times_are_sorted(g):
    stop = max(g.stops, key=lambda s: len(g.stop_deps.get(s, [])))
    lines = g.day_timetable(stop, NOON.date())
    assert lines
    for ln in lines:
        t = ln["times"]
        wraps = sum(1 for x, y in zip(t, t[1:]) if y < x)   # only the midnight wrap may go backwards
        assert wraps <= 1


def test_rest_endpoints(client):
    assert client.get("/api/health").json()["source"] == "schedule"
    stop = client.get("/api/network").json()["stops"][0]["id"]
    assert client.get(f"/api/stops/{stop}/arrivals").status_code == 200
    assert "lines" in client.get(f"/api/stops/{stop}/timetable").json()
    assert client.get("/api/stops/nope/arrivals").status_code == 404
    v = client.get("/api/vehicles")
    assert v.headers["cache-control"] == "no-store" and v.json()["live"] == 0 and v.json()["full"] == 1


def test_live_data_is_never_cacheable_and_sw_served_from_root(client):
    sw = client.get("/sw.js")
    assert sw.headers["service-worker-allowed"] == "/"
    assert client.get("/manifest.webmanifest").json()["display"] == "standalone"


def test_websocket_delivers_frames_and_pongs(client):
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        got = ws.receive_json()   # the first frame a new client gets is always a full one
        assert got.get("initial") == 1
        assert got["type"] == "v" and got["full"] == 1 and len(got["rows"]) == len(got["add"]) > 0
        ws.send_text(json.dumps({"type": "ping", "t": 123}))
        while True:
            m = ws.receive_json()
            if m["type"] == "pong":
                assert m["t"] == 123
                break


def test_delta_protocol_round_trip():
    """A client that applies the deltas ends with the same fleet as the server's full frame."""
    import json as _json
    from app.protocol import FleetEncoder
    enc = FleetEncoder()
    mk = lambda i, lat: {"id": f"t{i}", "route": "r", "headsign": "h", "lat": lat, "lon": 24.1, "bearing": 10,
                         "speed_kmh": 20, "status": "in_transit"}
    fleet = {}

    def apply(frame):
        f = _json.loads(frame)
        if f["full"]:
            fleet.clear()
        for k, *_ in f["add"]:
            fleet[k] = None
        for r in f["rows"]:
            fleet[r[0]] = tuple(r)
        for k in f["del"]:
            fleet.pop(k, None)
        return f

    d1, _ = enc.encode([mk(1, 56.9), mk(2, 56.91)], 0, "schedule", False)
    apply(d1)
    d2, full2 = enc.encode([mk(1, 56.9), mk(2, 56.92), mk(3, 56.93)], 1, "schedule", False)
    f2 = apply(d2)
    assert f2["full"] == 0 and len(f2["rows"]) == 2          # vehicle 1 did not move: not sent
    d3, full3 = enc.encode([mk(2, 56.92), mk(3, 56.93)], 2, "schedule", False)
    apply(d3)
    assert sorted(fleet) == sorted(r[0] for r in _json.loads(full3)["rows"])
    assert {k: v for k, v in fleet.items()} == {r[0]: tuple(r) for r in _json.loads(full3)["rows"]}


def test_eta_estimators():
    from app.eta import predict, scheduled_time_at
    a, dep, m = [100, 200, 400], [110, 210, 400], [0.0, 1000.0, 3000.0]
    assert scheduled_time_at(a, dep, m, -5) == 100 and scheduled_time_at(a, dep, m, 9999) == 400
    assert scheduled_time_at(a, dep, m, 1000.0) == 210                      # leaving stop 2
    assert abs(scheduled_time_at(a, dep, m, 2000.0) - 305.0) < 1e-6         # halfway to the last stop
    assert predict("E0", 500, 90, 3) == 500
    assert predict("E1", 500, 90, 3) == 590
    assert 500 < predict("E2", 500, 90, 3) < 590
    assert predict("E2", 500, 90, 0) == 590                                  # no damping at the next stop
