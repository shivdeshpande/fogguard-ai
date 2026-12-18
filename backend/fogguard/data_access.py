"""Loads the bundled fixture data (timetable, station guide, replay scenarios)."""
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


def train(train_id: str) -> dict:
    for t in timetable()["trains"]:
        if t["id"] == train_id:
            return t
    raise KeyError(f"Unknown train {train_id}")


def station_name(code: str) -> str:
    return timetable()["stations"].get(code, {}).get("name", code)


def station_guide(code: str) -> dict:
    return load("station_guide.json").get(code, {"in_station": [], "nearby": []})


def scenario(name: str) -> dict:
    return load(f"replay_{name}.json")


def scenario_names() -> list[str]:
    return sorted(p.stem[len("replay_"):] for p in DATA_DIR.glob("replay_*.json"))
