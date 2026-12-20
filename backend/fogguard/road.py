"""Escape by road: when the rail plan is bad, is a taxi from the change station faster?

The road route comes from Amazon Location Service (geo-routes CalculateRoutes, car).
FogGuard then forecasts visibility along that road at the time the car would pass each
point and slows those stretches down, exactly like the fog-ahead model for trains:

    visibility < 200 m  -> about 35 km/h      (dense fog on a highway)
    visibility < 500 m  -> about 50 km/h      (thick fog)

Fare is a rough range for a one-way outstation sedan (about Rs 12-16 per km plus a driver
allowance). Speeds and fares are planning assumptions; FogGuard never books anything.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime

from . import data_access as da
from . import fogmodel
from . import risk as rk
from . import timeutil as tu

log = logging.getLogger("fogguard.road")

ROAD_CAPS = (35.0, 50.0)       # km/h in dense / thick fog
EXIT_MIN = 20                  # leave the station and find a cab
FARE_PER_KM = (12, 16)         # Rs, one-way outstation sedan
DRIVER_ALLOWANCE = 300
DENSE_NIGHT_WARNING_KM = 30    # this much dense fog at night: say it is not advisable


def _calculate(a: dict, b: dict, depart: datetime) -> dict:
    """Road route from Amazon Location. Returns {km, minutes, line:[[lon,lat],...], source}."""
    import boto3
    client = boto3.client("geo-routes", region_name=os.environ.get("MAP_REGION") or os.environ.get("AWS_REGION", "us-east-1"))
    kw = {"Origin": [a["lon"], a["lat"]], "Destination": [b["lon"], b["lat"]], "TravelMode": "Car",
          "LegGeometryFormat": "Simple"}
    if depart > datetime.now(tu.IST):
        kw["DepartureTime"] = depart.isoformat(timespec="seconds")
    else:
        kw["DepartNow"] = True
    resp = client.calculate_routes(**kw)
    route = resp["Routes"][0]
    line = []
    for leg in route["Legs"]:
        line += (leg.get("Geometry") or {}).get("LineString") or []
    return {"km": route["Summary"]["Distance"] / 1000.0, "minutes": route["Summary"]["Duration"] / 60.0,
            "line": line, "source": "Amazon Location Service"}


def _estimate(a: dict, b: dict) -> dict:
    """Fallback without Amazon Location: straight line x1.3 at 55 km/h."""
    km = fogmodel.km_between(a, b) * 1.3
    return {"km": km, "minutes": km / 55 * 60, "line": [[a["lon"], a["lat"]], [b["lon"], b["lat"]]],
            "source": "estimate (straight line)"}


def _points_along(line: list, km_total: float, minutes: float, depart: datetime, n: int = 8) -> list[dict]:
    """n points spread along the road, each with the time the car passes it."""
    if len(line) < 2:
        return []
    cum = [0.0]
    for p, q in zip(line, line[1:]):
        cum.append(cum[-1] + fogmodel.km_between({"lat": p[1], "lon": p[0]}, {"lat": q[1], "lon": q[0]}))
    geo_total = cum[-1] or 1.0
    out, j = [], 0
    for i in range(n):
        target = geo_total * i / (n - 1)
        while j < len(cum) - 2 and cum[j + 1] < target:
            j += 1
        lon, lat = line[j] if cum[j + 1] == cum[j] else [
            line[j][k] + (line[j + 1][k] - line[j][k]) * (target - cum[j]) / (cum[j + 1] - cum[j]) for k in (0, 1)]
        f = target / geo_total
        out.append({"code": f"R{i}", "lat": lat, "lon": lon, "km": km_total * f,
                    "eta": tu.iso(tu.add_min(depart, minutes * f))})
    return out


def plan(origin_code: str, dest_code: str, ready_at: datetime, rail_p50: str | None = None,
         rail_no_connection: float = 0.0, rail_name: str | None = None) -> dict:
    """Taxi from `origin_code` (ready to leave at `ready_at`) to `dest_code`, fog-adjusted,
    compared with the rail plan's median arrival."""
    a, b = da.station(origin_code), da.station(dest_code)
    if not a or not b:
        raise ValueError("Unknown station for the road option")
    depart = tu.add_min(ready_at, EXIT_MIN)
    try:
        base = _calculate(a, b, depart)
    except Exception as e:  # no AWS credentials locally, or the service is unavailable
        log.warning("Amazon Location route failed, using estimate: %s", e)
        base = _estimate(a, b)

    pts = _points_along(base["line"], base["km"], base["minutes"], depart)
    fog = {"minutes": 0.0, "foggy_km": 0, "dense_km": 0.0, "segments": []}
    if pts:
        try:
            fogmodel.forecast_at_points(pts)
            for p in pts:
                p.pop("hourly", None)
            fog = fogmodel.fog_delay(pts, caps=ROAD_CAPS)
            fog["dense_km"] = round(sum(s["km"] for s in fog["segments"] if s.get("vis") is not None and s["vis"] < 200))
        except Exception as e:
            log.warning("road fog forecast failed: %s", e)

    drive = base["minutes"] + fog["minutes"]
    arrive = tu.add_min(depart, drive)
    fare = [round(base["km"] * FARE_PER_KM[0] + DRIVER_ALLOWANCE, -2), round(base["km"] * FARE_PER_KM[1] + DRIVER_ALLOWANCE, -2)]
    night = any(tu.parse(p["eta"]).hour >= 22 or tu.parse(p["eta"]).hour < 6 for p in pts) if pts else False

    gain = tu.minutes_between(arrive, tu.parse(rail_p50)) if rail_p50 else None
    risky_drive = night and fog["dense_km"] >= DENSE_NIGHT_WARNING_KM
    if rail_p50 is None or rail_no_connection >= 0.5:
        verdict = "road" if not risky_drive else "road_risky"
        why = "No dependable train tonight; the road is the way out."
    elif gain is not None and gain >= 90:
        verdict = "road" if not risky_drive else "road_risky"
        why = f"A taxi would get you there about {tu.fmt_duration(gain)} earlier than the train plan."
    else:
        verdict = "train"
        why = ("The train plan arrives sooner." if gain is None or gain < 0 else
               f"A taxi saves only about {tu.fmt_duration(gain)}, not worth the cost and the night drive.")
    if risky_drive:
        why += f" But about {fog['dense_km']} km of dense fog is forecast on the highway at night: drive only if you must."

    return {
        "from": origin_code, "to": dest_code,
        "from_name": a["name"], "to_name": b["name"],
        "depart": tu.iso(depart), "arrive": tu.iso(arrive),
        "km": round(base["km"]), "drive_min": round(drive), "normal_min": round(base["minutes"]),
        "fog_extra_min": round(fog["minutes"]), "foggy_km": fog["foggy_km"], "dense_km": fog["dense_km"],
        "fare_inr": fare, "night": night,
        "rail": {"p50": rail_p50, "name": rail_name, "no_connection": round(rail_no_connection, 3)},
        "gain_min": round(gain) if gain is not None else None,
        "verdict": verdict, "why": why,
        "source": base["source"],
        "line": [[round(x, 5), round(y, 5)] for x, y in _thin(base["line"], 400)],
        "fog_points": [{"lat": p["lat"], "lon": p["lon"], "vis": p.get("vis"), "eta": p["eta"],
                        "level": rk.fog_level(p.get("vis")) if p.get("vis") is not None else None} for p in pts],
        "assumptions": f"Fog speeds {int(ROAD_CAPS[0])}/{int(ROAD_CAPS[1])} km/h (dense/thick), "
                       f"{EXIT_MIN} min to get a cab, fare Rs {FARE_PER_KM[0]}-{FARE_PER_KM[1]}/km + Rs {DRIVER_ALLOWANCE}.",
    }


def _thin(line: list, n: int) -> list:
    if len(line) <= n:
        return line
    step = (len(line) - 1) / (n - 1)
    return [line[round(i * step)] for i in range(n)]


def for_trip(trip: dict) -> dict:
    """Road option from the change station, leaving when the inbound train gets in."""
    w = trip["world"]
    ready = tu.parse(w.get("inbound_arrived_at") or (trip.get("risk") or {}).get("eta") or trip["legs"]["inbound"]["sched_arr"])
    now = tu.parse(trip["clock"])
    if ready < now:
        ready = now
    row = next((a for a in trip.get("alternatives", []) if a["train_id"] == trip["plan"]["train_id"]), None)
    ad = (row or {}).get("arrival_dist") or {}
    no_conn = 1.0 if trip["status"] == "no_option" or not row else float(ad.get("no_connection") or 0)
    return plan(trip["interchange"], trip["destination"], ready, ad.get("p50") if row else None, no_conn,
                row["name"] if row else None)


def summary_line(r: dict) -> str:
    t = (f"By road: {r['km']} km, about {tu.fmt_duration(r['drive_min'])}"
         + (f" (+{r['fog_extra_min']} min fog)" if r["fog_extra_min"] else "")
         + f", arrive {tu.hhmm(r['arrive'])}, about Rs {r['fare_inr'][0]:,.0f}-{r['fare_inr'][1]:,.0f}.")
    return t + " " + r["why"]

