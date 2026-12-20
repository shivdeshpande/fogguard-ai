"""Lambda handlers. The same code serves API Gateway, EventBridge and the local dev server.

Routes (HTTP API):
  GET  /health
  GET  /timetable
  GET  /stations?q=                 search the all-India station index
  GET  /trains/between?from=&to=&date=   real services (RailRadar), cached
  GET  /trains/onward?from=&to=&arrival= connection options after an arrival (same ids as live trips)
  GET  /rail/status                 live-data configuration and daily budget
  GET  /planner?from=&via=&to=&date= fog planner: every first train, forecast fog delay, best connection
  POST /trips                       create a trip: demo (replay/manual) or {"mode": "live", ...}
  POST /trips/{id}/refresh          live trips: fetch weather + running status now
  POST /trips/{id}/notify           {"email"}: email alerts for this trip (SNS, confirm once)
  GET  /trips/{id}/notify           email subscription status
  GET  /share/{token}               read-only family view (no email, no controls)
  POST /trips/{id}/speak            {"lang": "en"|"hi"}: spoken briefing (Amazon Polly), base64 MP3
  GET  /trips/{id}
  POST /trips/{id}/events           push a train / weather / cancellation / preference / approve event
  POST /trips/{id}/replay/next      deliver the next replay event (demo clock)
  POST /trips/{id}/ask              ask the Delay Concierge agent a question
  GET  /trips/{id}/road             escape by road: taxi from the change station (Amazon Location routes + fog)
  POST /trips/{id}/telegram         deep links to get this trip's alerts on Telegram (traveller / family)
  POST /telegram/webhook            Telegram updates (secret-token header checked)
  POST /telegram/setup              point the bot at this API and register its commands
  GET  /scoreboard                  FogGuard's graded track record and what it has learned
  GET  /grading/backtest?train=&date=&station=  grade the model on a real completed run
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

from urllib.parse import parse_qs

from . import agents, data_access as da, engine, rail
from .store import ConflictError, get_store

log = logging.getLogger("fogguard")
log.setLevel(logging.INFO)

CORS = {"Access-Control-Allow-Origin": os.environ.get("CORS_ORIGIN", "*"),
        "Access-Control-Allow-Headers": "content-type",
        "Access-Control-Allow-Methods": "GET,POST,OPTIONS"}


def _mask(body):
    """Never send a passenger's email address back out: mask it wherever a trip is returned."""
    if isinstance(body, dict):
        if isinstance(body.get("notify"), dict) and body["notify"].get("email"):
            from .notifier import mask_email
            body = {**body, "notify": {**body["notify"], "email": mask_email(body["notify"]["email"])}}
        if isinstance(body.get("telegram"), dict):
            tgd = body["telegram"]
            body = {**body, "telegram": {"linked": len([c for c in tgd.get("chats", []) if c.get("role") == "owner"]),
                                         "watchers": len([c for c in tgd.get("chats", []) if c.get("role") == "family"])}}
        if isinstance(body.get("trip"), dict):
            body = {**body, "trip": _mask(body["trip"])}
    return body


def _resp(status: int, body) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json", **CORS},
            "body": json.dumps(_mask(body))}


def _attach_share_and_email(trip: dict, email: str | None) -> dict:
    """New trips get a family share token (indexed as a meta item) and, optionally, email alerts."""
    import uuid
    from . import notifier
    trip["share_token"] = uuid.uuid4().hex[:16]
    get_store().put({"trip_id": f"share:{trip['share_token']}", "status": "meta", "rev": 0, "target": trip["trip_id"]})
    if email:
        email = email.strip().lower()
        if not notifier.valid_email(email):
            raise engine.TripError("That email address doesn't look right.")
        trip["notify"] = {"email": email, "status": notifier.subscribe(email)}
    return trip


def share_view(trip: dict) -> dict:
    """What a family member sees: where the traveller is, the plan, and the message. No controls."""
    names = trip.get("names") or {}
    plan_row = next((a for a in trip.get("alternatives", []) if a["train_id"] == trip["plan"]["train_id"]), None)
    lv = (trip.get("live") or {}).get("last") or {}
    it = trip.get("itinerary") or {}
    return {
        "passenger": (trip["passenger"].get("name") or "Traveller").split()[0],
        "mode": trip.get("mode"), "status": trip["status"], "updated": trip["clock"],
        "stations": {k: {"code": trip[k], "name": names.get(trip[k], trip[k])}
                     for k in ("origin", "interchange", "destination")},
        "inbound": {**{k: trip["legs"]["inbound"][k] for k in ("train_id", "name", "dep", "sched_arr")},
                    "eta": (trip.get("risk") or {}).get("eta"),
                    "arrived_at": trip["world"].get("inbound_arrived_at"),
                    "delay_min": trip["world"].get("inbound_delay_min"),
                    "near": (lv.get("current") or {}).get("name")},
        "connection": plan_row and {k: plan_row.get(k) for k in ("train_id", "name", "dep", "arr", "from")},
        "plan_status": trip["plan"]["status"], "onboard": trip["world"].get("onboard", False),
        "risk_band": (trip.get("risk") or {}).get("band"),
        "fog": trip.get("fog_outlook"),
        "visibility_m": trip["world"].get("visibility_m"),
        "family_message": it.get("family_message"), "family_message_hi": it.get("family_message_hi"),
        "replanned": trip["plan"]["train_id"] != trip["legs"]["onward"]["train_id"],
    }


def _load(trip_id: str) -> dict:
    trip = get_store().get(trip_id)
    if not trip:
        raise LookupError(trip_id)
    return trip


def _mutate(trip_id: str, fn, retries: int = 3):
    """Read-modify-write with optimistic locking on trip['rev']."""
    for _ in range(retries):
        trip = _load(trip_id)
        rev = trip["rev"]
        t0 = time.perf_counter()
        result = fn(trip)
        result["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        try:
            get_store().put(trip, expected_rev=rev)
            if result.get("actions"):
                log.info("decision %s: %s", trip_id, "; ".join(result["actions"]))
            if trip.get("world", {}).get("inbound_arrived_at") and not trip.get("graded") and trip.get("predictions"):
                _grade(trip_id)
                trip = _load(trip_id)
            return trip, result
        except ConflictError:
            continue
    raise ConflictError(trip_id)


def _grade(trip_id: str) -> None:
    """Once the train reaches the change station: score every prediction and update what the model learned."""
    from . import grading
    try:
        trip = _load(trip_id)
        res = grading.grade_trip(trip)
        if res:
            params = grading.record(res)
            log.info("decision %s: graded %d predictions, MAE %.1f min; learned sigma x%s fog x%s",
                     trip_id, res["n"], res["mae"], params["sigma_k"], params["fog_k"])
        trip["graded"] = {"at": res and res["graded_at"], "mae": res and res["mae"], "n": res and res["n"],
                          "cover80": res and res["cover80"], "rr_mae": res and res["rr_mae"]}
        trip["rev"] += 1
        get_store().put(trip, expected_rev=trip["rev"] - 1)
    except ConflictError:
        pass
    except Exception:
        log.exception("grading failed for %s", trip_id)


def _calibrate(t: dict) -> None:
    from . import grading
    p = grading.params()
    t["world"]["calib"] = {"sigma_k": p["sigma_k"], "fog_k": p["fog_k"], "n": p["real_points"]}


def api_handler(event, context=None):
    method = event.get("requestContext", {}).get("http", {}).get("method") or event.get("httpMethod", "GET")
    path = event.get("rawPath") or event.get("path", "/")
    path = re.sub(r"^/(prod|dev|api)(?=/)", "", path)
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _resp(400, {"error": "Body must be JSON"})
    try:
        if method == "OPTIONS":
            return _resp(204, {})
        if path == "/health":
            return _resp(200, {"ok": True, "llm": agents.llm_enabled(), "model": agents.MODEL_ID})
        if path == "/timetable" and method == "GET":
            return _resp(200, da.timetable())
        if path == "/scenarios" and method == "GET":
            return _resp(200, [{"id": n, "title": da.scenario(n).get("title", n), "events": len(da.scenario(n)["events"])}
                               for n in da.scenario_names()])
        if path == "/eval" and method == "GET":
            from . import evaluation
            return _resp(200, evaluation.run())
        query = {k: v[0] for k, v in parse_qs(event.get("rawQueryString") or "").items()}
        query.update(event.get("queryStringParameters") or {})
        if path == "/telegram/webhook" and method == "POST":
            from . import tg
            hdrs = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
            if not tg.configured() or hdrs.get("x-telegram-bot-api-secret-token") != tg.webhook_secret():
                return _resp(403, {"error": "forbidden"})
            try:
                tg.handle_update(body, _mutate, _load)
            except Exception:
                log.exception("telegram update failed")
            return _resp(200, {"ok": True})
        if path == "/telegram/setup" and method == "POST":
            from . import tg
            if not tg.configured():
                return _resp(503, {"error": "Telegram bot token is not configured", "code": "NOT_CONFIGURED"})
            dom = event.get("requestContext", {}).get("domainName")
            if not dom:
                return _resp(400, {"error": "Run this on the deployed API"})
            return _resp(200, tg.setup(f"https://{dom}"))
        if path == "/scoreboard" and method == "GET":
            from . import grading
            return _resp(200, grading.scoreboard())
        if path == "/stations" and method == "GET":
            return _resp(200, da.search_stations(query.get("q", "")))
        if path == "/rail/status" and method == "GET":
            return _resp(200, rail.usage())
        if path == "/trains/between" and method == "GET":
            try:
                rows = rail.trains_between(query["from"], query["to"], query["date"])
            except KeyError as e:
                return _resp(400, {"error": f"Missing query parameter {e.args[0]}"})
            except rail.RailError as e:
                return _resp(503 if e.code in ("NOT_CONFIGURED", "BUDGET", "NETWORK") else 502,
                             {"error": str(e), "code": e.code})
            return _resp(200, {"from": query["from"].upper(), "to": query["to"].upper(), "date": query["date"],
                               "trains": rows})
        if path == "/grading/backtest" and method == "GET":
            from . import grading
            try:
                return _resp(200, grading.backtest(query["train"], query["date"], query["station"]))
            except KeyError as e:
                return _resp(400, {"error": f"Missing query parameter {e.args[0]}"})
            except rail.RailError as e:
                return _resp(503 if e.code in ("NOT_CONFIGURED", "BUDGET", "NETWORK") else 502,
                             {"error": str(e), "code": e.code})
        if path == "/planner" and method == "GET":
            from . import planner
            try:
                res = planner.plan(query["from"], query["via"], query["to"], query["date"],
                                   float(query.get("transfer", 15)), float(query.get("max_risk", 0.2)))
            except KeyError as e:
                return _resp(400, {"error": f"Missing query parameter {e.args[0]}"})
            except rail.RailError as e:
                return _resp(503 if e.code in ("NOT_CONFIGURED", "BUDGET", "NETWORK") else 502,
                             {"error": str(e), "code": e.code})
            return _resp(200, res)
        if path == "/trains/onward" and method == "GET":
            # Connection options exactly as a live trip will see them (same ids, cross-station transfers).
            from . import livetrip
            from . import timeutil as tu
            try:
                rows = livetrip.onward_options(query["from"].upper(), query["to"].upper(), tu.parse(query["arrival"]))
            except KeyError as e:
                return _resp(400, {"error": f"Missing query parameter {e.args[0]}"})
            except rail.RailError as e:
                return _resp(503 if e.code in ("NOT_CONFIGURED", "BUDGET", "NETWORK") else 502,
                             {"error": str(e), "code": e.code})
            return _resp(200, {"trains": rows})
        if path == "/trips" and method == "POST":
            if body.get("mode") == "live":
                from . import livetrip
                try:
                    spec = livetrip.build_spec(body)
                except rail.RailError as e:
                    return _resp(503, {"error": str(e), "code": e.code})
                trip = _attach_share_and_email(engine.create_trip(spec), body.get("alert_email"))
                _calibrate(trip)
                get_store().put(trip)
                trip, _ = _refresh(trip["trip_id"], force=True)
                return _resp(201, trip)
            trip = _attach_share_and_email(engine.create_trip(body), body.get("alert_email"))
            get_store().put(trip)
            return _resp(201, trip)
        m = re.fullmatch(r"/share/([a-f0-9]{16})", path)
        if m and method == "GET":
            ref = get_store().get(f"share:{m.group(1)}")
            if not ref:
                return _resp(404, {"error": "This tracking link is not valid."})
            view = share_view(_load(ref["target"]))
            try:
                from . import tg
                if tg.configured() and tg.bot_username():
                    view["telegram_url"] = f"https://t.me/{tg.bot_username()}?start=w{m.group(1)}"
            except Exception:
                pass
            return _resp(200, view)
        m = re.fullmatch(r"/trips/([\w-]+)(/.*)?", path)
        if m:
            trip_id, sub = m.group(1), m.group(2) or ""
            if sub == "" and method == "GET":
                return _resp(200, _load(trip_id))
            if sub == "/events" and method == "POST":
                trip, res = _mutate(trip_id, lambda t: engine.process_event(t, body, at=body.get("at")))
                return _resp(200, {"result": res, "trip": trip})
            if sub == "/replay/next" and method == "POST":
                trip, res = _mutate(trip_id, engine.replay_next)
                return _resp(200, {"result": res, "trip": trip})
            if sub == "/notify" and method == "POST":
                from . import notifier
                email = (body.get("email") or "").strip().lower()
                if not notifier.valid_email(email):
                    return _resp(400, {"error": "That email address doesn't look right."})
                status = notifier.subscribe(email)
                trip, _ = _mutate(trip_id, lambda t: (t.update(notify={"email": email, "status": status}),
                                                      {"outcome": "applied"})[1])
                return _resp(200, {"notify": trip["notify"]})
            if sub == "/notify" and method == "GET":
                from . import notifier
                trip = _load(trip_id)
                n = trip.get("notify")
                if not n:
                    return _resp(200, {"notify": None})
                status = notifier.subscription_status(n["email"])
                if status != n.get("status"):
                    trip, _ = _mutate(trip_id, lambda t: (t["notify"].update(status=status), {"outcome": "applied"})[1])
                return _resp(200, {"notify": {**n, "status": status}})
            if sub == "/share" and method == "POST":
                trip = _load(trip_id)
                if not trip.get("share_token"):
                    import uuid
                    token = uuid.uuid4().hex[:16]
                    get_store().put({"trip_id": f"share:{token}", "status": "meta", "rev": 0, "target": trip_id})
                    trip, _ = _mutate(trip_id, lambda t: (t.update(share_token=token), {"outcome": "applied"})[1])
                return _resp(200, {"share_token": trip["share_token"]})
            if sub == "/speak" and method == "POST":
                from . import voice
                lang = "hi" if body.get("lang") == "hi" else "en"
                try:
                    return _resp(200, voice.speak(_load(trip_id), lang))
                except Exception as e:
                    log.warning("polly failed: %s", e)
                    return _resp(502, {"error": "Voice is unavailable right now.",
                                       "text": voice.script(_load(trip_id), lang)})
            if sub == "/road" and method in ("GET", "POST"):
                from . import road
                r = road.for_trip(_load(trip_id))
                _mutate(trip_id, lambda t: (t["world"].update(road=r), {"outcome": "applied"})[1])
                return _resp(200, r)
            if sub == "/telegram" and method == "POST":
                from . import tg
                if not tg.configured():
                    return _resp(503, {"error": "The Telegram bot is not set up yet.", "code": "NOT_CONFIGURED"})
                out = {}
                _mutate(trip_id, lambda t: (out.update(tg.link_for(t)), {"outcome": "applied"})[1])
                return _resp(200, out)
            if sub == "/refresh" and method == "POST":
                trip, res = _refresh(trip_id, force=bool(body.get("force", True)))
                return _resp(200, {"result": res, "trip": trip})
            if sub == "/live/weather" and method == "POST":
                return _live_weather(trip_id)
            if sub == "/ask" and method == "POST":
                return _resp(200, agents.ask_concierge(_load(trip_id), body.get("question", "")))
        return _resp(404, {"error": f"No route {method} {path}"})
    except LookupError:
        return _resp(404, {"error": "Trip not found"})
    except (engine.TripError, KeyError, ValueError) as e:
        return _resp(400, {"error": str(e)})
    except ConflictError:
        return _resp(409, {"error": "Trip was updated concurrently; retry"})
    except Exception:
        log.exception("Unhandled error")
        return _resp(500, {"error": "Internal error"})


def _live_weather(trip_id: str) -> dict:
    """Fetch current visibility at the interchange from Open-Meteo and feed it to the trip."""
    from . import live
    trip = _load(trip_id)
    try:
        ev = live.fetch_visibility(trip["interchange"])
    except Exception as e:
        return _resp(502, {"error": f"Open-Meteo unavailable: {e}"})
    if not ev:
        return _resp(502, {"error": "Open-Meteo returned no visibility"})
    observed = ev["ts"]
    # Demo trips run on their own clock; stamp the report at trip time, keep the real observation time.
    ev = {**ev, "event_id": f"{ev['event_id']}-{trip['rev']}", "ts": trip["clock"],
          "payload": {**ev["payload"], "observed_at": observed,
                      "note": ev["payload"]["note"] + f" (live, observed {observed[11:16]} IST)"}}
    trip, res = _mutate(trip_id, lambda t: engine.process_event(t, ev))
    return _resp(200, {"result": res, "trip": trip})


def _refresh(trip_id: str, force: bool = False):
    """Live trips: fetch what is due outside the lock, then apply the events in one write."""
    from . import livetrip
    trip = _load(trip_id)
    if trip.get("mode") != "live":
        raise engine.TripError("Only live trips can be refreshed; demo trips use replay or manual events.")
    events, lv = livetrip.collect(trip, force=force)
    from datetime import datetime
    from . import timeutil as tu
    now = tu.iso(datetime.now(tu.IST))

    def apply(t):
        t["live"] = {**(t.get("live") or {}), **lv}
        _calibrate(t)
        res = {"outcome": "noop", "summary": "", "actions": []}
        summaries = []
        for ev in events:
            r = engine.process_event(t, ev, at=now)
            if r["outcome"] in ("applied", "ended"):
                summaries.append(r["summary"])
            res = {**r, "actions": res["actions"] + r.get("actions", [])}
        res["summary"] = "; ".join(summaries) or res["summary"]
        res["live"] = {k: lv.get(k) for k in ("error", "next_poll_note", "polls")}
        return res
    return _mutate(trip_id, apply)


def feed_handler(event, context=None):
    """EventBridge rule target: detail = {trip_id, event:{...}} from a train/weather feed."""
    detail = event.get("detail", {})
    trip_id = detail["trip_id"]
    _, res = _mutate(trip_id, lambda t: engine.process_event(t, detail["event"], at=detail.get("at")))
    log.info("feed event %s -> %s", trip_id, res)
    return res


def scheduler_handler(event, context=None):
    """EventBridge schedule (rate 5 min): refresh live weather and re-evaluate every active trip.

    Re-evaluating on a clock tick matters: as reports age, uncertainty grows and the
    risk can cross a threshold even without a new train update.
    """
    from . import live
    live_weather = os.environ.get("LIVE_WEATHER", "0") == "1"
    out = []
    weather_cache: dict = {}
    for trip_id in get_store().active_trip_ids():
        trip = _load(trip_id)
        if trip.get("replay"):  # demo trips run on the replay clock only
            continue
        if trip.get("mode") == "live":
            try:
                _, res = _refresh(trip_id)
                out.append({"trip_id": trip_id, **{k: res.get(k) for k in ("outcome", "summary", "actions")}})
            except Exception:
                log.exception("live refresh failed for %s", trip_id)
            continue
        st = trip["interchange"]
        if live_weather and st not in weather_cache:
            try:
                weather_cache[st] = live.fetch_visibility(st)
            except Exception as e:
                log.warning("weather fetch failed: %s", e)
                weather_cache[st] = None
        from . import timeutil as tu
        from datetime import datetime
        now = tu.iso(datetime.now(tu.IST))

        def step(t, wev=weather_cache.get(st)):
            res = engine.process_event(t, {"type": "clock", "source": "clock", "event_id": f"tick-{now}"}, at=now)
            if wev:
                res = engine.process_event(t, wev, at=now)
            return res
        _, res = _mutate(trip_id, step)
        out.append({"trip_id": trip_id, **res})
    log.info("scheduler processed %d trips", len(out))
    return {"processed": len(out), "results": out}
