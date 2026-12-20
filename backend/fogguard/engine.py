"""Event-driven orchestrator: Observe -> Evaluate -> Replan -> Notify, per trip.

Every decision about times, probabilities and which train to recommend is made
here with deterministic tools. The agents (agents.py) explain decisions and plan
the waiting time; they never change the recommendation.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from . import agents
from . import concierge
from . import data_access as da
from . import notifier
from . import risk as rk
from . import routing
from . import timeutil as tu

REVERT_TO_ORIGINAL_MAX_RISK = 0.10
MAX_TIMELINE = 200


class TripError(ValueError):
    pass


# ---------------------------------------------------------------- creation

def create_trip(spec: dict) -> dict:
    """spec: inbound_train, onward_train, service_date?, transfer_min?, priority?, max_risk?,
    prefs?, passenger_name?, start_clock?, scenario?"""
    tt = da.timetable()
    catalog = spec.get("catalog")  # live trips: real services from rail.py; demo trips: bundled timetable
    holder = {"catalog": catalog}
    service_date = spec.get("service_date") or tt["service_date"]
    try:
        inbound = da.train(spec.get("inbound_train", "IN-0545"), holder)
        onward = da.train(spec.get("onward_train", "OUT-0910"), holder)
    except KeyError as e:
        raise TripError(str(e)) from e
    if inbound["to"] != onward["from"] and "extra_transfer_min" not in onward:
        raise TripError("The onward train must leave from the station where the inbound train arrives.")
    if tu.day_name(service_date) not in onward["days"]:
        raise TripError(f"{onward['name']} does not run on {tu.day_name(service_date)}.")
    sched_arr = tu.parse(inbound["arr"], service_date)
    onward_dep = tu.parse(onward["dep"], service_date)
    if onward_dep <= sched_arr:
        raise TripError("The onward train leaves before the inbound train is scheduled to arrive.")

    scenario = spec.get("scenario")
    start_clock = spec.get("start_clock")
    if scenario and not start_clock:
        start_clock = da.scenario(scenario)["start_clock"]
    if spec.get("mode") == "live":
        clock = datetime.now(tu.IST).replace(second=0, microsecond=0)
    else:
        clock = tu.parse(start_clock) if start_clock else tu.add_min(tu.parse(inbound["dep"], service_date), 30)

    transfer = float(spec.get("transfer_min", 15))
    if not 0 <= transfer <= 120:
        raise TripError("Transfer time must be between 0 and 120 minutes.")
    trip = {
        "trip_id": spec.get("trip_id") or "trip-" + uuid.uuid4().hex[:8],
        "rev": 0,
        "mode": spec.get("mode", "demo"),
        "catalog": catalog,
        "live": spec.get("live"),
        "status": "monitoring",
        "service_date": service_date,
        "clock": tu.iso(clock),
        "passenger": {
            "name": spec.get("passenger_name", "Passenger"),
            "transfer_min": transfer,
            "transfer_sigma_min": float(spec.get("transfer_sigma_min", 0)),
            "priority": spec.get("priority", "safest"),
            "max_risk": float(spec.get("max_risk", 0.2)),
            "prefs": spec.get("prefs", {}),
        },
        "names": {inbound["from"]: inbound.get("from_name") or da.station_name(inbound["from"]),
                  inbound["to"]: inbound.get("to_name") or da.station_name(inbound["to"]),
                  onward["to"]: onward.get("to_name") or da.station_name(onward["to"]),
                  **({onward["from"]: onward.get("from_name") or da.station_name(onward["from"])}
                     if onward["from"] != inbound["to"] else {})},
        "origin": inbound["from"],
        "interchange": inbound["to"],
        "destination": onward["to"],
        "legs": {
            "inbound": {"train_id": inbound["id"], "name": inbound["name"],
                        "dep": tu.iso(tu.parse(inbound["dep"], service_date)), "sched_arr": tu.iso(sched_arr)},
            "onward": {"train_id": onward["id"], "name": onward["name"], "dep": tu.iso(onward_dep),
                       "arr": tu.iso(tu.parse(onward["arr"], service_date))},
        },
        "world": {"inbound_delay_min": 0.0, "inbound_arrived_at": None, "visibility_m": None,
                  "cancelled": [], "dep_delays": {}, "train_ts": None, "weather_ts": None,
                  "onboard": False},
        "source_ts": {},
        "seen_event_ids": [],
        "plan": {"version": 1, "train_id": onward["id"], "status": "original", "backup_train_id": None,
                 "reason": "Original itinerary", "created": tu.iso(clock)},
        "plan_history": [],
        "risk": None,
        "alternatives": [],
        "itinerary": None,
        "alerts": [],
        "last_alert": None,
        "narration": {},
        "timeline": [],
        "replay": {"scenario": scenario, "cursor": 0} if scenario else None,
    }
    created_actions = _evaluate(trip, event_type="created")
    if created_actions:  # e.g. the chosen connection is already too risky: explain it straight away
        trip["narration"] = agents.narrate(trip)
    trip["timeline"].append(_timeline_entry(trip, None, "created",
                                            f"Monitoring {inbound['name']} → {onward['name']} via {da.station_name(trip['interchange'])}"))
    return trip


# ---------------------------------------------------------------- events

def process_event(trip: dict, event: dict, at: str | datetime | None = None) -> dict:
    """Apply one event and re-run the decision loop. Returns a short result dict."""
    sd = trip["service_date"]
    now = tu.parse(at, sd) if at else tu.parse(trip["clock"])
    if now > tu.parse(trip["clock"]):
        trip["clock"] = tu.iso(now)
    now = tu.parse(trip["clock"])

    etype = event.get("type")
    eid = event.get("event_id") or "ev-" + uuid.uuid4().hex[:8]
    event = {**event, "event_id": eid}
    payload = event.get("payload", {}) or {}

    if trip["status"] == "ended":
        return _finish(trip, event, "ignored", "Journey already complete; event ignored.")
    if eid in trip["seen_event_ids"]:
        return _finish(trip, event, "duplicate", "Duplicate event ignored (already processed).")

    # Out-of-order protection per source+subject.
    ts = tu.parse(event["ts"], sd) if event.get("ts") else now
    key = f"{event.get('source', etype)}:{payload.get('train_id') or payload.get('station') or ''}"
    last = trip["source_ts"].get(key)
    if last and ts < tu.parse(last):
        trip["seen_event_ids"].append(eid)
        return _finish(trip, event, "stale_rejected",
                       f"Older report ({tu.hhmm(ts)}) arrived after a newer one ({tu.hhmm(last)}); ignored.")
    trip["source_ts"][key] = tu.iso(ts)
    trip["seen_event_ids"].append(eid)
    trip["seen_event_ids"] = trip["seen_event_ids"][-500:]

    w = trip["world"]
    summary = payload.get("note") or etype
    inbound_id = trip["legs"]["inbound"]["train_id"]

    if etype == "train_status":
        tid = payload.get("train_id", inbound_id)
        delay = float(payload.get("delay_min", 0))
        if tid == inbound_id:
            w["inbound_delay_min"] = delay
            w["train_ts"] = tu.iso(ts)
            summary = f"Inbound train delay {delay:+.0f} min (reported {tu.hhmm(ts)})"
        else:
            w["dep_delays"][tid] = delay
            summary = f"{tid} departure delayed {delay:+.0f} min"
        if payload.get("status") == "cancelled" and tid not in w["cancelled"]:
            w["cancelled"].append(tid)
    elif etype == "weather":
        w["visibility_m"] = float(payload["visibility_m"])
        w["weather_ts"] = tu.iso(ts)
        if payload.get("forecast"):
            w["vis_forecast"] = payload["forecast"][:36]
        if payload.get("route_points"):  # demo: fog along the route, for the map (not applied to the ETA)
            from . import fogmodel
            pts = []
            for rp in payload["route_points"]:
                st = da.station(rp["code"]) or {}
                pts.append({**rp, "name": st.get("name", rp["code"]), "lat": st.get("lat"), "lon": st.get("lon"),
                            "level": rk.fog_level(rp.get("vis"))})
            model = fogmodel.fog_delay([p for p in pts if p["lat"] is not None])
            w["route_fog"] = {"points": pts, "fog_ahead_min": model["minutes"], "foggy_km": model["foggy_km"],
                              "segments": model["segments"], "ts": tu.iso(ts), "applied": trip.get("mode") == "live"}
        w["weather_live"] = bool(payload.get("observed_at"))
        lvl = rk.fog_level(w["visibility_m"])
        summary = ("Live v" if w["weather_live"] else "V") + f"isibility {w['visibility_m']:.0f} m at {da.station_name(payload.get('station', trip['interchange']))} ({lvl if lvl == 'clear' else lvl + ' fog'})"
    elif etype == "route_fog":
        from . import fogmodel
        pts = payload.get("points") or []
        model = fogmodel.fog_delay(pts)
        # Applied to the ETA only for live trips; demo trips show the map without changing the script.
        w["route_fog"] = {"points": pts, "fog_ahead_min": model["minutes"], "foggy_km": model["foggy_km"],
                          "segments": model["segments"], "ts": tu.iso(ts), "applied": trip.get("mode") == "live"}
        summary = (f"Fog ahead: {model['foggy_km']} km of foggy track forecast before {da.station_name(trip['interchange'])}, "
                   f"about +{model['minutes']:.0f} min" if model["foggy_km"] else
                   f"No dense fog forecast on the route to {da.station_name(trip['interchange'])}")
    elif etype == "cancellation":
        tid = payload["train_id"]
        if tid not in w["cancelled"]:
            w["cancelled"].append(tid)
        summary = f"{tid} cancelled"
    elif etype == "preference":
        p = trip["passenger"]
        for k in ("transfer_min", "transfer_sigma_min", "max_risk"):
            if k in payload:
                p[k] = float(payload[k])
        if "priority" in payload and payload["priority"] != p["priority"]:
            p["priority"] = payload["priority"]
            w["rerank_requested"] = True
        if "prefs" in payload:
            p["prefs"] = {**p["prefs"], **payload["prefs"]}
        summary = "Passenger preferences updated: " + ", ".join(f"{k}={v}" for k, v in payload.items() if k != "note")
    elif etype == "approve":
        plan = trip["plan"]
        want = payload.get("train_id", plan["train_id"])
        if want == plan.get("backup_train_id") and want != plan["train_id"]:
            _new_plan(trip, want, None, "Passenger chose the backup option", status="approved",
                      reason_hi="यात्री ने बैकअप विकल्प चुना")
        if plan["status"] == "proposed" or want == trip["plan"]["train_id"]:
            if trip["plan"]["status"] != "original":
                trip["plan"]["status"] = "approved"
        summary = f"Passenger approved {trip['plan']['train_id']} (plan v{trip['plan']['version']})"
    elif etype == "arrived":
        station = payload.get("station")
        if station == trip["interchange"]:
            w["inbound_arrived_at"] = tu.iso(ts)
            w["inbound_delay_min"] = tu.minutes_between(tu.parse(trip["legs"]["inbound"]["sched_arr"]), ts)
            w["train_ts"] = tu.iso(ts)
            summary = f"Inbound arrived at {da.station_name(station)} at {tu.hhmm(ts)}"
        elif station == trip["destination"]:
            trip["status"] = "ended"
            summary = f"Reached {da.station_name(station)} at {tu.hhmm(ts)}. Monitoring ended."
    elif etype == "clock":
        summary = f"Clock advanced to {tu.hhmm(now)}"
    else:
        raise TripError(f"Unknown event type {etype!r}")

    if trip["status"] == "ended":
        return _finish(trip, event, "ended", summary)
    actions = _evaluate(trip, event_type=etype)
    return _finish(trip, event, "applied", summary, actions)


# ---------------------------------------------------------------- decision loop

def fog_at(trip: dict, when: datetime) -> tuple[float | None, str]:
    """Visibility that matters at `when`: the hourly forecast (worst value within ±1 h) when `when`
    is more than 45 min ahead and a forecast exists, otherwise the latest observation."""
    w = trip["world"]
    now = tu.parse(trip["clock"])
    fc = w.get("vis_forecast")
    if fc and tu.minutes_between(now, when) > 45:
        near = [v for t, v in fc if abs(tu.minutes_between(tu.parse(t), when)) <= 60]
        if near:
            return min(near), "forecast"
    return w["visibility_m"], "observed"


def _inbound_eta(trip: dict) -> tuple[datetime, float, float, bool]:
    w = trip["world"]
    now = tu.parse(trip["clock"])
    if w["inbound_arrived_at"]:
        return tu.parse(w["inbound_arrived_at"]), 0.0, 0.0, True
    eta = tu.add_min(tu.parse(trip["legs"]["inbound"]["sched_arr"]), w["inbound_delay_min"])
    rf = w.get("route_fog") or {}
    calib = (w.get("calib") or {}) if trip.get("mode") == "live" else {}  # learned from graded real outcomes
    fog_min = 0.0
    if rf.get("applied") and rf.get("fog_ahead_min"):
        fog_min = rf["fog_ahead_min"] * float(calib.get("fog_k", 1.0))
        eta = tu.add_min(eta, fog_min)  # restricted speed through forecast fog
    age = tu.minutes_between(tu.parse(w["train_ts"]), now) if w["train_ts"] else 30.0
    vis, _ = fog_at(trip, eta)
    w["_fog_min"] = round(fog_min, 1)
    return eta, rk.delay_sigma(vis, age) * float(calib.get("sigma_k", 1.0)), age, False


def _rank(trip: dict, eta, sigma) -> list[dict]:
    p, w = trip["passenger"], trip["world"]
    rows = routing.rank_alternatives(
        interchange=trip["interchange"], destination=trip["destination"], service_date=trip["service_date"],
        now=tu.parse(trip["clock"]), eta=eta, sigma_min=sigma, transfer_min=p["transfer_min"],
        cancelled=set(w["cancelled"]), priority=p["priority"], max_risk=p["max_risk"],
        transfer_sigma_min=p["transfer_sigma_min"], dep_delays=w["dep_delays"], trains=da.trains(trip))
    return rows


def _new_plan(trip: dict, train_id: str, backup: str | None, reason: str, status: str = "proposed",
              reason_hi: str = "") -> None:
    old = trip["plan"]
    trip["plan_history"].append({**old, "superseded_at": trip["clock"]})
    trip["plan"] = {"version": old["version"] + 1, "train_id": train_id, "status": status,
                    "backup_train_id": backup, "reason": reason, "reason_hi": reason_hi, "created": trip["clock"]}


def _evaluate(trip: dict, event_type: str) -> list[str]:
    actions: list[str] = []
    w, p = trip["world"], trip["passenger"]
    now = tu.parse(trip["clock"])
    eta, sigma, age, arrived = _inbound_eta(trip)
    rows = _rank(trip, eta, sigma)
    by_id = {r["train_id"]: r for r in rows}
    plan = trip["plan"]
    active = by_id.get(plan["train_id"])

    # Boarded? (inbound arrived in time and the planned train has left)
    if arrived and active and active["status"] == "departed":
        dep = tu.parse(active["dep"])
        if tu.add_min(eta, p["transfer_min"] + active.get("extra_transfer_min", 0)) <= dep:
            if not w["onboard"]:
                actions.append(f"Passenger on board {plan['train_id']}")
            w["onboard"] = True
    if w["onboard"]:
        trip["alternatives"] = rows
        trip["risk"] = {"p_miss": 0.0, "band": "low", "eta": tu.iso(eta), "sigma_min": 0, "slack_min": 0,
                        "cutoff": active["dep"] if active else None, "departure": active["dep"] if active else None,
                        "data_age_min": 0}
        trip["itinerary"] = None
        return actions

    vis_eta, vis_src = fog_at(trip, eta)
    trip["fog_outlook"] = None if vis_eta is None or arrived else {
        "at": tu.iso(eta), "visibility_m": round(vis_eta), "level": rk.fog_level(vis_eta), "source": vis_src}

    recommended = next((r for r in rows if r["decision"] == "RECOMMEND"), None)
    backup = next((r for r in rows if r["decision"] == "BACKUP"), None)
    previous_train = plan["train_id"]
    reason = None
    reason_hi = ""

    if active is None or active["status"] in ("cancelled", "not_running"):
        reason = f"{previous_train} was cancelled; previous plan invalidated."
        reason_hi = f"{previous_train} रद्द हो गई है; पिछली योजना अमान्य।"
    elif active["status"] == "departed":
        reason = f"{previous_train} has already departed without the passenger."
        reason_hi = f"{previous_train} यात्री के बिना निकल चुकी है।"
    elif active["p_miss"] > p["max_risk"]:
        xfer = int(p["transfer_min"] + active.get("extra_transfer_min", 0))
        reason = (f"Miss risk for {previous_train} is {rk.fmt_pct(active['p_miss'])} "
                  f"(ETA {tu.hhmm(eta)} + {xfer} min transfer vs {tu.hhmm(active['dep'])} departure).")
        reason_hi = (f"{previous_train} छूटने का जोखिम {rk.fmt_pct(active['p_miss'])} है "
                     f"(आगमन {tu.hhmm(eta)} + {xfer} मिनट प्लेटफ़ॉर्म बदलना, प्रस्थान {tu.hhmm(active['dep'])})।")
    elif w.pop("rerank_requested", False) and recommended and recommended["train_id"] != previous_train \
            and plan["status"] != "approved":
        reason = f"Priority changed to '{p['priority']}'; {recommended['train_id']} now ranks first."
        reason_hi = f"प्राथमिकता बदली; अब {recommended['train_id']} सबसे ऊपर है।"
    elif plan["status"] != "original" and plan["status"] != "approved":
        orig = by_id.get(trip["legs"]["onward"]["train_id"])
        if orig and orig["status"] == "open" and orig["p_miss"] <= REVERT_TO_ORIGINAL_MAX_RISK:
            _new_plan(trip, orig["train_id"], plan["train_id"], "Updated times make the original connection viable again.",
                      status="original", reason_hi="नए समय के अनुसार मूल कनेक्शन फिर से संभव है।")
            actions.append("Reverted to the original connection")

    if reason:
        if recommended:
            _new_plan(trip, recommended["train_id"], backup["train_id"] if backup else None, reason, reason_hi=reason_hi)
            actions.append(f"Replanned: {previous_train} → {recommended['train_id']}")
            if trip["status"] == "no_option":
                trip["status"] = "monitoring"
        else:
            if trip["status"] != "no_option":
                actions.append("No feasible option")
            trip["status"] = "no_option"
            trip["plan"]["reason"] = reason + " No feasible alternative today; check official service information (NTES / station enquiry)."
            trip["plan"]["reason_hi"] = reason_hi + " आज कोई सुरक्षित विकल्प नहीं मिला; कृपया NTES / स्टेशन पूछताछ से आधिकारिक जानकारी देखें।"
    elif trip["status"] == "no_option" and active and active["status"] == "open":
        trip["status"] = "monitoring"

    # keep backup fresh (never equal to the plan itself)
    plan = trip["plan"]
    if plan["status"] != "original" or plan["backup_train_id"]:
        alt = next((r for r in rows if r["decision"] in ("RECOMMEND", "BACKUP") and r["train_id"] != plan["train_id"]), None)
        plan["backup_train_id"] = alt["train_id"] if alt else None

    active = by_id.get(plan["train_id"])
    if active and active["status"] == "open":
        est = rk.estimate(eta, sigma, p["transfer_min"] + active.get("extra_transfer_min", 0), tu.parse(active["dep"]),
                          p["transfer_sigma_min"])
        trip["risk"] = {**est.to_dict(), "data_age_min": round(age, 1), "arrived": arrived}
    else:
        trip["risk"] = {"p_miss": 1.0, "band": "high", "eta": tu.iso(eta), "sigma_min": round(sigma, 1),
                        "cutoff": None, "departure": None, "slack_min": None, "data_age_min": round(age, 1),
                        "arrived": arrived}
    for r in rows:
        r["active"] = r["train_id"] == plan["train_id"]
    trip["alternatives"] = rows

    # Delay Concierge: plan the wait at the interchange
    if active and active["status"] == "open" and trip["status"] == "monitoring":
        trip["itinerary"] = concierge.plan_wait(
            station=trip["interchange"], eta=eta, transfer_min=p["transfer_min"] + active.get("extra_transfer_min", 0),
            departure=tu.parse(active["dep"]),
            sigma_min=sigma, visibility_m=vis_eta, prefs=p["prefs"], train_name=active["name"],
            destination_name=da.station_name(trip["destination"]),
            dest_arrival=active["arr"], replanned=plan["train_id"] != trip["legs"]["onward"]["train_id"])
        if active.get("extra_transfer_min"):
            trip["itinerary"]["tips"].insert(0, (
                f"{active['name']} leaves from {da.station_name(active['from'])} ({active['from']}), not "
                f"{da.station_name(trip['interchange'])}: allow about {int(active['extra_transfer_min'])} min "
                "to get there by metro or taxi (already counted in the risk)."))
    else:
        trip["itinerary"] = None

    if not arrived:
        from . import grading
        grading.log_prediction(trip, eta, sigma, w.pop("_fog_min", 0.0))
    w.pop("_fog_min", None)
    _maybe_alert(trip, actions)
    return actions


# ---------------------------------------------------------------- alerts

def _maybe_alert(trip: dict, actions: list[str]) -> None:
    """Alert only on material change: new plan version, risk band rising, or no option."""
    plan, risk = trip["plan"], trip["risk"]
    last = trip["last_alert"] or {"plan_version": 1, "band": "low", "status": "monitoring"}
    title = None
    msg_hi = ""
    if trip["status"] == "no_option" and last["status"] != "no_option":
        title = "No safe connection found"
        msg = trip["plan"]["reason"]
        msg_hi = "कोई सुरक्षित कनेक्शन नहीं: " + trip["plan"].get("reason_hi", "")
    elif plan["version"] != last["plan_version"]:
        row = next(r for r in trip["alternatives"] if r["train_id"] == plan["train_id"])
        if plan["status"] == "original":
            title = "Original connection is safe again"
            msg = f"Keep your original {row['name']} at {tu.hhmm(row['dep'])}. {plan['reason']}"
            msg_hi = f"मूल ट्रेन {row['name']} ({tu.hhmm(row['dep'])}) फिर से सुरक्षित है, वही लें। {plan.get('reason_hi', '')}"
        else:
            title = "New recommended train"
            bk = plan.get("backup_train_id")
            where = (f" from {da.station_name(row['from'])}" if row.get("from") and row["from"] != trip["interchange"] else "")
            msg = (f"Take {row['name']}{where} at {tu.hhmm(row['dep'])} (arrives {tu.hhmm(row['arr'])}, miss risk "
                   f"{rk.fmt_pct(row['p_miss'])}). {plan['reason']}"
                   + (f" Backup: {bk}." if bk else "") + " Check ticket availability; approve in FogGuard.")
            msg_hi = (f"नई सलाह: {row['name']} {tu.hhmm(row['dep'])} बजे लें (पहुँच {tu.hhmm(row['arr'])}, छूटने का जोखिम "
                      f"{rk.fmt_pct(row['p_miss'])})। {plan.get('reason_hi', '')}"
                      + (f" बैकअप: {bk}।" if bk else "") + " टिकट उपलब्धता जाँचें और FogGuard में मंज़ूरी दें।")
    elif rk.BAND_ORDER[risk["band"]] > rk.BAND_ORDER[last["band"]] and trip["status"] == "monitoring":
        title = "Connection at risk"
        msg = f"Miss risk is now {rk.fmt_pct(risk['p_miss'])} for {plan['train_id']}."
        msg_hi = f"कनेक्शन खतरे में: {plan['train_id']} छूटने का जोखिम अब {rk.fmt_pct(risk['p_miss'])} है।"
    elif (fo := trip.get("fog_outlook")) and fo["source"] == "forecast" and fo["visibility_m"] < 500 \
            and not last.get("fog_warned") and trip["status"] == "monitoring":
        title = "Fog expected at arrival"
        st_name = (trip.get("names") or {}).get(trip["interchange"], trip["interchange"])
        msg = (f"{fo['level'].capitalize()} fog ({fo['visibility_m']} m) is forecast at {st_name} around "
               f"{tu.hhmm(fo['at'])}, when your train is due. FogGuard has widened its delay estimate; miss risk for "
               f"{plan['train_id']} is {rk.fmt_pct(risk['p_miss'])}.")
        msg_hi = (f"{st_name} पर लगभग {tu.hhmm(fo['at'])} बजे घना कोहरा ({fo['visibility_m']} मी) होने का अनुमान है। "
                  f"FogGuard ने देरी का अनुमान बढ़ाया है; {plan['train_id']} छूटने का जोखिम {rk.fmt_pct(risk['p_miss'])} है।")
    if title:
        title_hi = {"No safe connection found": "कोई सुरक्षित कनेक्शन नहीं", "Original connection is safe again": "मूल कनेक्शन फिर सुरक्षित",
                    "New recommended train": "नई सुझाई गई ट्रेन", "Connection at risk": "कनेक्शन खतरे में",
                    "Fog expected at arrival": "पहुँचने पर कोहरे की आशंका"}[title]
        alert = {"at": trip["clock"], "title": title, "message": msg, "title_hi": title_hi, "message_hi": msg_hi,
                 "plan_version": plan["version"],
                 "band": risk["band"], "channel": None}
        try:
            alert["channel"] = notifier.publish(trip, alert)
        except Exception as e:  # never lose the decision because delivery failed
            alert["channel"] = f"failed: {e}"
        try:
            from . import tg
            if tg.push(trip, alert):
                alert["channel"] = f"{alert['channel']}+telegram"
        except Exception as e:
            alert["telegram_error"] = str(e)[:200]
        trip["alerts"].append(alert)
        actions.append(f"Alert sent: {title}")
    fog_warned = last.get("fog_warned", False) or title == "Fog expected at arrival"
    trip["last_alert"] = {"plan_version": plan["version"], "fog_warned": fog_warned,
                          "band": risk["band"] if title or rk.BAND_ORDER[risk["band"]] > rk.BAND_ORDER[last["band"]] else last["band"],
                          "status": trip["status"]}
    # When a new plan is published the band baseline resets to the new plan's band.
    if plan["version"] != last["plan_version"]:
        trip["last_alert"]["band"] = risk["band"]


# ---------------------------------------------------------------- bookkeeping

def _timeline_entry(trip, event, outcome, summary, actions=None) -> dict:
    return {"at": trip["clock"], "event_id": event.get("event_id") if event else None,
            "type": event.get("type") if event else "created", "source": event.get("source") if event else None,
            "outcome": outcome, "summary": summary, "actions": actions or [],
            "plan_version": trip["plan"]["version"],
            "p_miss": trip["risk"]["p_miss"] if trip.get("risk") else None}


def _finish(trip, event, outcome, summary, actions=None) -> dict:
    actions = actions or []
    if any(a.startswith(("Replanned", "Alert", "No feasible", "Reverted")) for a in actions):
        trip["narration"] = agents.narrate(trip)
    trip["timeline"].append(_timeline_entry(trip, event, outcome, summary, actions))
    trip["timeline"] = trip["timeline"][-MAX_TIMELINE:]
    trip["rev"] += 1
    return {"outcome": outcome, "summary": summary, "actions": actions}


# ---------------------------------------------------------------- replay

def replay_next(trip: dict) -> dict:
    rp = trip.get("replay")
    if not rp:
        raise TripError("This trip has no replay scenario.")
    sc = da.scenario(rp["scenario"])
    if rp["cursor"] >= len(sc["events"]):
        return {"outcome": "replay_done", "summary": "Replay finished.", "actions": []}
    step = sc["events"][rp["cursor"]]
    rp["cursor"] += 1
    ev = dict(step["event"])
    if ev.get("payload", {}).get("train_id") == "@active":
        ev["payload"] = {**ev["payload"], "train_id": trip["plan"]["train_id"]}
    res = process_event(trip, ev, at=step["at"])
    res["cursor"] = rp["cursor"]
    res["total"] = len(sc["events"])
    return res
