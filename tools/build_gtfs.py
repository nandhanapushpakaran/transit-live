"""Preprocess the Rīgas satiksme GTFS zip into compact files for the app.

Input : data/riga_gtfs_2026-11.zip  (CC0, https://data.gov.lv, monthly snapshot)
Output: data/network.json.gz  (routes, stops, simplified shapes for the map)
        data/timetable.json.gz (trips with stop times, full shapes, calendar)
"""
import csv, gzip, io, json, math, sys, zipfile
from collections import Counter, defaultdict
import numpy as np

SRC = sys.argv[1] if len(sys.argv) > 1 else "data/riga_gtfs_2026-11.zip"
z = zipfile.ZipFile(SRC)
P = next(n for n in z.namelist() if n.endswith("routes.txt"))[:-len("routes.txt")]

def rows(name):
    with z.open(P + name) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))

def secs(t):
    h, m, s = t.split(":"); return int(h) * 3600 + int(m) * 60 + int(s)

M = 111_320.0
def to_xy(lat, lon): return lon * M * math.cos(math.radians(56.95)), lat * M

def rdp(pts, tol):
    """Douglas-Peucker on an (n,2) metre array; returns kept indices."""
    keep = np.zeros(len(pts), bool); keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1: continue
        p, q = pts[a], pts[b]; d = q - p; L = math.hypot(*d)
        seg = pts[a + 1:b] - p
        dist = np.abs(seg[:, 0] * d[1] - seg[:, 1] * d[0]) / L if L else np.hypot(seg[:, 0], seg[:, 1])
        i = int(np.argmax(dist))
        if dist[i] > tol:
            k = a + 1 + i; keep[k] = True; stack += [(a, k), (k, b)]
    return np.nonzero(keep)[0]

routes = {r["route_id"]: r for r in rows("routes.txt")}
stops = {s["stop_id"]: s for s in rows("stops.txt")}
trips = {t["trip_id"]: t for t in rows("trips.txt")}

# shapes
sh = defaultdict(list)
for r in rows("shapes.txt"):
    sh[r["shape_id"]].append((int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]), float(r["shape_pt_lon"])))
shapes = {}
for k, v in sh.items():
    v.sort(); xy = np.array([to_xy(a, b) for _, a, b in v])
    cum = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(xy, axis=0).T))])
    shapes[k] = (np.array([[a, b] for _, a, b in v]), xy, cum)

# stop_times
st = defaultdict(list)
for r in rows("stop_times.txt"):
    st[r["trip_id"]].append((int(r["stop_sequence"]), r["stop_id"], secs(r["arrival_time"]), secs(r["departure_time"])))

out_trips = []
used_stops = set(); route_dir_shape = defaultdict(Counter)
for tid, seq in st.items():
    t = trips.get(tid)
    if not t or t["shape_id"] not in shapes: continue
    seq.sort(); xy = shapes[t["shape_id"]][1]; cum = shapes[t["shape_id"]][2]
    prev = 0; dists = []
    for _, sid, a, d in seq:
        s = stops[sid]; p = np.array(to_xy(float(s["stop_lat"]), float(s["stop_lon"])))
        dd = np.hypot(*(xy[prev:] - p).T); j = prev + int(np.argmin(dd)); prev = j
        dists.append(round(float(cum[j]), 1))
    used_stops.update(s[1] for s in seq)
    route_dir_shape[(t["route_id"], t["direction_id"])][t["shape_id"]] += 1
    out_trips.append({"id": tid, "r": t["route_id"], "d": t["direction_id"], "sv": t["service_id"],
                      "sh": t["shape_id"], "h": t["trip_headsign"],
                      "s": [x[1] for x in seq], "a": [x[2] for x in seq], "dep": [x[3] for x in seq], "m": dists})

used_shapes = {t["sh"] for t in out_trips}
cal = {c["service_id"]: {"days": [int(c[d]) for d in ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")],
                          "start": c["start_date"], "end": c["end_date"]} for c in rows("calendar.txt")}
cd = defaultdict(list)
for c in rows("calendar_dates.txt"): cd[c["service_id"]].append([c["date"], int(c["exception_type"])])

# map network: main shape per route+direction, simplified (3 m)
net_routes = []
for rid, r in routes.items():
    dirs = []
    for d in ("0", "1"):
        cnt = route_dir_shape.get((rid, d))
        if not cnt: continue
        shid = cnt.most_common(1)[0][0]; ll, xy, cum = shapes[shid]
        keep = rdp(xy, 3.0)
        dirs.append({"dir": d, "shape_id": shid, "shape": [[round(float(ll[i][0]), 5), round(float(ll[i][1]), 5)] for i in keep]})
    if dirs:
        net_routes.append({"id": rid, "short": r["route_short_name"], "name": r["route_long_name"],
                           "type": int(r["route_type"]), "color": "#" + (r["route_color"] or "1f6feb"), "dirs": dirs})
net_stops = [{"id": s, "name": stops[s]["stop_name"], "lat": float(stops[s]["stop_lat"]), "lon": float(stops[s]["stop_lon"])}
             for s in sorted(used_stops)]
info = next(rows("feed_info.txt"), {}) if any(n.endswith("feed_info.txt") for n in z.namelist()) else {}
json.dump({"source": "Rīgas satiksme GTFS, data.gov.lv, CC0", "snapshot": "2026-11", "routes": net_routes, "stops": net_stops},
          gzip.open("data/network.json.gz", "wt", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
json.dump({"trips": out_trips, "calendar": cal, "calendar_dates": cd,
           "shapes": {k: [[round(float(a), 5), round(float(b), 5)] for a, b in shapes[k][0]] for k in used_shapes}},
          gzip.open("data/timetable.json.gz", "wt", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
print(len(net_routes), "routes", len(net_stops), "stops", len(out_trips), "trips", len(used_shapes), "shapes")
