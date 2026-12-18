"""Live adapters. Weather comes from Open-Meteo (free, no key). Train feeds are
pluggable: post their updates to the API or the EventBridge bus as events."""
from __future__ import annotations

import json
import urllib.request

from . import data_access as da
from . import timeutil as tu


def fetch_visibility(station: str, timeout: float = 5.0) -> dict | None:
    st = da.timetable()["stations"].get(station)
    if not st:
        return None
    url = ("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
           "&current=visibility,relative_humidity_2m,temperature_2m,weather_code&timezone=Asia%2FKolkata").format(**st)
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        data = json.load(resp)
    cur = data.get("current", {})
    if cur.get("visibility") is None:
        return None
    return {"type": "weather", "source": "weather", "event_id": f"om-{station}-{cur.get('time')}",
            "ts": tu.iso(tu.parse(cur["time"])),
            "payload": {"station": station, "visibility_m": float(cur["visibility"]),
                        "humidity": cur.get("relative_humidity_2m"), "temp_c": cur.get("temperature_2m"),
                        "note": f"Open-Meteo: visibility {cur['visibility']:.0f} m"}}
