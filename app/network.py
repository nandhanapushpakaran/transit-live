"""Static transit network used by the simulator.

The lines and coordinates are *simulated*: they are placed on real Riga
locations so the map looks plausible, but they do not reproduce the timetable
or exact path of any real Rīgas Satiksme line. Shapes are straight segments
between stops (no road snapping), which is sufficient for a tracking prototype.
"""

from dataclasses import dataclass, field

# stop_id -> (name, lat, lon)
STOPS: dict[str, tuple[str, float, float]] = {
    "CST": ("Centrālā stacija", 56.9465, 24.1210),
    "BRP": ("Brīvības piemineklis", 56.9515, 24.1133),
    "GER": ("Ģertrūdes iela", 56.9560, 24.1220),
    "TAL": ("Tallinas iela", 56.9625, 24.1380),
    "VEF": ("VEF", 56.9708, 24.1588),
    "TEI": ("Teika", 56.9785, 24.1790),
    "JUG": ("Jugla", 56.9872, 24.2100),
    "KRA": ("11. novembra krastmala", 56.9466, 24.1060),
    "AKT": ("Akmens tilts", 56.9440, 24.0985),
    "UZV": ("Uzvaras parks", 56.9395, 24.0860),
    "AGE": ("Āgenskalns", 56.9380, 24.0700),
    "ZAS": ("Zasulauks", 56.9440, 24.0500),
    "IMA": ("Imanta", 56.9550, 23.9950),
    "CTR": ("Centrāltirgus", 56.9435, 24.1185),
    "LAT": ("Latgales priekšpilsēta", 56.9380, 24.1350),
    "DAU": ("Daugavpils iela", 56.9310, 24.1500),
    "RUM": ("Rumbulas iela", 56.9235, 24.1660),
    "KEN": ("Ķengarags", 56.9160, 24.1830),
}


@dataclass(frozen=True)
class RouteDef:
    id: str
    short_name: str
    name: str
    color: str
    stops: tuple[str, ...]
    headway_min: int          # scheduled interval between departures
    cruise_speed_ms: float    # typical moving speed in metres per second
    extra_shape: dict = field(default_factory=dict)


ROUTES: tuple[RouteDef, ...] = (
    RouteDef("L1", "1", "Centrālā stacija – Jugla", "#1f6feb",
             ("CST", "BRP", "GER", "TAL", "VEF", "TEI", "JUG"), 10, 9.0),
    RouteDef("L2", "2", "Centrālā stacija – Imanta", "#d1242f",
             ("CST", "KRA", "AKT", "UZV", "AGE", "ZAS", "IMA"), 12, 10.0),
    RouteDef("L3", "3", "Centrālā stacija – Ķengarags", "#1a7f37",
             ("CST", "CTR", "LAT", "DAU", "RUM", "KEN"), 15, 8.5),
)


def network_payload() -> dict:
    """Serializable description of routes and stops (cached offline by the PWA)."""
    stop_routes: dict[str, list[str]] = {}
    for r in ROUTES:
        for s in r.stops:
            stop_routes.setdefault(s, []).append(r.id)
    return {
        "routes": [
            {
                "id": r.id,
                "short_name": r.short_name,
                "name": r.name,
                "color": r.color,
                "stops": list(r.stops),
                "shape": [[STOPS[s][1], STOPS[s][2]] for s in r.stops],
                "headway_min": r.headway_min,
            }
            for r in ROUTES
        ],
        "stops": [
            {"id": sid, "name": n, "lat": lat, "lon": lon, "routes": stop_routes.get(sid, [])}
            for sid, (n, lat, lon) in STOPS.items()
        ],
    }
