"""Escape by road, Telegram alerts with buttons, self-grading and learning."""
import json

import pytest

from fogguard import api, engine, fogmodel, grading, road, store, tg
from fogguard import timeutil as tu


def _call(method, path, body=None, headers=None):
    path, _, qs = path.partition("?")
    r = api.api_handler({"rawPath": path, "rawQueryString": qs, "body": json.dumps(body) if body else None, "headers": headers or {},
                         "requestContext": {"http": {"method": method}}})
    return r["statusCode"], json.loads(r["body"])


def setup_function():
    store._store = store.MemoryStore()
    grading._params_cache.clear()
    tg._cache.clear()


def teardown_function():
    store._store = None


def _fake_fc(vis):
    def f(points, timeout=8):
        for p in points:
            p["vis"] = vis
            p["hourly"] = []
        return points
    return f


# ------------------------------------------------------------------ road

def test_road_option_slows_for_fog_and_compares_with_rail(monkeypatch):
    def fake_calc(a, b, depart):
        return {"km": 250.0, "minutes": 300.0, "line": [[a["lon"], a["lat"]], [b["lon"], b["lat"]]], "source": "Amazon Location Service"}
    monkeypatch.setattr(road, "_calculate", fake_calc)
    monkeypatch.setattr(fogmodel, "forecast_at_points", _fake_fc(5000))
    ready = tu.parse("2026-12-20T22:30+05:30")
    clear = road.plan("NDLS", "CDG", ready, rail_p50="2026-12-21T09:30+05:30")
    assert clear["fog_extra_min"] == 0 and clear["verdict"] == "road"   # 22:50 + 5 h << 09:30 next day
    monkeypatch.setattr(fogmodel, "forecast_at_points", _fake_fc(100))
    foggy = road.plan("NDLS", "CDG", ready, rail_p50="2026-12-21T09:30+05:30")
    assert foggy["fog_extra_min"] > 60 and foggy["dense_km"] > 200
    assert foggy["verdict"] == "road_risky"                               # dense fog on the highway at night
    soon = road.plan("NDLS", "CDG", tu.parse("2026-12-20T09:00+05:30"), rail_p50="2026-12-20T13:00+05:30")
    assert soon["verdict"] == "train"
    assert soon["fare_inr"][0] < soon["fare_inr"][1]


def test_road_falls_back_to_estimate_without_aws(monkeypatch):
    monkeypatch.setattr(road, "_calculate", lambda *a: (_ for _ in ()).throw(RuntimeError("no creds")))
    monkeypatch.setattr(fogmodel, "forecast_at_points", _fake_fc(3000))
    r = road.plan("NDLS", "CDG", tu.parse("2026-12-20T10:00+05:30"))
    assert r["source"].startswith("estimate") and r["km"] > 200 and r["verdict"] in ("road", "road_risky")


def test_trip_road_endpoint(monkeypatch):
    monkeypatch.setattr(road, "_calculate", lambda a, b, d: {"km": 260.0, "minutes": 290.0, "line": [[a["lon"], a["lat"]], [b["lon"], b["lat"]]], "source": "Amazon Location Service"})
    monkeypatch.setattr(fogmodel, "forecast_at_points", _fake_fc(3000))
    _, trip = _call("POST", "/trips", {"scenario": "fog_demo"})
    code, r = _call("GET", f"/trips/{trip['trip_id']}/road")
    assert code == 200 and r["from"] == trip["interchange"] and r["to"] == trip["destination"]
    _, t2 = _call("GET", f"/trips/{trip['trip_id']}")
    assert t2["world"]["road"]["km"] == 260


# ------------------------------------------------------------------ grading

def test_replay_trip_is_graded_but_not_learned_from():
    _, trip = _call("POST", "/trips", {"scenario": "fog_demo"})
    tid = trip["trip_id"]
    for _ in range(12):
        code, res = _call("POST", f"/trips/{tid}/replay/next")
        if res["result"]["outcome"] == "replay_done":
            break
    t = api._load(tid)
    assert t["world"]["inbound_arrived_at"] and t.get("predictions")
    assert t["graded"]["n"] >= 2 and t["graded"]["mae"] is not None
    sb = _call("GET", "/scoreboard")[1]
    assert sb["replay"]["trips"] == 1 and sb["real"]["n"] == 0
    assert sb["params"]["sigma_k"] == 1.0  # replays never tune the model


def test_learning_from_real_outcomes_widens_an_overconfident_band():
    pts = [{"lead": 60 + i, "err": 25.0, "z": 25.0 / 6, "in80": False, "p": 0.1} for i in range(30)]
    res = grading._summarise(pts, {"trip_id": "bt-x", "kind": "backtest", "train": "1", "station": "NDLS",
                                    "actual": "2026-12-20T10:00+05:30", "graded_at": "2026-12-20T10:00+05:30"})
    params = grading.record(res)
    assert params["sigma_k"] > 1.5 and params["real_points"] == 30
    sb = grading.scoreboard()
    assert sb["real"]["cover80"] == 0 and sb["history"][-1]["sigma_k"] == params["sigma_k"]
    # live trips pick the learned value up
    assert grading.params()["sigma_k"] == params["sigma_k"]


def test_fog_learning_uses_live_outcomes_only():
    live_pts = [{"lead": 120, "err": 10, "z": 1, "in80": True, "p": None, "fog_pred": 30.0, "fog_obs": 60.0}] * 5
    res = grading._summarise(live_pts, {"trip_id": "trip-l", "kind": "live", "train": "1", "station": "NDLS",
                                         "actual": "2026-12-20T10:00+05:30", "graded_at": "2026-12-20T10:00+05:30"})
    p = grading.record(res)
    assert p["fog_k"] > 1.2 and p["fog_points"] == 5


def test_backtest_on_a_completed_run(monkeypatch):
    from fogguard import rail
    sd = "2026-12-19"
    route = []
    for i, (code, sched, actual, delay) in enumerate([("JP", "17:45", "17:50", 5), ("BKI", "18:30", "18:50", 20),
                                                     ("AWR", "19:40", "20:10", 30), ("RE", "20:30", "21:00", 30),
                                                     ("GGN", "21:20", "21:55", 35), ("NDLS", "22:05", "22:40", 35)]):
        route.append({"code": code, "name": code, "lat": 27 + i * .3, "lon": 75.8 + i * .3, "status": "departed",
                      "eta": f"{sd}T{actual}+05:30", "sched": f"{sd}T{sched}+05:30", "delay": delay, "km": i * 50})
    monkeypatch.setattr(rail, "live_status", lambda n, d, s: {"state": "arrived", "arrived_at": f"{sd}T22:40+05:30",
                                                              "route": route})
    code, res = _call("GET", f"/grading/backtest?train=12016&date={sd}&station=NDLS")
    assert code == 200, res
    assert res["n"] == 5 and res["kind"] == "backtest"
    assert res["points"][-1]["err"] == 0  # delay known at Gurgaon was exactly the final delay
    assert _call("GET", "/scoreboard")[1]["real"]["trips"] == 1


# ------------------------------------------------------------------ telegram

@pytest.fixture
def bot(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")

    def fake_call(method, data=None, files=None, timeout=15):
        sent.append((method, data, bool(files)))
        if method == "getMe":
            return {"username": "FogGuardTestBot"}
        return {}
    monkeypatch.setattr(tg, "call", fake_call)
    from fogguard import voice
    monkeypatch.setattr(voice, "synth", lambda text, lang="en": b"mp3")
    return sent


def test_telegram_link_alert_buttons_and_approve(bot):
    _, trip = _call("POST", "/trips", {"scenario": "fog_demo"})
    tid = trip["trip_id"]
    code, link = _call("POST", f"/trips/{tid}/telegram")
    assert code == 200 and link["url"].startswith("https://t.me/FogGuardTestBot?start=")
    start = link["url"].split("start=")[1]
    hdr = {"X-Telegram-Bot-Api-Secret-Token": tg.webhook_secret()}
    assert _call("POST", "/telegram/webhook", {"message": {"chat": {"id": 42}, "text": "/start x"}})[0] == 403
    _call("POST", "/telegram/webhook", {"message": {"chat": {"id": 42, "first_name": "Asha"}, "text": f"/start {start}"}}, hdr)
    assert any(m == "sendMessage" and d["chat_id"] == 42 for m, d, _ in bot)
    t = _call("GET", f"/trips/{tid}")[1]
    assert t["telegram"] == {"linked": 1, "watchers": 0}  # chat ids never leave the API

    bot.clear()
    for _ in range(6):  # replay until FogGuard proposes a new train
        _call("POST", f"/trips/{tid}/replay/next")
        if api._load(tid)["plan"]["status"] == "proposed":
            break
    trip = api._load(tid)
    assert trip["plan"]["status"] == "proposed"
    msgs = [d for m, d, _ in bot if m == "sendMessage"]
    assert msgs and msgs[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "ok"
    assert any(m == "sendVoice" and f for m, _, f in bot)  # spoken alert (Polly) attached
    _call("POST", "/telegram/webhook", {"callback_query": {"id": "c1", "data": "ok", "message": {"chat": {"id": 42}}}}, hdr)
    assert api._load(tid)["plan"]["status"] == "approved"
    assert any(e["source"] == "telegram" for e in api._load(tid)["timeline"] if e.get("source"))


def test_telegram_family_watcher_cannot_change_plan(bot):
    _, trip = _call("POST", "/trips", {"scenario": "fog_demo"})
    hdr = {"x-telegram-bot-api-secret-token": tg.webhook_secret()}
    _call("POST", "/telegram/webhook", {"message": {"chat": {"id": 7}, "text": f"/start w{trip['share_token']}"}}, hdr)
    bot.clear()
    _call("POST", "/telegram/webhook", {"message": {"chat": {"id": 7}, "text": "/approve"}}, hdr)
    assert "Only the traveller" in bot[-1][1]["text"]
    assert _call("GET", f"/share/{trip['share_token']}")[1]["telegram_url"].endswith(f"start=w{trip['share_token']}")
