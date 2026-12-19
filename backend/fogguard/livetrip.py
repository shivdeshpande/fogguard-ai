"""Live journeys on real trains: build the train catalogue, decide when to poll, turn feeds into events.

Network calls happen here, outside the optimistic-lock retry loop in api._mutate; the
resulting events are then applied by the deterministic engine exactly like replay events.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta

from . import data_access as da
from . import live
from . import rail
from . import timeutil as tu

log = logging.getLogger("fogguard.livetrip")

WEATHER_EVERY_MIN = 20
END_AFTER_ARRIVAL_MIN = 30


def _next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def cross_station_min(a: str, b: str) -> int:
    """Extra minutes to get between two stations of the same city (0 if same station).

    Rough door-to-door estimate by metro/taxi: 25 min + 3 min per km, capped at 90.
    """
    if a == b:
        return 0
    sa, sb = da.station(a), da.station(b)
    if not sa or not sb:
        return 60
    lat1, lon1, lat2, lon2 = map(math.radians, (sa["lat"], sa["lon"], sb["lat"], sb["lon"]))
    km = 6371 * 2 * math.asin(math.sqrt(math.sin((lat2 - lat1) / 2) ** 2
                                        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2))
    return int(min(90, 25 + 3 * km))


def onward_options(interchange: str, destination: str, arrival: datetime) -> list[dict]:
    """Services from the interchange city on the arrival date (plus the next day when arriving late).

    Trains leaving from another station in the same city get `extra_transfer_min` for the cross-town trip.
    """
    day = arrival.date().isoformat()
    # Drop services that leave well before the first train is even due (it can't be that early).
    earliest = tu.add_min(arrival, -60)
    rows = [r for r in rail.trains_between(interchange, destination, day) if tu.parse(r["dep"]) >= earliest]
    if arrival.hour >= 15:
        seen = {r["number"] for r in rows}
        for r in rail.trains_between(interchange, destination, _next_day(day)):
            rows.append({**r, "id": r["number"] if r["number"] not in seen else f"{r['number']}+1"})
    return [{**r, "leg": "onward", "extra_transfer_min": cross_station_min(interchange, r["from"])} for r in rows]


def build_spec(body: dict) -> dict:
    """POST /trips body for a live trip -> engine spec with a real catalogue."""
    try:
        origin, interchange, destination = (body[k].upper() for k in ("origin", "interchange", "destination"))
        day, inbound_no, onward_id = body["date"], str(body["inbound_train"]), str(body["onward_train"])
    except KeyError as e:
        raise ValueError(f"Live trips need {e.args[0]}") from e
    if len({origin, interchange, destination}) < 3:
        raise ValueError("Origin, interchange and destination must be three different stations.")
    for code in (origin, interchange, destination):
        if not da.station(code):
            raise ValueError(f"Unknown station code {code}")
    inbound_rows = rail.trains_between(origin, interchange, day)
    inbound = next((t for t in inbound_rows if t["number"] == inbound_no), None)
    if not inbound:
        raise ValueError(f"Train {inbound_no} does not run {origin} → {interchange} on {day}.")
    interchange = inbound["to"]  # the station the first train actually reaches (city search)
    onward_rows = onward_options(interchange, destination, tu.parse(inbound["arr"]))
    if not any(t["id"] == onward_id for t in onward_rows):
        raise ValueError(f"Train {onward_id} is not a {interchange} → {destination} service after your arrival.")
    inbound = {**inbound, "leg": "inbound"}
    return {
        **{k: body[k] for k in ("passenger_name", "transfer_min", "priority", "max_risk", "prefs") if k in body},
        "mode": "live",
        "service_date": day,
        "inbound_train": inbound["id"],
        "onward_train": onward_id,
        "catalog": {"trains": [inbound] + onward_rows, "source": "RailRadar"},
        "live": {"provider": "RailRadar", "inbound_number": inbound["number"], "start_date": inbound["start_date"],
                 "last_poll": None, "last": None, "last_ts": None, "error": None, "polls": 0,
                 "last_weather": None},
    }


# ------------------------------------------------------------------ polling policy

def poll_interval(minutes_to_eta: float) -> int:
    if minutes_to_eta <= 60:
        return 10
    if minutes_to_eta <= 180:
        return 20
    return 40


def poll_due(trip: dict, now: datetime, force: bool = False) -> tuple[bool, str]:
    lv, w = trip.get("live") or {}, trip["world"]
    if trip["status"] == "ended" or w.get("onboard") or w.get("inbound_arrived_at"):
        return False, "inbound leg finished"
    dep = tu.parse(trip["legs"]["inbound"]["dep"])
    eta = tu.add_min(tu.parse(trip["legs"]["inbound"]["sched_arr"]), w.get("inbound_delay_min") or 0)
    if now < tu.add_min(dep, -20):
        return False, f"inbound departs {tu.hhmm(dep)}; tracking starts 20 min before"
    if now > tu.add_min(eta, 240):
        return False, "past the tracking window"
    last = tu.parse(lv["last_poll"]) if lv.get("last_poll") else None
    gap = tu.minutes_between(last, now) if last else 1e9
    if force:
        return (gap >= 3, "refreshed less than 3 min ago" if gap < 3 else "manual refresh")
    need = poll_interval(tu.minutes_between(now, eta))
    return (gap >= need, f"next poll in {max(0, round(need - gap))} min")


def collect(trip: dict, force: bool = False, now: datetime | None = None) -> tuple[list[dict], dict]:
    """Fetch what is due (weather, live status). Returns (events, live-state patch)."""
    now = now or datetime.now(tu.IST).replace(second=0, microsecond=0)
    lv = dict(trip.get("live") or {})
    events: list[dict] = []
    w = trip["world"]

    last_w = tu.parse(lv["last_weather"]) if lv.get("last_weather") else None
    if force or not last_w or tu.minutes_between(last_w, now) >= WEATHER_EVERY_MIN:
        try:
            ev = live.fetch_visibility(trip["interchange"])
            if ev:
                ev["payload"]["observed_at"] = ev["ts"]
                events.append(ev)
            lv["last_weather"] = tu.iso(now)
        except Exception as e:
            log.warning("weather failed: %s", e)

    due, why = poll_due(trip, now, force)
    lv["next_poll_note"] = why
    if due:
        lv["last_poll"] = tu.iso(now)
        lv["polls"] = lv.get("polls", 0) + 1
        try:
            st = rail.live_status(lv["inbound_number"], lv["start_date"], trip["interchange"])
            lv["error"] = None
            lv["last"] = st
            events += status_events(trip, st, lv)
        except rail.RailError as e:
            lv["error"] = str(e)
            if e.code == "BUDGET":
                lv["polls"] -= 1

    # Fog ahead: forecast visibility on the remaining route, at the time the train will pass each point.
    route = ((lv.get("last") or {}).get("route")) or []
    fresh_status = any(e["type"] in ("train_status", "arrived") for e in events)
    weather_tick = any(e["type"] == "weather" for e in events)
    if route and not w.get("inbound_arrived_at") and (fresh_status or weather_tick or force):
        ev = route_fog_event(trip, route, (lv.get("last") or {}).get("current") or {}, now)
        if ev:
            events.append(ev)

    plan_row = next((r for r in trip.get("alternatives", []) if r["train_id"] == trip["plan"]["train_id"]), None)
    if w.get("onboard") and plan_row and now > tu.add_min(tu.parse(plan_row["arr"]), END_AFTER_ARRIVAL_MIN):
        events.append({"type": "arrived", "source": "clock", "event_id": f"end-{trip['trip_id']}",
                       "ts": plan_row["arr"],
                       "payload": {"station": trip["destination"],
                                   "note": "Scheduled arrival passed with the passenger on board"}})
    if not events:
        events.append({"type": "clock", "source": "clock", "event_id": f"tick-{tu.iso(now)}"})
    return events, lv


def status_events(trip: dict, st: dict, lv: dict) -> list[dict]:
    number = trip["legs"]["inbound"]["train_id"]
    if st["state"] == "arrived" and st.get("arrived_at"):
        return [{"type": "arrived", "source": "railradar", "event_id": f"rr-arr-{number}-{st['arrived_at']}",
                 "ts": st["arrived_at"],
                 "payload": {"station": trip["interchange"], "train_id": number,
                             "note": f"RailRadar: {number} reached {da.station_name(trip['interchange'])}"}}]
    if st["state"] in ("running", "completed") and st.get("ts") and st.get("delay_min") is not None:
        if st["ts"] == lv.get("last_ts"):
            return []  # no newer position since the last poll
        lv["last_ts"] = st["ts"]
        cur = st.get("current") or {}
        where = f" near {cur['name']}" if cur.get("name") else ""
        return [{"type": "train_status", "source": "railradar", "event_id": f"rr-{number}-{st['ts']}",
                 "ts": st["ts"],
                 "payload": {"train_id": number, "delay_min": st["delay_min"],
                             "note": f"RailRadar: {number}{where}, {st['delay_min']:+.0f} min"}}]
    return []


def route_fog_event(trip: dict, route: list[dict], current: dict, now: datetime) -> dict | None:
    """Forecast fog on the stretch still ahead of the train, as one engine event."""
    from . import fogmodel
    ahead = [p for p in route if p.get("status") not in ("departed", "passed", "arrived", "at-station") and p.get("eta")]
    cur = da.station(current.get("code") or "")
    if cur:
        ahead = [{"code": cur["code"], "name": cur["name"], "lat": cur["lat"], "lon": cur["lon"],
                  "eta": tu.iso(now), "km": next((p.get("km") for p in route if p["code"] == cur["code"]), None)}] + ahead
    if len(ahead) < 2:
        return None
    pts = fogmodel.sample([dict(p) for p in ahead], 10)
    try:
        fogmodel.forecast_at_points(pts)
    except Exception as e:
        log.warning("route fog forecast failed: %s", e)
        return None
    for p in pts:
        p.pop("hourly", None)
    return {"type": "route_fog", "source": "route_fog", "event_id": f"rf-{trip['trip_id']}-{tu.iso(now)}",
            "ts": tu.iso(now), "payload": {"points": pts}}

