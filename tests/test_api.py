"""Unit and integration tests: pytest -q"""

import json

from fastapi.testclient import TestClient

from app.main import app
from app.network import ROUTES, STOPS
from app.schedule import build_timetables
from app.simulator import Simulator, haversine


def test_simulator_keeps_buses_on_route_and_moving():
    sim = Simulator(buses_per_route=2, seed=1)
    before = {v["id"]: (v["lat"], v["lon"]) for v in sim.snapshot()}
    for _ in range(120):
        sim.step(1.0)
    after = sim.snapshot()
    assert len(after) == 2 * len(ROUTES)
    moved = sum(haversine(*before[v["id"]], v["lat"], v["lon"]) > 50 for v in after)
    assert moved >= len(after) - 1  # nearly every bus moved within 2 minutes
    for bus in sim.buses:
        assert 0 <= bus.s <= sim.geo[bus.route_id].length


def test_buses_turn_back_at_terminus():
    sim = Simulator(buses_per_route=1, seed=2)
    directions = {b.id: {b.direction} for b in sim.buses}
    for _ in range(3600):
        sim.step(1.0)
        for b in sim.buses:
            directions[b.id].add(b.direction)
    assert all(d == {1, -1} for d in directions.values())


def test_timetable_covers_every_non_terminal_stop():
    tt = build_timetables()
    for r in ROUTES:
        for sid in r.stops[:-1]:
            assert any(row["route"] == r.id for row in tt[sid])
    first = tt["CST"][0]["times"]
    assert first[0] == "05:30" and first == sorted(first)


def test_rest_endpoints():
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        net = client.get("/api/network").json()
        assert len(net["routes"]) == len(ROUTES) and len(net["stops"]) == len(STOPS)
        frame = client.get("/api/vehicles")
        assert frame.headers["cache-control"] == "no-store"
        assert frame.json()["type"] == "vehicles"
        assert client.get("/api/stops/VEF/arrivals").status_code == 200
        assert client.get("/api/stops/NOPE/arrivals").status_code == 404


def test_pwa_assets_are_served_correctly():
    with TestClient(app) as client:
        sw = client.get("/sw.js")
        assert sw.status_code == 200
        assert "javascript" in sw.headers["content-type"]
        assert sw.headers["service-worker-allowed"] == "/"
        man = client.get("/manifest.webmanifest")
        assert man.headers["content-type"].startswith("application/manifest+json")
        m = man.json()
        sizes = {i["sizes"] for i in m["icons"]}
        assert {"192x192", "512x512"} <= sizes
        assert any(i.get("purpose") == "maskable" for i in m["icons"])
        assert m["display"] in ("standalone", "fullscreen", "minimal-ui")
        for icon in m["icons"]:
            assert client.get(icon["src"]).status_code == 200
        html = client.get("/").text
        assert 'rel="manifest"' in html


def test_websocket_stream_and_ping():
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            hello = json.loads(ws.receive_text())
            assert hello["type"] == "hello"
            frames = []
            while len(frames) < 2:
                msg = json.loads(ws.receive_text())
                if msg["type"] == "vehicles":
                    frames.append(msg)
            assert frames[1]["seq"] > frames[0]["seq"] or len(frames[0]["vehicles"]) > 0
            ws.send_text(json.dumps({"type": "ping", "t": 123}))
            while True:
                msg = json.loads(ws.receive_text())
                if msg["type"] == "pong":
                    assert msg["t"] == 123
                    break


def test_arrivals_at_terminus_show_onward_direction():
    sim = Simulator(buses_per_route=3, seed=3)
    for _ in range(600):
        sim.step(1.0)
        for a in sim.arrivals("CST", limit=20):
            assert a["headsign"] != "Centrālā stacija"
