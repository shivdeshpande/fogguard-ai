"""Deterministic alternative search and ranking from the interchange."""
from __future__ import annotations

import math
from datetime import datetime

from . import data_access as da
from . import risk as rk
from . import timeutil as tu


def onward_candidates(interchange: str, destination: str, service_date: str,
                      trains: list[dict] | None = None) -> list[dict]:
    day = tu.day_name(service_date)
    out = []
    pool = trains if trains is not None else da.timetable()["trains"]
    by_leg = any(t.get("leg") for t in pool)  # live catalogues mark the onward options explicitly
    for t in pool:
        if by_leg:
            if t.get("leg") != "onward":
                continue
        elif t["from"] != interchange or t["to"] != destination:
            continue
        out.append({**t, "runs_today": day in t["days"]})
    return sorted(out, key=lambda t: tu.parse(t["dep"], service_date))


def rank_alternatives(*, interchange: str, destination: str, service_date: str, now: datetime,
                      eta: datetime, sigma_min: float, transfer_min: float,
                      cancelled: set[str], priority: str = "safest", max_risk: float = 0.2,
                      transfer_sigma_min: float = 0.0, dep_delays: dict | None = None,
                      trains: list[dict] | None = None) -> list[dict]:
    """Score every onward service; return them ranked, with a decision label each.

    Excludes services that are cancelled, already departed, or do not run today.
    'safest' ranks by risk bucket (5% steps) then arrival; 'fastest' ranks feasible
    services (risk <= max_risk) by arrival only.
    """
    rows = []
    for t in onward_candidates(interchange, destination, service_date, trains):
        sched_dep = tu.parse(t["dep"], service_date)
        arr = tu.parse(t["arr"], service_date)
        if arr < sched_dep:  # overnight rollover
            arr = tu.add_min(arr, 24 * 60)
        late = float((dep_delays or {}).get(t["id"], 0))
        dep, arr = tu.add_min(sched_dep, late), tu.add_min(arr, late)
        extra = float(t.get("extra_transfer_min", 0))
        row = {"train_id": t["id"], "name": t["name"], "dep": tu.iso(dep), "arr": tu.iso(arr),
               "sched_dep": tu.iso(sched_dep), "dep_delay_min": late, "from": t["from"],
               "extra_transfer_min": extra}
        if not t["runs_today"]:
            row.update(status="not_running", decision="NOT RUNNING", p_miss=None)
        elif t["id"] in cancelled:
            row.update(status="cancelled", decision="CANCELLED", p_miss=None)
        elif dep <= now:
            row.update(status="departed", decision="DEPARTED", p_miss=None)
        else:
            est = rk.estimate(eta, sigma_min, transfer_min + extra, dep, transfer_sigma_min)
            row.update(status="open", p_miss=round(est.p_miss, 4), slack_min=round(est.slack_min, 1),
                       decision="OPTION")
        rows.append(row)

    open_rows = [r for r in rows if r["status"] == "open"]
    feasible = [r for r in open_rows if r["p_miss"] <= max_risk]
    if priority == "fastest":
        feasible.sort(key=lambda r: r["arr"])
    else:
        feasible.sort(key=lambda r: (int(r["p_miss"] // 0.05), r["arr"]))
    for r in open_rows:
        if r["p_miss"] > max_risk:
            r["decision"] = "AVOID"
    for i, r in enumerate(feasible):
        r["rank"] = i + 1
        r["decision"] = "RECOMMEND" if i == 0 else ("BACKUP" if i == 1 else "OPTION")

    order = {id(r): i for i, r in enumerate(feasible)}
    rows.sort(key=lambda r: (0, order[id(r)]) if id(r) in order else (1, r["dep"]))
    return rows
