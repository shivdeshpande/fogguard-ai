"""Fog planner: before booking, which two-train combination is safest given the fog forecast?

For every first-leg train on the date: forecast visibility along a straight-line route and at
the change station (one Open-Meteo call for all points), expected fog delay from the speed-cap
model, the resulting arrival uncertainty, and the best connection after it with its miss risk
and median arrival at the destination. Uses cached RailRadar searches (1-2 calls when cold).
"""
from __future__ import annotations

from datetime import datetime

from . import data_access as da
from . import fogmodel
from . import livetrip
from . import rail
from . import risk as rk
from . import routing
from . import timeutil as tu

PLANNING_SIGMA_MIN = 10.0  # extra spread for planning a day ahead (no live position yet)


def plan(frm: str, via: str, to: str, day: str, transfer_min: float = 15, max_risk: float = 0.2) -> dict:
    frm, via, to = frm.upper(), via.upper(), to.upper()
    leg1 = rail.trains_between(frm, via, day)
    if not leg1:
        return {"options": [], "note": f"No trains {frm} → {via} on {day}."}

    # One weather call: per train, a few points along its line, plus hourly at the change station.
    routes = {t["id"]: fogmodel.straight_route(t["from"], t["to"], t["dep"], t["arr"], n=4) for t in leg1}
    flat = [p for pts in routes.values() for p in pts]
    hub = da.station(via) or {}
    hub_pt = {"code": via, "lat": hub.get("lat"), "lon": hub.get("lon")}
    forecast_ok = True
    try:
        uniq: dict = {}
        for p in flat + [hub_pt]:
            uniq.setdefault((round(p["lat"], 2), round(p["lon"], 2)), []).append(p)
        reps = [{"lat": k[0], "lon": k[1]} for k in uniq]
        fogmodel.forecast_at_points(reps)
        for rep, (_, members) in zip(reps, uniq.items()):
            for m in members:
                m["hourly"] = rep.get("hourly", [])
                if m.get("eta"):
                    when = tu.parse(m["eta"])
                    near = [v for t, v in m["hourly"] if abs(tu.minutes_between(tu.parse(t), when)) <= 60]
                    m["vis"] = min(near) if near else None
    except Exception:
        forecast_ok = False

    out = []
    onward_cache: dict = {}
    for t in leg1:
        pts = routes[t["id"]]
        model = fogmodel.fog_delay(pts) if forecast_ok and pts else {"minutes": 0.0, "foggy_km": 0, "segments": []}
        arr = tu.parse(t["arr"])
        eta = tu.add_min(arr, model["minutes"])
        vis_arr = pts[-1].get("vis") if pts else None
        sigma = rk.delay_sigma(vis_arr, 0) + PLANNING_SIGMA_MIN
        key = (arr.date().isoformat(), arr.hour >= 15)
        if key not in onward_cache:
            onward_cache[key] = livetrip.onward_options(via, to, arr)
        onward = [{**o, "extra_transfer_min": livetrip.cross_station_min(t["to"], o["from"])}
                  for o in onward_cache[key] if tu.parse(o["dep"]) > arr]
        rows = routing.rank_alternatives(interchange=t["to"], destination=to, service_date=day,
                                         now=datetime.now(tu.IST), eta=eta, sigma_min=sigma,
                                         transfer_min=transfer_min, cancelled=set(), max_risk=max_risk,
                                         trains=onward)
        best = next((r for r in rows if r.get("decision") == "RECOMMEND"), None)
        tightest = min((r for r in rows if r["status"] == "open"), key=lambda r: r["dep"], default=None)
        out.append({
            "inbound": {k: t[k] for k in ("id", "number", "name", "from", "to", "dep", "arr")},
            "fog": {"at_arrival_m": round(vis_arr) if vis_arr is not None else None,
                    "level": rk.fog_level(vis_arr) if vis_arr is not None else None,
                    "expected_delay_min": model["minutes"], "foggy_km": model["foggy_km"]},
            "eta": tu.iso(eta), "sigma_min": round(sigma, 1),
            "best": best and {k: best.get(k) for k in ("train_id", "name", "from", "dep", "arr", "p_miss",
                                                       "extra_transfer_min", "arrival_dist")},
            "first_connection": tightest and {k: tightest.get(k) for k in ("train_id", "name", "dep", "p_miss")},
        })
    out.sort(key=lambda o: (o["best"] is None, (o["best"] or {}).get("arrival_dist", {}).get("p50") or "~"))
    hub_hourly = hub_pt.get("hourly") or []
    return {"from": frm, "via": via, "to": to, "date": day, "forecast": forecast_ok,
            "hub_hourly": [[t, v] for t, v in hub_hourly if t[:10] >= day][:48], "options": out}
