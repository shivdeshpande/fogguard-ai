"""FogGuard grades itself, and learns.

Every time the engine evaluates a trip it logs what it predicted (ETA at the change station,
its uncertainty sigma, the miss risk of the original connection, the fog delay it added, and
RailRadar's own prediction when there is one). When the train actually reaches the change
station, every one of those predictions is scored:

  * arrival error (minutes) and whether the actual time fell inside FogGuard's 80% band
  * Brier score of the miss risk against what really happened to the connection
  * FogGuard vs RailRadar's own prediction, made at the same moments

Real outcomes (live trips, and back-tests on real completed train runs) then tune two numbers
the engine uses for live trips:

  sigma_k  scales the uncertainty so that the 80% band really contains ~80% of arrivals
  fog_k    scales the fog-ahead slowdown by how much delay fog actually caused

Both are shrunk towards 1.0 (a prior worth a few trips) and clamped, so one odd night cannot
swing the model. Bundled replay scenarios are scored too but never used for learning.
"""
from __future__ import annotations

import math
import time
from datetime import datetime

from . import risk as rk
from . import timeutil as tu

Z80 = 1.2816
BOARD = "meta:scoreboard"
MAX_TRIPS = 150
_params_cache: dict = {}


def _store():
    from .store import get_store
    return get_store()


# ------------------------------------------------------------------ logging predictions

def log_prediction(trip: dict, eta: datetime, sigma: float, fog_min: float) -> None:
    """Called by the engine on every evaluation before the train reaches the change station."""
    w = trip["world"]
    orig = next((a for a in trip.get("alternatives", []) if a["train_id"] == trip["legs"]["onward"]["train_id"]), None)
    rr = ((trip.get("live") or {}).get("last") or {}).get("predicted_arrival")
    snap = {"at": trip["clock"], "eta": tu.iso(eta), "sigma": round(sigma, 2), "reported": w.get("inbound_delay_min") or 0,
            "fog": round(fog_min, 1), "p_orig": None if not orig or orig.get("status") != "open" else round(orig["p_miss"], 4),
            "rr": tu.iso(tu.parse(rr)) if rr and "T" in str(rr) else None}
    log = trip.setdefault("predictions", [])
    if log and (log[-1]["at"] == snap["at"] or
                (tu.minutes_between(tu.parse(log[-1]["at"]), tu.parse(snap["at"])) < 5 and log[-1]["eta"] == snap["eta"])):
        log[-1] = snap
        return
    log.append(snap)
    if len(log) > 80:
        del log[1:3]  # keep the earliest prediction and thin the middle


# ------------------------------------------------------------------ scoring one trip

def grade_trip(trip: dict) -> dict | None:
    w = trip["world"]
    if not w.get("inbound_arrived_at"):
        return None
    actual = tu.parse(w["inbound_arrived_at"])
    snaps = [s for s in trip.get("predictions", []) if tu.parse(s["at"]) < actual]
    if not snaps:
        return None
    onward = trip["legs"]["onward"]
    dep = tu.add_min(tu.parse(onward["dep"]), (w.get("dep_delays") or {}).get(onward["train_id"], 0))
    row = next((a for a in trip.get("alternatives", []) if a["train_id"] == onward["train_id"]), {})
    xfer = trip["passenger"]["transfer_min"] + float(row.get("extra_transfer_min", 0))
    missed = 1.0 if tu.add_min(actual, xfer) > dep else 0.0
    sched = tu.parse(trip["legs"]["inbound"]["sched_arr"])

    pts = []
    for s in snaps:
        err = tu.minutes_between(tu.parse(s["eta"]), actual)
        p = {"lead": round(tu.minutes_between(tu.parse(s["at"]), actual)), "err": round(err, 1),
             "z": round(err / s["sigma"], 3) if s["sigma"] > 0 else None,
             "in80": abs(err) <= Z80 * s["sigma"] if s["sigma"] > 0 else None,
             "p": s.get("p_orig")}
        if s.get("rr"):
            p["rr_err"] = round(tu.minutes_between(tu.parse(s["rr"]), actual), 1)
        if s.get("fog", 0) > 0 and p["lead"] >= 30:
            # delay that built up after this prediction, versus the fog slowdown FogGuard added for it
            p["fog_pred"] = s["fog"]
            p["fog_obs"] = round(max(0.0, tu.minutes_between(tu.add_min(sched, s["reported"]), actual)), 1)
        pts.append(p)
    return _summarise(pts, {
        "trip_id": trip["trip_id"], "kind": "live" if trip.get("mode") == "live" else "replay",
        "train": f"{trip['legs']['inbound']['train_id']} {trip['legs']['inbound']['name']}",
        "station": trip["interchange"], "actual": tu.iso(actual), "missed": missed,
        "graded_at": tu.iso(datetime.now(tu.IST))})


def _summarise(pts: list[dict], head: dict) -> dict:
    errs = [abs(p["err"]) for p in pts]
    rr = [abs(p["rr_err"]) for p in pts if p.get("rr_err") is not None]
    cov = [p["in80"] for p in pts if p.get("in80") is not None]
    brier = [(p["p"] - head.get("missed", 0)) ** 2 for p in pts if p.get("p") is not None]
    return {**head, "n": len(pts),
            "mae": round(sum(errs) / len(errs), 1),
            "rr_mae": round(sum(rr) / len(rr), 1) if rr else None, "rr_n": len(rr),
            "cover80": round(sum(cov) / len(cov), 3) if cov else None,
            "brier": round(sum(brier) / len(brier), 4) if brier else None,
            "points": _thin(pts, 40)}


def _thin(xs: list, n: int) -> list:
    if len(xs) <= n:
        return xs
    step = (len(xs) - 1) / (n - 1)
    return [xs[round(i * step)] for i in range(n)]


# ------------------------------------------------------------------ back-test on a real completed run

def backtest(number: str, start_date: str, station: str) -> dict:
    """Score FogGuard's arrival model on a real run that has already reached `station`.

    At each earlier stop the train actually passed, FogGuard (without hindsight) would have
    predicted: scheduled arrival + delay known at that stop, with its usual uncertainty.
    Those predictions are compared with the real arrival. One RailRadar call.
    """
    from . import rail
    st = rail.live_status(number, start_date, station)
    route = st.get("route") or []
    if st.get("state") != "arrived" or not route or route[-1]["code"] != station.upper():
        raise ValueError(f"Train {number} has not reached {station.upper()} yet on that run; pick a finished run.")
    target = route[-1]
    actual = tu.parse(st["arrived_at"])
    sched = tu.parse(target["sched"]) if target.get("sched") else None
    if not sched:
        raise ValueError("RailRadar did not return the scheduled time for that station.")
    pts = []
    for p in route[:-1]:
        if not p.get("eta") or p.get("status") not in ("departed", "passed", "arrived", "at-station"):
            continue
        at = tu.parse(p["eta"])
        if at >= actual:
            continue
        known = p.get("delay")
        if known is None and p.get("sched"):
            known = tu.minutes_between(tu.parse(p["sched"]), at)
        if known is None:
            continue
        eta = tu.add_min(sched, known)
        sigma = rk.delay_sigma(None, 0.0)
        err = tu.minutes_between(eta, actual)
        pts.append({"lead": round(tu.minutes_between(at, actual)), "err": round(err, 1), "z": round(err / sigma, 3),
                    "in80": abs(err) <= Z80 * sigma, "p": None, "from": p["code"]})
    if len(pts) < 3:
        raise ValueError("Not enough passed stops with times to grade this run.")
    res = _summarise(pts, {"trip_id": f"bt-{number}-{start_date}-{station.upper()}", "kind": "backtest",
                           "train": f"{number}", "station": station.upper(), "actual": tu.iso(actual),
                           "graded_at": tu.iso(datetime.now(tu.IST))})
    record(res)
    return res


# ------------------------------------------------------------------ scoreboard + learning

def record(result: dict) -> dict:
    st = _store()
    doc = st.get(BOARD) or {"trip_id": BOARD, "status": "meta", "rev": 0, "trips": [], "history": []}
    doc["trips"] = [t for t in doc["trips"] if t["trip_id"] != result["trip_id"]] + [result]
    doc["trips"] = doc["trips"][-MAX_TRIPS:]
    params = learn(doc["trips"])
    if not doc["history"] or doc["history"][-1]["sigma_k"] != params["sigma_k"] or doc["history"][-1]["fog_k"] != params["fog_k"]:
        doc["history"].append({"at": result["graded_at"], **{k: params[k] for k in ("sigma_k", "fog_k", "real_points")},
                               "from": result["trip_id"]})
        doc["history"] = doc["history"][-60:]
    doc["params"] = params
    doc["rev"] = doc.get("rev", 0) + 1
    st.put(doc)
    _params_cache.clear()
    return params


def learn(trips: list[dict]) -> dict:
    real = [p for t in trips if t["kind"] in ("live", "backtest") for p in t.get("points", [])]
    zs = [p["z"] for p in real if p.get("z") is not None]
    # sigma_k: RMS of z means the band is right at 1.0; >1 means FogGuard was over-confident.
    prior = 20
    rms = math.sqrt((sum(z * z for z in zs) + prior) / (len(zs) + prior)) if zs else 1.0
    sigma_k = round(min(2.5, max(0.8, rms)), 2)
    fog_pairs = [(p["fog_obs"], p["fog_pred"]) for t in trips if t["kind"] == "live"
                 for p in t.get("points", []) if p.get("fog_pred")]
    fog_prior = 60.0
    fog_k = (sum(o for o, _ in fog_pairs) + fog_prior) / (sum(f for _, f in fog_pairs) + fog_prior) if fog_pairs else 1.0
    fog_k = round(min(2.0, max(0.5, fog_k)), 2)
    return {"sigma_k": sigma_k, "fog_k": fog_k, "real_points": len(zs), "fog_points": len(fog_pairs)}


def params() -> dict:
    """Learned parameters for live trips (cached for 5 minutes per container)."""
    if _params_cache.get("t", 0) > time.time() - 300:
        return _params_cache["v"]
    try:
        doc = _store().get(BOARD) or {}
        v = doc.get("params") or {"sigma_k": 1.0, "fog_k": 1.0, "real_points": 0, "fog_points": 0}
    except Exception:
        v = {"sigma_k": 1.0, "fog_k": 1.0, "real_points": 0, "fog_points": 0}
    _params_cache.update(t=time.time(), v=v)
    return v


def scoreboard() -> dict:
    doc = _store().get(BOARD) or {"trips": [], "history": []}
    trips = doc["trips"]

    def agg(kind_set):
        ts = [t for t in trips if t["kind"] in kind_set]
        pts = [p for t in ts for p in t.get("points", [])]
        if not pts:
            return {"trips": len(ts), "n": 0}
        errs = [abs(p["err"]) for p in pts]
        rr = [(abs(p["err"]), abs(p["rr_err"])) for p in pts if p.get("rr_err") is not None]
        cov = [p["in80"] for p in pts if p.get("in80") is not None]
        br = [(p["p"] - t.get("missed", 0)) ** 2 for t in ts for p in t.get("points", []) if p.get("p") is not None]
        lead_bins = []
        for lo, hi, label in ((0, 30, "< 30 min"), (30, 90, "30-90 min"), (90, 180, "1.5-3 h"), (180, 10 ** 6, "3 h +")):
            e = [abs(p["err"]) for p in pts if lo <= p["lead"] < hi]
            c = [p["in80"] for p in pts if lo <= p["lead"] < hi and p.get("in80") is not None]
            if e:
                lead_bins.append({"label": label, "n": len(e), "mae": round(sum(e) / len(e), 1),
                                  "cover80": round(sum(c) / len(c), 3) if c else None})
        calib = []
        for lo, hi in ((0, .2), (.2, .5), (.5, .8), (.8, 1.01)):
            sel = [(p["p"], t.get("missed", 0)) for t in ts for p in t.get("points", [])
                   if p.get("p") is not None and lo <= p["p"] < hi]
            if sel:
                calib.append({"bin": f"{round(lo * 100)}-{min(100, round(hi * 100))}%", "n": len(sel),
                              "said": round(sum(a for a, _ in sel) / len(sel), 3),
                              "happened": round(sum(b for _, b in sel) / len(sel), 3)})
        return {"trips": len(ts), "n": len(pts), "mae": round(sum(errs) / len(errs), 1),
                "cover80": round(sum(cov) / len(cov), 3) if cov else None,
                "brier": round(sum(br) / len(br), 4) if br else None,
                "vs_railradar": {"n": len(rr), "fogguard_mae": round(sum(a for a, _ in rr) / len(rr), 1),
                                 "railradar_mae": round(sum(b for _, b in rr) / len(rr), 1)} if rr else None,
                "by_lead": lead_bins, "calibration": calib}

    return {"real": agg({"live", "backtest"}), "replay": agg({"replay"}),
            "params": doc.get("params") or {"sigma_k": 1.0, "fog_k": 1.0, "real_points": 0, "fog_points": 0},
            "history": doc.get("history", []),
            "recent": [{k: t.get(k) for k in ("trip_id", "kind", "train", "station", "actual", "n", "mae", "rr_mae",
                                               "cover80", "brier", "missed", "graded_at")} for t in reversed(trips[-12:])]}


def summary_text() -> str:
    sb = scoreboard()
    r, p = sb["real"], sb["params"]
    if not r.get("n"):
        return ("FogGuard grades every prediction once the train arrives. No real outcomes graded yet; "
                "the first live trip to reach its change station will start the scoreboard.")
    out = [f"<b>FogGuard track record</b> (real trains: {r['trips']} runs, {r['n']} predictions)",
           f"Average arrival error: {r['mae']} min",
           f"80% band contained: {round(r['cover80'] * 100)}% of arrivals" if r.get("cover80") is not None else ""]
    if r.get("vs_railradar"):
        v = r["vs_railradar"]
        out.append(f"Vs RailRadar's own prediction: FogGuard {v['fogguard_mae']} min, RailRadar {v['railradar_mae']} min "
                   f"({v['n']} paired predictions)")
    out.append(f"Learned so far: uncertainty x{p['sigma_k']}, fog slowdown x{p['fog_k']}")
    return "\n".join(x for x in out if x)
