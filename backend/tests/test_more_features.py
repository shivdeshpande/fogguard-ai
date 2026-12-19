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
