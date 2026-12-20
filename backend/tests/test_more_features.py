"""Fog forecast, family share link, email alerts (local mode: no SNS)."""
import json

from fogguard import api, engine, notifier, store
from fogguard import timeutil as tu


def _call(method, path, body=None):
    r = api.api_handler({"rawPath": path, "body": json.dumps(body) if body else None,
                         "requestContext": {"http": {"method": method}}})
    return r["statusCode"], json.loads(r["body"])


def setup_function():
    store._store = store.MemoryStore()


def teardown_function():
    store._store = None


def _weather(trip, current, forecast_vis, at="07:20"):
    sd = trip["service_date"]
    fc = [[tu.iso(tu.parse(f"{h:02d}:00", sd)), forecast_vis] for h in range(6, 14)]
    return engine.process_event(trip, {"type": "weather", "source": "weather", "ts": at,
                                       "payload": {"station": "NDLS", "visibility_m": current, "forecast": fc,
                                                   "observed_at": tu.iso(tu.parse(at, sd))}}, at=at)


def test_forecast_fog_at_arrival_widens_uncertainty_and_warns_once():
    clear = engine.create_trip({"start_clock": "2026-12-18T06:30+05:30"})
    _weather(clear, 8000, 8000, at="06:40")
    foggy = engine.create_trip({"start_clock": "2026-12-18T06:30+05:30"})
    _weather(foggy, 8000, 120, at="06:40")  # clear now, dense fog forecast for 08:20 arrival
    assert foggy["fog_outlook"]["source"] == "forecast" and foggy["fog_outlook"]["level"] == "dense"
    assert foggy["risk"]["sigma_min"] > clear["risk"]["sigma_min"]
    titles = [a["title"] for a in foggy["alerts"]]
    assert titles.count("Fog expected at arrival") == 1
    engine.process_event(foggy, {"type": "clock", "source": "clock"}, at="06:50")
    assert [a["title"] for a in foggy["alerts"]].count("Fog expected at arrival") == 1  # not repeated


def test_near_arrival_uses_observed_visibility():
    t = engine.create_trip({"start_clock": "2026-12-18T07:50+05:30"})
    _weather(t, 3000, 120, at="07:55")  # ETA 08:20 is < 45 min away: trust the observation
    assert t["fog_outlook"]["source"] == "observed"


def test_share_link_gives_family_view_without_email():
    code, trip = _call("POST", "/trips", {"scenario": "fog_demo", "alert_email": "Asha.Test@Example.com"})
    assert code == 201 and trip["share_token"]
    assert trip["notify"]["email"] == "a***@example.com"  # masked in API output
    assert trip["notify"]["status"] == "local"
    for _ in range(3):
        _call("POST", f"/trips/{trip['trip_id']}/replay/next")
    code, view = _call("GET", f"/share/{trip['share_token']}")
    assert code == 200
    assert view["stations"]["interchange"]["name"] == "New Delhi"
    assert view["connection"]["train_id"] == "OUT-1015" and view["replanned"] is True
    assert "example.com" not in json.dumps(view)
    assert _call("GET", "/share/0123456789abcdef")[0] == 404


def test_notify_endpoint_validates_and_masks():
    _, trip = _call("POST", "/trips", {"scenario": "fog_demo"})
    assert _call("POST", f"/trips/{trip['trip_id']}/notify", {"email": "not-an-email"})[0] == 400
    code, out = _call("POST", f"/trips/{trip['trip_id']}/notify", {"email": "dev@example.org"})
    assert code == 200 and out["notify"]["email"] == "d***@example.org"
    assert store.get_store().get(trip["trip_id"])["notify"]["email"] == "dev@example.org"


def test_email_body_has_journey_and_links(monkeypatch):
    monkeypatch.setenv("APP_URL", "https://example.app")
    trip = engine.create_trip({"scenario": "fog_demo"})
    trip["share_token"] = "abcdef0123456789"
    body = notifier._body(trip, {"message": "Take OUT-1015", "message_hi": "", "plan_version": 2})
    assert "Jaipur" in body and "https://example.app/?share=abcdef0123456789" in body


def test_voice_script_en_and_hi_follow_the_plan():
    from fogguard import voice
    t = engine.create_trip({"scenario": "fog_demo", "passenger_name": "Asha Rao"})
    for _ in range(6):
        engine.replay_next(t)
    en = voice.script(t, "en")
    assert en.startswith("Asha, here is your FogGuard update.")
    assert "Your plan has changed. Take the Corridor Express 1040 at 10:40 AM" in en
    assert "minutes late" in en
    hi = voice.script(t, "hi")
    assert "योजना बदली है" in hi and "सुबह 10 बजकर 40 मिनट" in hi


def test_platform_from_live_route(monkeypatch):
    from fogguard import rail
    monkeypatch.setenv("RAILRADAR_API_KEY", "k")
    live = {"status": "running", "lastUpdatedAt": "2026-12-19T19:07:06+05:30",
            "currentLocation": {"stationCode": "X", "sequence": 1, "delayMinutes": 4},
            "route": [{"sequence": 9, "stationCode": "NDLS", "status": "upcoming", "platform": "2", "delayArrival": 5}]}
    monkeypatch.setattr(rail, "_get", lambda p, params=None, timeout=0: live)
    assert rail.live_status("12016", "2026-12-19", "NDLS")["platform"] == "2"


def test_fog_delay_speed_caps():
    from fogguard import fogmodel
    pts = [{"code": "A", "lat": 28.0, "lon": 77.0, "eta": "2026-12-20T06:00+05:30", "km": 0, "vis": 3000},
           {"code": "B", "lat": 28.5, "lon": 77.0, "eta": "2026-12-20T06:50+05:30", "km": 100, "vis": 150},
           {"code": "C", "lat": 29.0, "lon": 77.0, "eta": "2026-12-20T07:40+05:30", "km": 200, "vis": 3000}]
    m = fogmodel.fog_delay(pts)
    # 100 km at 120 km/h (50 min) becomes 100 km at 60 km/h (100 min) on both foggy segments
    assert m["foggy_km"] == 200 and abs(m["minutes"] - 100) < 1


def test_demo_route_fog_is_display_only():
    t = engine.create_trip({"scenario": "fog_demo"})
    engine.replay_next(t)
    engine.replay_next(t)
    rf = t["world"]["route_fog"]
    assert rf["foggy_km"] > 0 and rf["applied"] is False
    assert {p["code"] for p in rf["points"]} >= {"JP", "NDLS"}


def test_live_route_fog_moves_eta():
    t = engine.create_trip({"scenario": "fog_demo"})
    t["mode"] = "live"
    before = t["risk"]["eta"]
    pts = [{"code": "RE", "lat": 28.19, "lon": 76.62, "eta": "2026-12-18T07:00+05:30", "km": 368, "vis": 120},
           {"code": "NDLS", "lat": 28.64, "lon": 77.22, "eta": "2026-12-18T08:20+05:30", "km": 452, "vis": 120}]
    engine.process_event(t, {"type": "route_fog", "source": "route_fog", "payload": {"points": pts}}, at="06:50")
    assert t["world"]["route_fog"]["applied"] and t["world"]["route_fog"]["fog_ahead_min"] > 0
    assert t["risk"]["eta"] > before


def test_arrival_distribution_falls_back_to_next_train():
    t = engine.create_trip({"scenario": "fog_demo"})
    for _ in range(3):
        engine.replay_next(t)  # +55 min: the 09:10 is very likely missed
    row = next(a for a in t["alternatives"] if a["train_id"] == "OUT-0910")
    d = row["arrival_dist"]
    assert d["p_on_plan"] < 0.2
    assert d["p50"] > row["arr"]  # median arrival comes from a later fallback train
    total = sum(p for _, p, _ in d["outcomes"]) + d["no_connection"]
    assert abs(total - 1) < 1e-3


def test_planner_ranks_combinations(monkeypatch):
    from fogguard import fogmodel, planner, rail
    from datetime import datetime, timedelta
    monkeypatch.setenv("RAILRADAR_API_KEY", "k")
    sd = (datetime.now(tu.IST) + timedelta(days=2)).date().isoformat()  # always in the future

    def fake_between(frm, to, day, by_city=True):
        if to == "NDLS":
            return [{"id": "1", "number": "1", "name": "Early", "from": "JP", "to": "NDLS", "dep": f"{sd}T05:00+05:30",
                     "arr": f"{sd}T09:30+05:30", "days": tu.DAY_NAMES, "start_date": sd},
                    {"id": "2", "number": "2", "name": "Late", "from": "JP", "to": "NDLS", "dep": f"{sd}T07:00+05:30",
                     "arr": f"{sd}T11:00+05:30", "days": tu.DAY_NAMES, "start_date": sd}]
        return [{"id": "9", "number": "9", "name": "Onward", "from": "NDLS", "to": "CDG", "dep": f"{day}T11:40+05:30",
                 "arr": f"{day}T15:00+05:30", "days": tu.DAY_NAMES, "start_date": day}]

    def fake_fc(points, timeout=8):
        for p in points:
            p["hourly"] = [[f"{sd}T{h:02d}:00+05:30", 120.0 if h < 10 else 3000.0] for h in range(24)]
        return points
    monkeypatch.setattr(rail, "trains_between", fake_between)
    monkeypatch.setattr(fogmodel, "forecast_at_points", fake_fc)
    res = planner.plan("JP", "NDLS", "CDG", sd)
    by = {o["inbound"]["id"]: o for o in res["options"]}
    assert by["1"]["fog"]["expected_delay_min"] > 0       # morning fog on the early train's route
    assert by["1"]["best"]["train_id"] == "9"
    assert by["2"]["best"] is None or by["2"]["best"]["p_miss"] >= by["1"]["best"]["p_miss"]
    assert len(res["hub_hourly"]) > 0
