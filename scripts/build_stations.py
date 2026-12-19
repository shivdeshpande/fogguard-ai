"""Build backend/fogguard/data/stations.json from the open Indian Railways dataset (CC0).

Source: https://github.com/datameet/railways (stations.json, schedules.json). Usage:
    python scripts/build_stations.py stations.json schedules.json
Output: {"CODE": [name, state, lat, lon, halts], ...}
The last field ranks search results: how many trains actually stop there (the schedule also lists
stations a train only passes through, with arrival == departure; those are not counted).
"""
import json
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "backend" / "fogguard" / "data" / "stations.json"


def title(s: str) -> str:
    keep = {"JN", "CANTT", "RD", "SF", "MG", "NH"}
    return " ".join(w if w in keep else w.capitalize() for w in s.split())


def main(src: str, schedules: str) -> None:
    feats = json.load(open(src, encoding="utf-8"))["features"]
    stops: dict[str, int] = {}
    for row in json.load(open(schedules, encoding="utf-8")):
        a, d = row.get("arrival"), row.get("departure")
        if a not in ("None", None) and d not in ("None", None) and a == d:
            continue  # passes through without stopping
        code = (row.get("station_code") or "").upper()
        stops[code] = stops.get(code, 0) + 1
    out = {}
    for f in feats:
        p, g = f["properties"], f.get("geometry")
        if not p.get("code") or not g or not g.get("coordinates"):
            continue
        lon, lat = g["coordinates"][:2]
        out[p["code"].upper()] = [title(p.get("name") or p["code"]), p.get("state") or "", round(lat, 4), round(lon, 4),
                                  stops.get(p["code"].upper(), 0)]
    payload = {"_source": "datameet/railways stations.json (CC0), station coordinates as of 2016", "stations": out}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(out)} stations -> {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
