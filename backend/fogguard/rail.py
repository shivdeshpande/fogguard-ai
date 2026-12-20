"""Live Indian Railways data from RailRadar (https://railradar.in/docs).

  GET /v1/trains/between/{from}/{to}?date=YYYY-MM-DD   services between two stations
  GET /v1/trains/{number}/live?date=YYYY-MM-DD          running status (date = train start date)

Auth: Authorization: Bearer <key>. The key comes from RAILRADAR_API_KEY, or from the SSM
SecureString named by RAILRADAR_KEY_PARAM (how the Lambdas get it). The free tier is
500 requests/month, so every call goes through a small budget (RAIL_DAILY_BUDGET calls
per IST day, default 15) and between-station searches are cached for 6 hours.

Field names follow the published docs; parsing is defensive because positions are
crowd-sourced and some fields can be missing.
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

from . import data_access as da
from . import timeutil as tu

log = logging.getLogger("fogguard.rail")
BASE = os.environ.get("RAILRADAR_BASE", "https://api.railradar.in")
CACHE_HOURS = 6


class RailError(Exception):
    def __init__(self, msg: str, status: int | None = None, code: str | None = None):
        super().__init__(msg)
        self.status, self.code = status, code


_key_cache: dict = {}


def api_key() -> str | None:
    if os.environ.get("RAILRADAR_API_KEY"):
        return os.environ["RAILRADAR_API_KEY"]
    param = os.environ.get("RAILRADAR_KEY_PARAM")
    if not param:
        return None
    import time
    # Cache a found key for the container's life; re-check a missing one every minute,
    # so adding the parameter takes effect without a redeploy.
    if _key_cache.get("v") or time.time() - _key_cache.get("t", 0) > 60:
        if not _key_cache.get("v"):
            try:
                import boto3
                _key_cache["v"] = boto3.client("ssm").get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
            except Exception as e:  # parameter not created yet
                log.warning("RailRadar key not available from SSM %s: %s", param, type(e).__name__)
                _key_cache["v"] = None
            _key_cache["t"] = time.time()
    return _key_cache.get("v")


def configured() -> bool:
    return bool(api_key())


# ------------------------------------------------------------------ budget + cache (stored as meta items)

def _store():
    from .store import get_store
    return get_store()


def _today() -> str:
    return datetime.now(tu.IST).date().isoformat()


def usage() -> dict:
    doc = _store().get("meta:rail-usage") or {}
    day = _today()
    return {"day": day, "used_today": doc.get("days", {}).get(day, 0),
            "daily_budget": int(os.environ.get("RAIL_DAILY_BUDGET", "15")),
            "remaining_month": doc.get("remaining_month"), "last_error": doc.get("last_error"),
            "configured": configured()}


def _record_call(remaining_month: str | None, error: str | None = None) -> None:
    st = _store()
    doc = st.get("meta:rail-usage") or {"trip_id": "meta:rail-usage", "status": "meta", "rev": 0, "days": {}}
    day = _today()
    doc["days"] = {k: v for k, v in doc["days"].items() if k >= (date.fromisoformat(day) - timedelta(days=35)).isoformat()}
    doc["days"][day] = doc["days"].get(day, 0) + 1
    if remaining_month is not None:
        doc["remaining_month"] = int(remaining_month)
    doc["last_error"] = error
    doc["rev"] = doc.get("rev", 0) + 1
    st.put(doc)


def budget_left() -> int:
    u = usage()
    left = u["daily_budget"] - u["used_today"]
    if u["remaining_month"] is not None:
        left = min(left, u["remaining_month"] - 5)
    return left


def _get(path: str, params: dict | None = None, timeout: float = 10.0) -> dict:
    key = api_key()
    if not key:
        raise RailError("Live rail data is not configured (no RailRadar API key).", code="NOT_CONFIGURED")
    if budget_left() <= 0:
        raise RailError("Daily live-data budget used up; FogGuard keeps estimating from the last report.",
                        code="BUDGET")
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json",
                                               "User-Agent": "fogguard/1.0"})
    try:
        for attempt in (1, 2):  # one retry: connections to the API occasionally fail to open
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = json.load(resp)
                    _record_call(resp.headers.get("X-RateLimit-Remaining-Month"))
                break
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e)
        except Exception:
            err = {}
        code = (err.get("error") or {}).get("code") if isinstance(err.get("error"), dict) else err.get("code")
        msg = (err.get("error") or {}).get("message") if isinstance(err.get("error"), dict) else err.get("message")
        _record_call(e.headers.get("X-RateLimit-Remaining-Month") if e.headers else None, f"{e.code} {code or ''}")
        raise RailError(msg or f"RailRadar HTTP {e.code}", status=e.code, code=code) from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise RailError(f"RailRadar unreachable: {e}", code="NETWORK") from e
    if isinstance(body, dict) and body.get("success") is False:
        raise RailError(str(body.get("error") or "RailRadar error"), code="API")
    return body.get("data", body) if isinstance(body, dict) else body


# ------------------------------------------------------------------ helpers

def _hhmm(v) -> str | None:
    """'05:45', '05:45:00', 345 (minutes), or ISO -> 'HH:MM'."""
    if v is None or v == "" or v == "--":
        return None
    if isinstance(v, (int, float)):
        return f"{int(v) // 60 % 24:02d}:{int(v) % 60:02d}"
    s = str(v)
    if "T" in s:
        return tu.hhmm(tu.parse(s))
    return s[:5] if len(s) >= 5 and s[2] == ":" else None


def _first(d: dict, *keys, default=None):
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                break
        if cur not in (None, ""):
            return cur
    return default


def _at(day: str, hhmm: str, plus_days: int = 0) -> datetime:
    return tu.add_min(tu.parse(hhmm, day), plus_days * 1440)


# ------------------------------------------------------------------ trains between stations

def trains_between(frm: str, to: str, day: str, by_city: bool = True) -> list[dict]:
    """Services leaving `frm` on `day` (IST date) that call at `to` later.

    by_city=True searches every station in both cities (e.g. New Delhi, Old Delhi, Sarai Rohilla,
    Nizamuddin), so each row carries its own actual `from`/`to` station codes.
    Returns catalogue rows: {id, number, name, from, to, dep, arr (ISO), start_date, days}.
    """
    frm, to = frm.upper(), to.upper()
    ck = f"meta:between:{frm}:{to}:{day}:{'city' if by_city else 'stn'}"
    cached = _store().get(ck)
    if cached and tu.minutes_between(tu.parse(cached["fetched_at"]), datetime.now(tu.IST)) < CACHE_HOURS * 60:
        return cached["trains"]
    params = {"date": day, **({"byCity": "true"} if by_city else {})}
    data = _get(f"/v1/trains/between/{frm}/{to}", params)
    raw = data.get("trains", []) if isinstance(data, dict) else data
    out = []
    for item in raw or []:
        tr = item.get("train", item)
        number = str(_first(tr, "number", "trainNumber", "train_number", default="")).strip()
        dep = _hhmm(_first(item, "from.departure", "from.scheduledDeparture", "departure", "fromDeparture"))
        arr = _hhmm(_first(item, "to.arrival", "to.scheduledArrival", "arrival", "toArrival"))
        if not number or not dep or not arr:
            continue
        from_day = int(_first(item, "from.day", "fromDay", default=1) or 1)
        to_day = int(_first(item, "to.day", "toDay", default=from_day) or from_day)
        dep_at = _at(day, dep)
        arr_at = _at(day, arr, to_day - from_day)
        if arr_at <= dep_at:  # overnight even when day offsets are missing
            arr_at = tu.add_min(arr_at, 1440)
        start = (date.fromisoformat(day) - timedelta(days=from_day - 1)).isoformat()
        f_code = str(_first(item, "from.code", default=frm)).upper()
        t_code = str(_first(item, "to.code", default=to)).upper()
        out.append({"id": number, "number": number, "name": str(_first(tr, "name", "trainName", default=number)),
                    "from": f_code, "to": t_code,
                    "from_name": _first(item, "from.name", default=da.station_name(f_code)),
                    "to_name": _first(item, "to.name", default=da.station_name(t_code)),
                    "dep": tu.iso(dep_at), "arr": tu.iso(arr_at), "start_date": start,
                    "days": tu.DAY_NAMES, "live": True,
                    "duration_min": round(tu.minutes_between(dep_at, arr_at))})
    out.sort(key=lambda t: t["dep"])
    _store().put({"trip_id": ck, "status": "meta", "rev": 0, "fetched_at": tu.iso(datetime.now(tu.IST)),
                  "trains": out})
    return out


# ------------------------------------------------------------------ live running status

def live_status(number: str, start_date: str, watch_station: str) -> dict:
    """Normalised running status of `number` (journey started `start_date`), seen from `watch_station`.

    Returns {state, delay_min, ts, at_station, arrived_at, departed_at, current, note}
    state: not_started | running | arrived | departed_watch | completed | unknown
    """
    try:
        d = _get(f"/v1/trains/{number}/live", {"date": start_date})
    except RailError as e:
        if e.status == 422 or e.code == "TRAIN_NOT_RUNNING":
            return {"state": "not_started", "delay_min": None, "ts": None, "note": "Train not running yet on this date."}
        raise
    watch = watch_station.upper()
    now = datetime.now(tu.IST)
    ts_raw = _first(d, "lastUpdatedAt", "updatedAt", "meta.timestamp")
    ts = tu.parse(ts_raw) if ts_raw else now
    if ts > now:
        ts = now
    cur = d.get("currentLocation") or {}
    delay = _first(cur, "delayMinutes") if cur else None
    if delay is None:
        delay = _first(d, "delayMinutes", "delay", default=0)
    route = d.get("route") or []
    w = next((r for r in route if str(r.get("stationCode", "")).upper() == watch), None)
    cur_code = str(cur.get("stationCode", "")).upper()
    cur_seq = cur.get("sequence")
    status = str(d.get("status", "")).lower()
    res = {"state": "running", "delay_min": float(delay or 0), "ts": tu.iso(ts),
           "current": {"code": cur_code, "name": cur.get("stationName") or da.station_name(cur_code),
                       "status": cur.get("status"), "speed_kmh": cur.get("speedKmh")},
           "at_station": None, "arrived_at": None, "departed_at": None, "note": None}
    if status in ("not_started", "not-started", "yet_to_start", "scheduled"):
        res.update(state="not_started", delay_min=None, ts=None)
        return res
    if w is not None:
        if w.get("platform"):
            res["platform"] = str(w["platform"])  # expected arrival platform (verify on station boards)
        w_status = str(w.get("status", "")).lower()
        w_seq = w.get("sequence")
        arr_delay = _first(w, "delayArrival", "arrivalDelay")
        if arr_delay is not None and w_status in ("upcoming", "", "scheduled", "expected"):
            # RailRadar predicts the arrival at each upcoming halt (provenance "predicted").
            res["delay_min"] = float(arr_delay)
            res["predicted_arrival"] = _first(w, "actualArrival")
        passed = w_status in ("arrived", "departed", "at-station", "passed") or (
            cur_seq is not None and w_seq is not None and int(cur_seq) > int(w_seq))
        at_now = cur_code == watch and str(cur.get("status", "")).lower() in ("at-station", "arrived")
        if passed or at_now:
            # Actual times are ISO in the docs; a bare HH:MM can't be dated safely, so use the report time.
            actual = _first(w, "actualArrival", "actualDeparture")
            arrived = tu.parse(actual) if actual and "T" in str(actual) else ts
            if arrived > now:
                arrived = now
            res.update(state="arrived", arrived_at=tu.iso(arrived))
    # The route up to the change station: for the fog map and the fog-ahead delay model.
    w_seq = int(w["sequence"]) if w is not None and w.get("sequence") is not None else None
    pts = []
    for r in route:
        if w_seq is not None and r.get("sequence") is not None and int(r["sequence"]) > w_seq:
            break
        code = str(r.get("stationCode", "")).upper()
        st = da.station(code)
        if not st:
            continue
        eta = _first(r, "actualArrival", "scheduledArrival", "actualDeparture", "scheduledDeparture")
        pts.append({"code": code, "name": r.get("stationName") or st["name"], "lat": st["lat"], "lon": st["lon"],
                    "status": str(r.get("status", "")).lower(), "halt": bool(r.get("isHalt")),
                    "eta": tu.iso(tu.parse(eta)) if eta and "T" in str(eta) else None,
                    "km": r.get("distance"),
                    "sched": tu.iso(tu.parse(sa)) if (sa := _first(r, "scheduledArrival", "scheduledDeparture")) and "T" in str(sa) else None,
                    "delay": _first(r, "delayArrival", "delayDeparture")})
    res["route"] = pts
    if status in ("completed", "reached", "terminated", "arrived") and res["state"] == "running":
        res["state"] = "completed"
    return res
