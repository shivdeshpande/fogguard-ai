"""Live mode with a fake RailRadar (response shapes from the published docs)."""
import json
from datetime import datetime, timedelta

import pytest

from fogguard import api, data_access as da, engine, live, livetrip, rail, store
from fogguard import timeutil as tu

NOW = datetime.now(tu.IST).replace(second=0, microsecond=0)


def _hm(dt):
    return dt.strftime("%H:%M")


def _between_item(number, name, dep, arr, query_day):
    """One trains-between entry for a train leaving on query_day."""
    return {"train": {"number": number, "name": name},
            "from": {"departure": _hm(dep), "day": 1},
            "to": {"arrival": _hm(arr), "day": 1 + (arr.date() - dep.date()).days},
            "distance": 300, "duration": 180}


class FakeRail:
    def __init__(self):
        self.calls = []
        self.inbound_dep = NOW - timedelta(minutes=90)
        self.inbound_arr = NOW + timedelta(minutes=60)
        self.live = {"status": "running", "lastUpdatedAt": tu.iso(NOW - timedelta(minutes=2)),
                     "currentLocation": {"stationCode": "GGN", "stationName": "Gurgaon", "sequence": 8,
                                         "status": "departed", "delayMinutes": 55},
                     "route": [{"sequence": 10, "stationCode": "NDLS", "status": "upcoming"}]}

    def __call__(self, path, params=None, timeout=12.0):
        self.calls.append(path)
        if path == "/v1/trains/between/JP/NDLS":
            assert params["date"] == self.inbound_dep.date().isoformat()
            return {"trains": [_between_item("12016", "Ajmer Shatabdi", self.inbound_dep, self.inbound_arr, None)],
                    "count": 1}
        if path == "/v1/trains/between/NDLS/CDG":
            base = tu.parse(f"{params['date']}T00:00")
            rows = []
            for num, h in (("12011", 1.0), ("12045", 2.5), ("14217", 4.0)):
                dep = self.inbound_arr + timedelta(hours=h)
                if dep.date() == base.date():
                    rows.append(_between_item(num, f"Train {num}", dep, dep + timedelta(hours=3, minutes=20), None))
            return {"trains": rows}
        if path == "/v1/trains/12016/live":
            return self.live
        raise AssertionError(path)


@pytest.fixture
def fake(monkeypatch):
    store._store = store.MemoryStore()
    monkeypatch.setenv("RAILRADAR_API_KEY", "test-key")
    f = FakeRail()
    monkeypatch.setattr(rail, "_get", f)
    monkeypatch.setattr(live, "fetch_visibility", lambda st: {
        "type": "weather", "source": "weather", "event_id": f"om-{st}-{_hm(NOW)}", "ts": tu.iso(NOW),
        "payload": {"station": st, "visibility_m": 150.0, "note": "Open-Meteo: visibility 150 m"}})
    yield f
    store._store = None


def _call(method, path, body=None, qs=""):
    r = api.api_handler({"rawPath": path, "rawQueryString": qs, "body": json.dumps(body) if body else None,
                         "requestContext": {"http": {"method": method}}})
    return r["statusCode"], json.loads(r["body"])


def _live_body(fake):
    return {"mode": "live", "origin": "JP", "interchange": "NDLS", "destination": "CDG",
            "date": fake.inbound_dep.date().isoformat(), "inbound_train": "12016", "onward_train": "12011",
            "transfer_min": 15}


def test_station_search_finds_real_stations():
    codes = [s["code"] for s in da.search_stations("new delhi")]
    assert "NDLS" in codes
    assert da.search_stations("JP")[0]["code"] == "JP"
    assert da.station("BCT")["name"] == "Mumbai Central"
    assert da.station_guide("BCT")["generic"] is True


def test_trains_between_parses_docs_shape_and_caches(fake):
    day = fake.inbound_dep.date().isoformat()
    rows = rail.trains_between("jp", "ndls", day)
    assert rows[0]["number"] == "12016" and rows[0]["from"] == "JP"
    assert tu.parse(rows[0]["arr"]) == fake.inbound_arr
    rail.trains_between("JP", "NDLS", day)
    assert fake.calls.count("/v1/trains/between/JP/NDLS") == 1  # second call served from cache


def test_overnight_service_rolls_to_next_day(monkeypatch):
    store._store = store.MemoryStore()
    monkeypatch.setenv("RAILRADAR_API_KEY", "k")
    monkeypatch.setattr(rail, "_get", lambda p, params=None, timeout=0: {"trains": [
        {"train": {"number": "12957", "name": "Rajdhani"}, "from": {"departure": "23:50", "day": 1},
         "to": {"arrival": "05:25", "day": 2}}]})
    r = rail.trains_between("ADI", "NDLS", "2026-12-20")[0]
    assert r["dep"].startswith("2026-12-20T23:50") and r["arr"].startswith("2026-12-21T05:25")
    store._store = None


def test_live_trip_end_to_end_replans_on_real_delay(fake):
    code, trip = _call("POST", "/trips", _live_body(fake))
    assert code == 201, trip
    assert trip["mode"] == "live" and trip["catalog"]["source"] == "RailRadar"
    assert abs(tu.minutes_between(NOW, tu.parse(trip["clock"]))) < 3  # real clock, not the demo clock
    # First refresh already fetched weather and the running status (+55 min).
    assert trip["world"]["inbound_delay_min"] == 55
    assert trip["world"]["visibility_m"] == 150
    assert trip["plan"]["train_id"] != "12011" and trip["plan"]["version"] == 2
    assert any("RailRadar" in (e.get("source") or "") or e["type"] == "train_status" for e in trip["timeline"])
    assert trip["live"]["polls"] == 1 and trip["live"]["error"] is None


def test_refresh_respects_poll_interval_and_dedupes(fake):
    _, trip = _call("POST", "/trips", _live_body(fake))
    n = fake.calls.count("/v1/trains/12016/live")
    code, out = _call("POST", f"/trips/{trip['trip_id']}/refresh", {"force": False})
    assert code == 200
    assert fake.calls.count("/v1/trains/12016/live") == n  # not due yet: no API call
    assert "next poll" in out["trip"]["live"]["next_poll_note"]


def test_arrival_detected_from_route(fake):
    _, trip = _call("POST", "/trips", _live_body(fake))
    fake.live = {"status": "running", "lastUpdatedAt": tu.iso(NOW),
                 "currentLocation": {"stationCode": "NDLS", "sequence": 10, "status": "at-station", "delayMinutes": 40},
                 "route": [{"sequence": 10, "stationCode": "NDLS", "status": "arrived",
                            "actualArrival": tu.iso(NOW - timedelta(minutes=1))}]}
    t = store.get_store().get(trip["trip_id"])
    t["live"]["last_poll"] = tu.iso(NOW - timedelta(minutes=30))
    store.get_store().put(t)
    _, out = _call("POST", f"/trips/{trip['trip_id']}/refresh", {"force": True})
    assert out["trip"]["world"]["inbound_arrived_at"] is not None


def test_not_configured_returns_503(monkeypatch):
    store._store = store.MemoryStore()
    monkeypatch.delenv("RAILRADAR_API_KEY", raising=False)
    monkeypatch.delenv("RAILRADAR_KEY_PARAM", raising=False)
    rail._key_cache.clear()
    code, out = _call("GET", "/trains/between", qs="from=JP&to=NDLS&date=2026-12-20")
    assert code == 503 and out["code"] == "NOT_CONFIGURED"
    code, out = _call("GET", "/rail/status")
    assert code == 200 and out["configured"] is False
    store._store = None


def test_budget_blocks_calls(monkeypatch):
    store._store = store.MemoryStore()
    monkeypatch.setenv("RAILRADAR_API_KEY", "k")
    monkeypatch.setenv("RAIL_DAILY_BUDGET", "1")
    rail._record_call("100")
    with pytest.raises(rail.RailError) as e:
        rail._get("/v1/trains/12016/live")
    assert e.value.code == "BUDGET"
    store._store = None


def test_poll_interval_tightens_near_arrival():
    assert livetrip.poll_interval(30) == 10
    assert livetrip.poll_interval(120) == 20
    assert livetrip.poll_interval(400) == 40


def test_demo_trips_unchanged():
    t = engine.create_trip({"scenario": "fog_demo"})
    assert t["mode"] == "demo" and t["catalog"] is None and t["plan"]["train_id"] == "OUT-0910"


# Trimmed from a real RailRadar response (12016 on 2026-12-19, captured while running).
REAL_LIVE = {
    "trainNumber": "12016", "startDate": "2026-12-19", "lastUpdatedAt": "2026-12-19T19:07:06+05:30",
    "status": "running", "isLive": True, "trackingMode": "real-time", "delayMinutes": 4,
    "previousHalt": {"stationCode": "BKI", "stationName": "Bandikui Jn", "sequence": 37},
    "nextHalt": {"stationCode": "AWR", "stationName": "Alwar Jn", "sequence": 45},
    "currentLocation": {"stationCode": "SRRG", "stationName": "Surergoth", "sequence": 40, "status": "at-station",
                        "isHalt": False, "speedKmh": 0, "delayMinutes": 4},
    "route": [
        {"sequence": 24, "stationCode": "JP", "isHalt": True, "status": "departed",
         "scheduledDeparture": "2026-12-19T17:35:00+05:30", "actualDeparture": "2026-12-19T17:39:13+05:30"},
        {"sequence": 77, "stationCode": "NDLS", "isHalt": True, "status": "upcoming",
         "scheduledArrival": "2026-12-19T22:30:00+05:30", "actualArrival": "2026-12-19T22:15:00+05:30",
         "delayArrival": -15, "provenance": "predicted"},
    ],
}


def test_real_response_uses_predicted_arrival_at_interchange(monkeypatch):
    store._store = store.MemoryStore()
    monkeypatch.setenv("RAILRADAR_API_KEY", "k")
    monkeypatch.setattr(rail, "_get", lambda p, params=None, timeout=0: REAL_LIVE)
    st = rail.live_status("12016", "2026-12-19", "NDLS")
    assert st["state"] == "running"
    assert st["delay_min"] == -15  # predicted arrival at NDLS, not the current +4
    assert st["current"]["name"] == "Surergoth"
    assert st["ts"].startswith("2026-12-19T19:07")
    store._store = None


def test_cross_station_transfer_counts_in_risk():
    assert livetrip.cross_station_min("NDLS", "NDLS") == 0
    near = livetrip.cross_station_min("NDLS", "DLI")    # ~2 km apart
    far = livetrip.cross_station_min("NDLS", "NZM")     # ~7 km apart
    assert 25 <= near < far <= 90
    sd = "2026-12-20"
    trains = [
        {"id": "A", "name": "Same station", "from": "NDLS", "to": "CDG", "dep": f"{sd}T10:40", "arr": f"{sd}T14:00",
         "days": tu.DAY_NAMES, "leg": "onward", "extra_transfer_min": 0},
        {"id": "B", "name": "Other station", "from": "NZM", "to": "CDG", "dep": f"{sd}T10:40", "arr": f"{sd}T14:00",
         "days": tu.DAY_NAMES, "leg": "onward", "extra_transfer_min": far},
    ]
    from fogguard import routing
    rows = routing.rank_alternatives(interchange="NDLS", destination="CDG", service_date=sd,
                                     now=tu.parse(f"{sd}T08:00"), eta=tu.parse(f"{sd}T09:50"), sigma_min=15,
                                     transfer_min=15, cancelled=set(), trains=trains)
    by = {r["train_id"]: r for r in rows}
    assert by["B"]["p_miss"] > by["A"]["p_miss"]
    assert rows[0]["train_id"] == "A"
