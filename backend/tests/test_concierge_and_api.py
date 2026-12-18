import json

from fogguard import api, concierge, engine
from fogguard import timeutil as tu

SD = "2026-12-18"


def test_concierge_respects_return_by_and_diet():
    it = concierge.plan_wait(station="NDLS", eta=tu.parse("09:15", SD), transfer_min=15,
                             departure=tu.parse("11:30", SD), sigma_min=15, visibility_m=140,
                             prefs={"diet": "veg"}, train_name="Corridor Express 1130")
    assert it["return_buffer_min"] == 30  # 20 base + 10 dense fog
    assert it["return_by"] == "10:45"
    last_activity = it["items"][-2]
    assert last_activity["end"] <= it["return_by"]
    assert it["items"][-1]["kind"] == "platform"


def test_concierge_tight_connection_stays_close():
    it = concierge.plan_wait(station="NDLS", eta=tu.parse("09:50", SD), transfer_min=15,
                             departure=tu.parse("10:40", SD), sigma_min=8, visibility_m=None)
    assert it["tier"] == "stay_close"


def test_concierge_elderly_stays_in_station_and_night_tip():
    it = concierge.plan_wait(station="NDLS", eta=tu.parse("23:00", SD), transfer_min=15,
                             departure=tu.add_min(tu.parse("23:00", SD), 150), sigma_min=8,
                             visibility_m=None, prefs={"group": "elderly"})
    assert it["tier"] in ("in_station", "long_wait")
    assert any("late" in t for t in it["tips"])


def call(method, path, body=None):
    r = api.api_handler({"rawPath": path, "body": json.dumps(body) if body else None,
                         "requestContext": {"http": {"method": method}}})
    return r["statusCode"], json.loads(r["body"])


def test_api_end_to_end():
    s, h = call("GET", "/health")
    assert s == 200 and h["ok"]
    s, trip = call("POST", "/trips", {"scenario": "fog_demo"})
    assert s == 201
    tid = trip["trip_id"]
    for _ in range(3):
        s, res = call("POST", f"/trips/{tid}/replay/next")
        assert s == 200
    assert res["trip"]["plan"]["train_id"] == "OUT-1015"
    assert res["result"]["latency_ms"] < 500
    s, res = call("POST", f"/trips/{tid}/events", {"type": "cancellation", "source": "service",
                                                   "payload": {"train_id": "OUT-1015"}})
    assert res["trip"]["plan"]["train_id"] == "OUT-1040"
    s, ans = call("POST", f"/trips/{tid}/ask", {"question": "Where can I eat veg food?"})
    assert s == 200 and ans["answer"]
    s, got = call("GET", f"/trips/{tid}")
    assert got["rev"] == res["trip"]["rev"]


def test_api_errors():
    assert call("GET", "/trips/nope")[0] == 404
    assert call("POST", "/trips", {"onward_train": "XYZ"})[0] == 400
    assert call("GET", "/nothing")[0] == 404
    s, trip = call("POST", "/trips", {})
    assert call("POST", f"/trips/{trip['trip_id']}/events", {"type": "bogus"})[0] == 400


def test_scheduler_ticks_live_trips_only():
    s, live = call("POST", "/trips", {"start_clock": "2026-12-18T07:00:00+05:30"})
    out = api.scheduler_handler({})
    ids = [r["trip_id"] for r in out["results"]]
    assert live["trip_id"] in ids
    assert all(not tid.startswith("demo") for tid in ids)
