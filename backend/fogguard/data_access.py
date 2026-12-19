"""Bundled data: the demo timetable, the all-India station index, station guides, replay scenarios.

Trips carry their own train catalogue (trip["catalog"]): demo trips use the bundled
illustrative timetable; live trips get real services from the rail provider (rail.py).
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"


@lru_cache(maxsize=None)
def load(name: str) -> dict:
    with open(DATA_DIR / name, encoding="utf-8") as f:
        return json.load(f)


def timetable() -> dict:
    return load("timetable.json")


def trains(trip: dict | None = None) -> list[dict]:
    cat = (trip or {}).get("catalog")
    return cat["trains"] if cat else timetable()["trains"]


def train(train_id: str, trip: dict | None = None) -> dict:
    for t in trains(trip):
        if t["id"] == train_id:
            return t
    raise KeyError(f"Unknown train {train_id}")


# ------------------------------------------------------------------ stations

def station_index() -> dict:
    return load("stations.json")["stations"]


def station(code: str) -> dict | None:
    """{code, name, state, lat, lon} from the demo timetable or the all-India index."""
    code = (code or "").upper()
    demo = timetable()["stations"].get(code)
    if demo:
        return {"code": code, "state": "", **demo}
    row = station_index().get(code)
    if row:
        return {"code": code, "name": row[0], "state": row[1], "lat": row[2], "lon": row[3]}
    return None


def station_name(code: str) -> str:
    st = station(code)
    return st["name"] if st else code


def search_stations(q: str, limit: int = 12) -> list[dict]:
    q = (q or "").strip().lower()
    if len(q) < 2:
        return []
    exact, prefix, contains = [], [], []
    for code, (name, state, lat, lon, trains) in station_index().items():
        row = {"code": code, "name": name, "state": state, "_t": trains}
        n = name.lower()
        if code.lower() == q:
            exact.append(row)
        elif n.startswith(q) or code.lower().startswith(q):
            prefix.append(row)
        elif q in n:
            contains.append(row)
    # Busy stations first (trains stopping, from the open dataset), then shorter names.
    prefix.sort(key=lambda r: (-r["_t"], len(r["name"])))
    contains.sort(key=lambda r: (-r["_t"], len(r["name"])))
    return [{k: v for k, v in r.items() if k != "_t"} for r in (exact + prefix + contains)[:limit]]


def station_guide(code: str) -> dict:
    guides = load("station_guide.json")
    if code in guides:
        return guides[code]
    return {**guides["_default"], "generic": True}


def scenario(name: str) -> dict:
    return load(f"replay_{name}.json")


def scenario_names() -> list[str]:
    return sorted(p.stem[len("replay_"):] for p in DATA_DIR.glob("replay_*.json"))
