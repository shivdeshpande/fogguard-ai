"""Offline evaluation: FogGuard vs a timetable baseline on synthetic patchy-feed journeys.

Each simulated journey has a hidden true inbound delay. Train reports arrive noisily
(less noisy as the train gets closer), some are missing, duplicated or delivered out
of order; fog days have bigger, more uncertain delays; sometimes an onward train is
cancelled. Both policies see the same feed.

Baseline: take the latest report as received, point ETA + fixed 15 min buffer, and pick
the next scheduled service that fits. No uncertainty, no dedupe, no staleness handling.

The passenger has to act on the plan DECISION_LEAD_MIN before the train really arrives
(to buy a ticket, tell family, reach the right platform). We score the plan held then.
"""
from __future__ import annotations

import random
import statistics
import time
from functools import lru_cache

from . import engine
from . import routing
from . import timeutil as tu

SD = "2026-12-18"
SCHED_ARR = "08:20"
DECISION_LEAD_MIN = 30
ONWARD_IDS = ["OUT-0910", "OUT-1015", "OUT-1040", "OUT-1130", "OUT-1345", "OUT-1720"]


def _journey(rng: random.Random) -> dict:
    fog = rng.random() < 0.6
    true_delay = max(-5.0, rng.gauss(45, 30) if fog else rng.gauss(8, 10))
    vis = rng.uniform(60, 400) if fog else rng.uniform(1500, 8000)
    sched_arr = tu.parse(SCHED_ARR, SD)
    actual_arr = tu.add_min(sched_arr, true_delay)
    true_transfer = 15 + rng.uniform(-3, 8)
    start = tu.parse("06:00", SD)
    total = tu.minutes_between(start, actual_arr)
    reports = []
    t = start
    k = 0
    while True:
        t = tu.add_min(t, rng.uniform(8, 25))
        if t >= tu.add_min(actual_arr, -5):
            break
        if rng.random() < 0.3:  # patchy feed: report lost
            continue
        remaining = tu.minutes_between(t, actual_arr) / max(total, 1)
        # Earlier reports know only part of the eventual delay.
        seen = true_delay * (0.35 + 0.65 * (1 - remaining))
        noisy = seen + rng.gauss(0, 4 + 10 * remaining)
        k += 1
        reports.append({"event_id": f"r{k}", "ts": t, "delay": round(noisy)})
    feed = []
    for r in reports:
        deliver = r["ts"]
        if rng.random() < 0.12:  # delivered late (out of order)
            deliver = tu.add_min(deliver, rng.uniform(15, 35))
        feed.append({**r, "deliver": deliver})
        if rng.random() < 0.1:   # duplicate delivery
            feed.append({**r, "deliver": tu.add_min(deliver, 3)})
    cancel = None
    cancel_at = None
    if rng.random() < 0.25:
        cancel = rng.choice(ONWARD_IDS[:4])
        cancel_at = tu.add_min(start, rng.uniform(60, 150))
    return {"fog": fog, "vis": vis, "true_delay": true_delay, "actual_arr": actual_arr,
            "true_transfer": true_transfer, "feed": sorted(feed, key=lambda f: f["deliver"]),
            "cancel": cancel, "cancel_at": cancel_at}


def _best_arrival(j: dict, cancelled: set) -> str | None:
    need = tu.add_min(j["actual_arr"], j["true_transfer"])
    for r in sorted(routing.onward_candidates("NDLS", "CDG", SD), key=lambda r: r["arr"]):
        if r["runs_today"] and r["id"] not in cancelled and tu.parse(r["dep"], SD) >= need:
            return r["id"]
    return None


def _score(j: dict, plan_id: str | None, cancelled: set) -> dict:
    from . import data_access as da
    best = _best_arrival(j, cancelled)
    if plan_id is None or plan_id in cancelled:
        return {"missed": True, "extra_min": None}
    t = da.train(plan_id)
    dep = tu.parse(t["dep"], SD)
    missed = dep < tu.add_min(j["actual_arr"], j["true_transfer"])
    extra = None
    if not missed and best:
        extra = tu.minutes_between(tu.parse(da.train(best)["arr"], SD), tu.parse(t["arr"], SD))
    return {"missed": missed, "extra_min": extra}


def _events(j: dict):
    """Merged, delivery-ordered stream of (deliver_time, kind, data)."""
    evs = [(f["deliver"], "report", f) for f in j["feed"]]
    if j["cancel"]:
        evs.append((j["cancel_at"], "cancel", j["cancel"]))
    evs.append((tu.parse("06:30", SD), "weather", j["vis"]))
    return sorted(evs, key=lambda e: e[0])


def _run_fogguard(j: dict) -> dict:
    trip = engine.create_trip({"start_clock": tu.iso(tu.parse("06:00", SD))})
    decision_t = tu.add_min(j["actual_arr"], -DECISION_LEAD_MIN)
    plan_at_decision = trip["plan"]["train_id"]
    first_alert = None
    lat = []
    for at, kind, data in _events(j):
        if decision_t is not None and at > decision_t:
            # tick the clock to the decision time so staleness is accounted for
            engine.process_event(trip, {"type": "clock", "source": "clock", "event_id": f"tick-{at}"}, at=decision_t)
            plan_at_decision = trip["plan"]["train_id"] if trip["status"] == "monitoring" else None
            decision_t = None
        if kind == "report":
            ev = {"type": "train_status", "source": "train", "event_id": data["event_id"], "ts": tu.iso(data["ts"]),
                  "payload": {"train_id": "IN-0545", "delay_min": data["delay"]}}
        elif kind == "cancel":
            ev = {"type": "cancellation", "source": "service", "ts": tu.iso(at), "payload": {"train_id": data}}
        else:
            ev = {"type": "weather", "source": "weather", "ts": tu.iso(at), "payload": {"station": "NDLS", "visibility_m": data}}
        n_alerts = len(trip["alerts"])
        t0 = time.perf_counter()
        engine.process_event(trip, ev, at=at)
        lat.append((time.perf_counter() - t0) * 1000)
        if first_alert is None and len(trip["alerts"]) > n_alerts:
            first_alert = at
    if decision_t is not None:
        engine.process_event(trip, {"type": "clock", "source": "clock", "event_id": "tick-final"}, at=decision_t)
        plan_at_decision = trip["plan"]["train_id"] if trip["status"] == "monitoring" else None
    return {"plan": plan_at_decision, "alerts": len(trip["alerts"]), "first_alert": first_alert,
            "plan_changes": trip["plan"]["version"] - 1, "latency_ms": statistics.mean(lat) if lat else 0}


def _run_baseline(j: dict) -> dict:
    from . import data_access as da
    cancelled: set = set()
    delay = 0.0
    sched = tu.parse(SCHED_ARR, SD)
    plan = "OUT-0910"
    alerts = changes = 0
    first_alert = None
    decision_t = tu.add_min(j["actual_arr"], -DECISION_LEAD_MIN)
    plan_at_decision = None

    def choose():
        need = tu.add_min(sched, delay + 15)
        for r in routing.onward_candidates("NDLS", "CDG", SD):
            if r["runs_today"] and r["id"] not in cancelled and tu.parse(r["dep"], SD) >= need:
                return r["id"]
        return None

    for at, kind, data in _events(j):
        if plan_at_decision is None and at > decision_t:
            plan_at_decision = plan or "none"
        if kind == "report":
            delay = data["delay"]          # latest received, even if it is older or duplicated
        elif kind == "cancel":
            cancelled.add(data)
        else:
            continue
        cur_ok = plan and plan not in cancelled and tu.parse(da.train(plan)["dep"], SD) >= tu.add_min(sched, delay + 15)
        if not cur_ok:
            new = choose()
            if new != plan:
                plan = new
                changes += 1
                alerts += 1
                first_alert = first_alert or at
    if plan_at_decision is None:
        plan_at_decision = plan or "none"
    return {"plan": None if plan_at_decision == "none" else plan_at_decision, "alerts": alerts,
            "first_alert": first_alert, "plan_changes": changes, "latency_ms": None}


def _summ(rows: list[dict], journeys: list[dict]) -> dict:
    n = len(rows)
    missed = sum(r["missed"] for r in rows)
    extras = [r["extra_min"] for r in rows if r["extra_min"] is not None]
    need_change = [i for i, j in enumerate(journeys) if rows[i].get("_needs_change")]
    leads = []
    for r, j in zip(rows, journeys):
        if r["first_alert"] is not None and r["_needs_change"]:
            leads.append(tu.minutes_between(r["first_alert"], j["actual_arr"]))
    return {
        "missed_connection_rate": round(missed / n, 3),
        "missed_connections": missed,
        "avg_extra_wait_min": round(statistics.mean(extras), 1) if extras else 0,
        "alerts_per_trip": round(sum(r["alerts"] for r in rows) / n, 2),
        "plan_changes_per_trip": round(sum(r["plan_changes"] for r in rows) / n, 2),
        "avg_alert_lead_min": round(statistics.mean(leads), 1) if leads else None,
        "trips_needing_change": len(need_change),
        "avg_replan_latency_ms": (round(statistics.mean(r["latency_ms"] for r in rows), 3)
                                  if rows[0]["latency_ms"] is not None else None),
    }


@lru_cache(maxsize=4)
def run(n: int = 300, seed: int = 7) -> dict:
    rng = random.Random(seed)
    journeys = [_journey(rng) for _ in range(n)]
    fg_rows, bl_rows = [], []
    for j in journeys:
        cancelled = {j["cancel"]} if j["cancel"] else set()
        needs_change = _best_arrival(j, cancelled) != "OUT-0910"
        for runner, rows in ((_run_fogguard, fg_rows), (_run_baseline, bl_rows)):
            res = runner(j)
            rows.append({**res, **_score(j, res["plan"], cancelled), "_needs_change": needs_change})
    return {
        "n_trips": n, "seed": seed, "fog_share": round(sum(j["fog"] for j in journeys) / n, 2),
        "decision_lead_min": DECISION_LEAD_MIN,
        "fogguard": _summ(fg_rows, journeys),
        "baseline": _summ(bl_rows, journeys),
        "note": ("Synthetic journeys with patchy, noisy, duplicated and out-of-order delay reports on the "
                 "illustrative corridor. Plans are scored as held 30 min before the true arrival."),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(run(), indent=2))
