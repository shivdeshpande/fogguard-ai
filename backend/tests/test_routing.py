from fogguard import routing
from fogguard import timeutil as tu

SD = "2026-12-18"  # a Friday


def rank(**kw):
    args = dict(interchange="NDLS", destination="CDG", service_date=SD, now=tu.parse("07:24", SD),
                eta=tu.parse("09:15", SD), sigma_min=15, transfer_min=15, cancelled=set())
    args.update(kw)
    return {r["train_id"]: r for r in routing.rank_alternatives(**args)}


def test_storyboard_ranking():
    rows = rank()
    assert rows["OUT-0910"]["decision"] == "AVOID"
    assert rows["OUT-1015"]["decision"] == "RECOMMEND"
    assert rows["OUT-1040"]["decision"] == "BACKUP"


def test_excludes_cancelled_departed_and_not_running():
    rows = rank(cancelled={"OUT-1015"}, now=tu.parse("08:05", SD))
    assert rows["OUT-1015"]["decision"] == "CANCELLED"
    assert rows["OUT-0740"]["decision"] == "DEPARTED"
    assert rows["OUT-1200"]["decision"] == "NOT RUNNING"  # weekend only
    assert rows["OUT-1040"]["decision"] == "RECOMMEND"


def test_departure_delay_of_onward_train_counts():
    # If the 09:10 itself leaves 40 min late, the connection becomes safe.
    rows = rank(dep_delays={"OUT-0910": 60})
    assert rows["OUT-0910"]["decision"] == "RECOMMEND"
    assert rows["OUT-0910"]["dep"].endswith("10:10+05:30")


def test_fastest_priority_prefers_earliest_feasible_arrival():
    # 09:10 has ~16% risk: acceptable (<=20%) but not in the safest bucket
    fastest = rank(priority="fastest", eta=tu.parse("08:47", SD), sigma_min=8)
    safest = rank(priority="safest", eta=tu.parse("08:47", SD), sigma_min=8)
    assert fastest["OUT-0910"]["decision"] == "RECOMMEND"
    assert safest["OUT-1015"]["decision"] == "RECOMMEND"
