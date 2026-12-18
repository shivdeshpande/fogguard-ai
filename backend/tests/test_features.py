import json

from fogguard import api, engine, evaluation


def call(method, path, body=None):
    r = api.api_handler({"rawPath": path, "body": json.dumps(body) if body else None,
                         "requestContext": {"http": {"method": method}}})
    return r["statusCode"], json.loads(r["body"])


def test_recovery_scenario_reverts_without_flip_flop():
    t = engine.create_trip({"scenario": "recovery"})
    while engine.replay_next(t)["outcome"] != "replay_done":
        pass
    assert [a["title"] for a in t["alerts"]] == ["New recommended train", "Original connection is safe again"]
    assert t["plan"]["train_id"] == "OUT-0910" and t["world"]["onboard"] and t["status"] == "ended"


def test_alerts_and_family_message_are_bilingual():
    t = engine.create_trip({"scenario": "fog_demo"})
    for _ in range(3):
        engine.replay_next(t)
    a = t["alerts"][-1]
    assert a["title_hi"] == "नई सुझाई गई ट्रेन" and "91%" in a["message_hi"]
    assert "चंडीगढ़" in t["itinerary"]["family_message_hi"]


def test_family_message_when_still_on_original():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30"})
    assert "Missed" not in t["itinerary"]["family_message"]


def test_scenarios_and_eval_endpoints():
    s, sc = call("GET", "/scenarios")
    assert s == 200 and {x["id"] for x in sc} >= {"fog_demo", "recovery"}
    ev = evaluation.run(n=120, seed=3)
    assert ev["fogguard"]["missed_connection_rate"] < ev["baseline"]["missed_connection_rate"]
    assert ev["fogguard"]["avg_replan_latency_ms"] < 50


def test_live_weather_uses_open_meteo(monkeypatch):
    from fogguard import live
    monkeypatch.setattr(live, "fetch_visibility", lambda st: {
        "type": "weather", "source": "weather", "event_id": "om-x", "ts": "2026-12-17T22:00+05:30",
        "payload": {"station": st, "visibility_m": 180.0, "note": "Open-Meteo: visibility 180 m"}})
    s, trip = call("POST", "/trips", {"scenario": "fog_demo"})
    s, res = call("POST", f"/trips/{trip['trip_id']}/live/weather")
    assert s == 200 and res["trip"]["world"]["visibility_m"] == 180.0 and res["trip"]["world"]["weather_live"]
    assert "live" in res["result"]["summary"].lower()


def test_priority_change_reranks():
    t = engine.create_trip({"start_clock": "2026-12-18T07:00:00+05:30"})
    engine.process_event(t, {"type": "train_status", "source": "train", "ts": "07:00",
                             "payload": {"train_id": "IN-0545", "delay_min": 60}}, at="07:00")
    assert t["plan"]["train_id"] == "OUT-1015"
    engine.process_event(t, {"type": "preference", "source": "passenger", "payload": {"priority": "fastest"}}, at="07:01")
    assert t["plan"]["train_id"] == "OUT-1015"  # still earliest feasible: no needless change
    assert t["alerts"][-1]["plan_version"] == t["plan"]["version"]
