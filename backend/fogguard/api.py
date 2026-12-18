"""Lambda handlers. The same code serves API Gateway, EventBridge and the local dev server.

Routes (HTTP API):
  GET  /health
  GET  /timetable
  POST /trips                       create a trip (optionally with a replay scenario)
  GET  /trips/{id}
  POST /trips/{id}/events           push a train / weather / cancellation / preference / approve event
  POST /trips/{id}/replay/next      deliver the next replay event (demo clock)
  POST /trips/{id}/ask              ask the Delay Concierge agent a question
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

from . import agents, data_access as da, engine
from .store import ConflictError, get_store

log = logging.getLogger("fogguard")
log.setLevel(logging.INFO)

CORS = {"Access-Control-Allow-Origin": os.environ.get("CORS_ORIGIN", "*"),
        "Access-Control-Allow-Headers": "content-type",
        "Access-Control-Allow-Methods": "GET,POST,OPTIONS"}


def _resp(status: int, body) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json", **CORS}, "body": json.dumps(body)}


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
            return trip, result
        except ConflictError:
            continue
    raise ConflictError(trip_id)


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
        if path == "/trips" and method == "POST":
            trip = engine.create_trip(body)
            get_store().put(trip)
            return _resp(201, trip)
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
