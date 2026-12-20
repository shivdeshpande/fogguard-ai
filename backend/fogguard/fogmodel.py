"""Fog ahead of the train: forecast visibility along the route and the delay it implies.

In dense fog Indian Railways loco pilots run at restricted speed (commonly about 60 km/h,
even with fog-safety devices), so the stretch of track that will be foggy when the train
passes is what turns fog into lateness. Rule of thumb used here, per route segment:

    visibility < 200 m  -> speed capped at 60 km/h   (dense fog)
    visibility < 500 m  -> speed capped at 75 km/h   (thick fog)
    extra minutes = d/v_capped - d/v_normal, where v_normal comes from the timetable

These caps are planning assumptions, not official limits for any particular section.
"""
from __future__ import annotations

import json
import math
import urllib.request
from datetime import datetime

from . import data_access as da
from . import risk as rk
from . import timeutil as tu

DENSE_CAP_KMH = 60.0
THICK_CAP_KMH = 75.0


def km_between(a: dict, b: dict) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def cap_for(vis: float | None, caps: tuple[float, float] = (DENSE_CAP_KMH, THICK_CAP_KMH)) -> float | None:
    if vis is None:
        return None
    if vis < 200:
        return caps[0]
    if vis < 500:
        return caps[1]
    return None


def fog_delay(points: list[dict], caps: tuple[float, float] = (DENSE_CAP_KMH, THICK_CAP_KMH)) -> dict:
    """points: ordered upcoming stops [{code, lat, lon, eta (ISO), vis, km?}].

    Returns {minutes, foggy_km, segments:[{from,to,km,normal_kmh,cap_kmh,extra_min}]}.
    `km` on a point (distance from origin, from the timetable) is used when present,
    otherwise straight-line distance (an underestimate of track length)."""
    segs, total, foggy = [], 0.0, 0.0
    for a, b in zip(points, points[1:]):
        if a.get("km") is not None and b.get("km") is not None and b["km"] > a["km"]:
            km = b["km"] - a["km"]
        else:
            km = km_between(a, b) * 1.15  # track is longer than the crow flies
        hours = tu.minutes_between(tu.parse(a["eta"]), tu.parse(b["eta"])) / 60 if a.get("eta") and b.get("eta") else 0
        normal = min(130.0, max(30.0, km / hours)) if hours > 0 else 70.0
        worst = min(v for v in (a.get("vis"), b.get("vis")) if v is not None) if any(
            v is not None for v in (a.get("vis"), b.get("vis"))) else None
        cap = cap_for(worst, caps)
        extra = max(0.0, km / cap * 60 - km / normal * 60) if cap and cap < normal else 0.0
        if cap:
            foggy += km
        total += extra
        segs.append({"from": a["code"], "to": b["code"], "km": round(km, 1), "normal_kmh": round(normal),
                     "cap_kmh": cap, "vis": worst, "extra_min": round(extra, 1)})
    return {"minutes": round(total, 1), "foggy_km": round(foggy), "segments": segs}


def forecast_at_points(points: list[dict], timeout: float = 8.0) -> list[dict]:
    """Attach the forecast visibility at each point's own ETA (one Open-Meteo call for all points)."""
    pts = [p for p in points if p.get("lat") is not None]
    if not pts:
        return points
    url = ("https://api.open-meteo.com/v1/forecast?latitude=" + ",".join(f"{p['lat']:.4f}" for p in pts)
           + "&longitude=" + ",".join(f"{p['lon']:.4f}" for p in pts)
           + "&hourly=visibility&forecast_days=3&timezone=Asia%2FKolkata")
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        data = json.load(resp)
    if isinstance(data, dict):
        if data.get("error"):
            raise RuntimeError(data.get("reason", "Open-Meteo error"))
        data = [data]
    for p, d in zip(pts, data):
        h = d.get("hourly") or {}
        series = [(tu.parse(t), v) for t, v in zip(h.get("time", []), h.get("visibility", [])) if v is not None]
        p["hourly"] = [[tu.iso(t), v] for t, v in series]
        if p.get("eta") and series:
            when = tu.parse(p["eta"])
            near = [v for t, v in series if abs(tu.minutes_between(t, when)) <= 60]
            p["vis"] = min(near) if near else None
        p["level"] = rk.fog_level(p.get("vis")) if p.get("vis") is not None else None
    return points


def sample(points: list[dict], n: int = 10) -> list[dict]:
    """Keep first, last and evenly spaced points in between (Open-Meteo URL length, readability)."""
    if len(points) <= n:
        return points
    step = (len(points) - 1) / (n - 1)
    idx = sorted({round(i * step) for i in range(n)})
    return [points[i] for i in idx]


def straight_route(frm: str, to: str, dep: str, arr: str, n: int = 4) -> list[dict]:
    """Planner without a live route: points on the line between two stations, times interpolated."""
    a, b = da.station(frm), da.station(to)
    if not a or not b:
        return []
    t0, t1 = tu.parse(dep), tu.parse(arr)
    total_km = km_between(a, b) * 1.15
    out = []
    for i in range(n):
        f = i / (n - 1)
        out.append({"code": frm if i == 0 else to if i == n - 1 else f"{frm}-{to}-{i}",
                    "name": a["name"] if i == 0 else b["name"] if i == n - 1 else "",
                    "lat": a["lat"] + (b["lat"] - a["lat"]) * f, "lon": a["lon"] + (b["lon"] - a["lon"]) * f,
                    "eta": tu.iso(tu.add_min(t0, tu.minutes_between(t0, t1) * f)), "km": total_km * f})
    return out


def worst_hours(hourly: list, start: datetime, end: datetime) -> float | None:
    vals = [v for t, v in hourly if start <= tu.parse(t) <= end]
    return min(vals) if vals else None
