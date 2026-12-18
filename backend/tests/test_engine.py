import pytest

from fogguard import engine


def run_replay(**spec):
    t = engine.create_trip({"scenario": "fog_demo", **spec})
    log = []
    while True:
        r = engine.replay_next(t)
        if r["outcome"] == "replay_done":
            return t, log
        log.append((r, t["plan"]["train_id"], t["plan"]["version"]))


def test_full_storyboard_replay():
    t, log = run_replay()
    outcomes = [r["outcome"] for r, *_ in log]
    assert outcomes == ["applied", "applied", "applied", "duplicate", "stale_rejected",
                        "applied", "applied", "applied", "applied", "ended"]
    # +55 min delay -> recommend 10:15, backup 10:40
    r, train, v = log[2]
    assert train == "OUT-1015" and v == 2
    # cancellation of 10:15 -> 10:40 becomes the new plan
    r, train, v = log[5]
    assert train == "OUT-1040" and v == 3
    assert t["plan"]["status"] == "approved"
    assert t["status"] == "ended"
    # exactly two alerts: one per material change; duplicates/stale reports alert nobody
    assert [a["plan_version"] for a in t["alerts"]] == [2, 3]


def test_duplicate_and_out_of_order_do_not_change_state():
    t, log = run_replay()
    dup = log[3][0]
    stale = log[4][0]
    assert dup["actions"] == [] and stale["actions"] == []


def test_keep_original_when_delay_is_small():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30"})
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:00",
                             "payload": {"train_id": "IN-0545", "delay_min": 10}}, at="07:00")
    assert t["plan"]["train_id"] == "OUT-0910" and t["plan"]["version"] == 1
    assert t["alerts"] == []


def test_revert_to_original_if_delay_recovers():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30"})
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:00",
                             "payload": {"train_id": "IN-0545", "delay_min": 60}}, at="07:00")
    assert t["plan"]["train_id"] != "OUT-0910"
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:10",
                             "payload": {"train_id": "IN-0545", "delay_min": 0}}, at="07:10")
    assert t["plan"]["train_id"] == "OUT-0910" and t["plan"]["status"] == "original"
    assert t["alerts"][-1]["title"] == "Original connection is safe again"


def test_no_feasible_option_then_recovery():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30", "max_risk": 0.1})
    for i, tid in enumerate(["OUT-0910", "OUT-1015", "OUT-1040", "OUT-1130", "OUT-1345", "OUT-1720"]):
        engine.process_event(t, {"type": "cancellation", "source": "service", "ts": f"07:0{i}",
                                 "event_id": f"c{i}", "payload": {"train_id": tid}}, at=f"07:0{i}")
    assert t["status"] == "no_option"
    assert "official service information" in t["plan"]["reason"]
    assert t["alerts"][-1]["title"] == "No safe connection found"
    n = len(t["alerts"])
    # another event while still no option must not re-alert
    engine.process_event(t, {"type": "clock", "source": "clock"}, at="07:20")
    assert len(t["alerts"]) == n


def test_preference_change_reranks():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30"})
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:00",
                             "payload": {"train_id": "IN-0545", "delay_min": 30}}, at="07:00")
    # 08:50 ETA, 15 min transfer -> 09:10 is ok-ish; a 30 min transfer makes it unsafe
    engine.process_event(t, {"type": "preference", "source": "passenger", "payload": {"transfer_min": 30}}, at="07:01")
    assert t["plan"]["train_id"] != "OUT-0910"


def test_onward_delay_keeps_connection():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30"})
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:00",
                             "payload": {"train_id": "OUT-0910", "delay_min": 60}}, at="07:00")
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:01",
                             "payload": {"train_id": "IN-0545", "delay_min": 55}}, at="07:01")
    assert t["plan"]["train_id"] == "OUT-0910"


def test_staleness_raises_uncertainty_over_time():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30"})
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:00",
                             "payload": {"train_id": "IN-0545", "delay_min": 25}}, at="07:00")
    p0 = t["risk"]["p_miss"]
    assert t["plan"]["train_id"] == "OUT-0910" and p0 < 0.2
    # No new report for 40 minutes: uncertainty widens and the 09:10 becomes too risky
    engine.process_event(t, {"type": "clock", "source": "clock"}, at="07:40")
    row = next(a for a in t["alternatives"] if a["train_id"] == "OUT-0910")
    assert row["p_miss"] > p0 and row["p_miss"] > 0.2
    assert t["plan"]["train_id"] == "OUT-1015"
    assert t["risk"]["data_age_min"] == 40


def test_invalid_trips_rejected():
    with pytest.raises(engine.TripError):
        engine.create_trip({"onward_train": "OUT-1200"})  # weekend-only service on a Friday
    with pytest.raises(engine.TripError):
        engine.create_trip({"onward_train": "OUT-0740"})  # leaves before inbound arrives
    with pytest.raises(engine.TripError):
        engine.create_trip({"transfer_min": 500})
