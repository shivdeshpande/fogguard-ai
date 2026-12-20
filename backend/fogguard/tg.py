"""FogGuard on Telegram: alerts you can answer.

The traveller taps "Alerts on Telegram" on a trip; the deep link t.me/<bot>?start=<code> ties
their chat to that trip. From then on every FogGuard alert arrives as a message with buttons
(take the new train, take the backup, road option, family link) plus a spoken voice note
(Amazon Polly) in English or Hindi. Family members open t.me/<bot>?start=w<share token> and
get the same updates without the buttons.

Button presses come back to POST /telegram/webhook (verified with Telegram's secret-token
header) and are applied to the trip as ordinary engine events, so the decision loop, the
optimistic lock and the audit timeline are exactly the same as on the website.

The bot token lives in SSM (SecureString, /fogguard/telegram-bot-token by default) and never
leaves the Lambda; the webhook secret is derived from it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.request
import uuid

from . import timeutil as tu

log = logging.getLogger("fogguard.tg")
_cache: dict = {}


# ------------------------------------------------------------------ token, low-level API

def token() -> str | None:
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        return os.environ["TELEGRAM_BOT_TOKEN"]
    param = os.environ.get("TELEGRAM_TOKEN_PARAM")
    if not param:
        return None
    if not _cache.get("token") and time.time() - _cache.get("token_t", 0) > 60:
        try:
            import boto3
            _cache["token"] = boto3.client("ssm").get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"].strip()
        except Exception as e:
            log.warning("Telegram token not available from SSM %s: %s", param, type(e).__name__)
            _cache["token"] = None
        _cache["token_t"] = time.time()
    return _cache.get("token")


def configured() -> bool:
    return bool(token())


def webhook_secret() -> str:
    return hashlib.sha256(("fogguard-webhook:" + (token() or "")).encode()).hexdigest()[:48]


def call(method: str, data: dict | None = None, files: dict | None = None, timeout: float = 15.0) -> dict:
    tok = token()
    if not tok:
        raise RuntimeError("Telegram bot is not configured")
    url = f"https://api.telegram.org/bot{tok}/{method}"
    if files:
        boundary = "fg" + uuid.uuid4().hex
        parts = []
        for k, v in (data or {}).items():
            v = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (fname, blob, ctype) in files.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                         f"Content-Type: {ctype}\r\n\r\n".encode() + blob + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        req = urllib.request.Request(url, data=json.dumps(data or {}).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as e:
        out = json.loads(e.read() or b"{}")
    if not out.get("ok"):
        raise RuntimeError(f"Telegram {method}: {out.get('description', 'error')}")
    return out.get("result")


def bot_username() -> str | None:
    if not _cache.get("username"):
        try:
            _cache["username"] = call("getMe")["username"]
        except Exception as e:
            log.warning("getMe failed: %s", e)
            return None
    return _cache["username"]


def setup(api_url: str) -> dict:
    """Point the bot at this API and register its commands. Idempotent."""
    hook = api_url.rstrip("/") + "/telegram/webhook"
    call("setWebhook", {"url": hook, "secret_token": webhook_secret(),
                        "allowed_updates": ["message", "callback_query"], "drop_pending_updates": True})
    call("setMyCommands", {"commands": [
        {"command": "status", "description": "Where is my train, is my connection safe?"},
        {"command": "road", "description": "Is a taxi faster than the train plan?"},
        {"command": "voice", "description": "Spoken update (English)"},
        {"command": "hindi", "description": "हिंदी में बोलकर बताएं"},
        {"command": "score", "description": "How accurate has FogGuard been?"},
        {"command": "stop", "description": "Stop alerts for this trip"},
    ]})
    return {"webhook": hook, "bot": bot_username()}


# ------------------------------------------------------------------ linking chats to trips

def _store():
    from .store import get_store
    return get_store()


def link_for(trip: dict) -> dict:
    """Deep links for the traveller (with controls) and for family (watch only)."""
    user = bot_username()
    tg = trip.setdefault("telegram", {"chats": []})
    if not tg.get("code"):
        tg["code"] = uuid.uuid4().hex[:20]
        _store().put({"trip_id": f"tg:code:{tg['code']}", "status": "meta", "rev": 0, "target": trip["trip_id"]})
    out = {"bot": user, "linked": len([c for c in tg["chats"] if c.get("role") == "owner"]),
           "watchers": len([c for c in tg["chats"] if c.get("role") == "family"])}
    if user:
        out["url"] = f"https://t.me/{user}?start={tg['code']}"
        if trip.get("share_token"):
            out["family_url"] = f"https://t.me/{user}?start=w{trip['share_token']}"
    return out


def _attach(trip: dict, chat: dict, role: str) -> None:
    tg = trip.setdefault("telegram", {"chats": []})
    tg["chats"] = [c for c in tg["chats"] if c["id"] != chat["id"]]
    tg["chats"].append({"id": chat["id"], "role": role, "lang": "en", "name": (chat.get("first_name") or "")[:30]})
    tg["chats"] = tg["chats"][-10:]


# ------------------------------------------------------------------ rendering

def _names(trip: dict) -> dict:
    return trip.get("names") or {}


def _plan_row(trip: dict) -> dict | None:
    return next((a for a in trip.get("alternatives", []) if a["train_id"] == trip["plan"]["train_id"]), None)


def status_text(trip: dict, lang: str = "en") -> str:
    n = _names(trip)
    w, r, plan = trip["world"], trip.get("risk") or {}, trip["plan"]
    row = _plan_row(trip)
    inter, dest = n.get(trip["interchange"], trip["interchange"]), n.get(trip["destination"], trip["destination"])
    lines = [f"<b>FogGuard</b> · {trip['legs']['inbound']['train_id']} {trip['legs']['inbound']['name']}"]
    if trip["status"] == "ended":
        return lines[0] + f"\nJourney complete: you reached {dest}."
    if w.get("onboard"):
        lines.append(f"On board {row['name'] if row else 'your connection'}, due in {dest} at {tu.hhmm(row['arr']) if row else '?'}.")
        return "\n".join(lines)
    if w.get("inbound_arrived_at"):
        lines.append(f"Arrived at {inter} at {tu.hhmm(w['inbound_arrived_at'])}.")
    else:
        late = w.get("inbound_delay_min") or 0
        near = (((trip.get("live") or {}).get("last") or {}).get("current") or {}).get("name")
        lines.append(f"Expected at {inter} around <b>{tu.hhmm(r['eta']) if r.get('eta') else '?'}</b>"
                     + (f" ({round(late):+d} min)" if abs(late) >= 5 else "") + (f", now near {near}" if near else "") + ".")
    rf = w.get("route_fog") or {}
    if rf.get("foggy_km"):
        lines.append(f"Fog ahead: {rf['foggy_km']} km of foggy track, about +{round(rf['fog_ahead_min'])} min.")
    fo = trip.get("fog_outlook")
    if fo and fo.get("level") in ("dense", "thick"):
        lines.append(f"{fo['level'].capitalize()} fog ({fo['visibility_m']} m) {fo['source']} at {inter}.")
    if trip["status"] == "no_option":
        lines.append("<b>No safe train connection found.</b> Try /road for the taxi option.")
    elif row:
        changed = plan["train_id"] != trip["legs"]["onward"]["train_id"]
        lines.append(("New plan: " if changed else "Connection: ") + f"<b>{row['name']}</b> at {tu.hhmm(row['dep'])}"
                     + (f" from {n.get(row['from'], row['from'])}" if row.get("from") and row["from"] != trip["interchange"] else "")
                     + f", miss risk <b>{round(row['p_miss'] * 100)}%</b>.")
        ad = row.get("arrival_dist") or {}
        if ad.get("p50"):
            lines.append(f"You'd reach {dest} around {tu.hhmm(ad['p50'])} (90%: by {tu.hhmm(ad['p90']) if ad.get('p90') else 'later'}).")
    if plan["status"] == "proposed":
        lines.append("Waiting for your OK on the new plan.")
    lines.append("<i>FogGuard never books tickets. Check availability on IRCTC / at the station.</i>")
    return "\n".join(lines)


def keyboard(trip: dict, role: str = "owner") -> dict | None:
    if role != "owner" or trip["status"] == "ended":
        return None
    plan = trip["plan"]
    rows = []
    by_id = {a["train_id"]: a for a in trip.get("alternatives", [])}
    if plan["status"] == "proposed" and plan["train_id"] in by_id:
        rows.append([{"text": f"Take {by_id[plan['train_id']]['name'][:28]} {tu.hhmm(by_id[plan['train_id']]['dep'])}",
                      "callback_data": "ok"}])
    bk = plan.get("backup_train_id")
    if bk and bk in by_id:
        rows.append([{"text": f"Backup: {by_id[bk]['name'][:28]} {tu.hhmm(by_id[bk]['dep'])}", "callback_data": "bk"}])
    rows.append([{"text": "Road option", "callback_data": "road"}, {"text": "Family link", "callback_data": "fam"}])
    rows.append([{"text": "Voice", "callback_data": "v:en"}, {"text": "हिंदी", "callback_data": "v:hi"},
                 {"text": "Refresh", "callback_data": "st"}])
    return {"inline_keyboard": rows}


def send(chat_id, text: str, markup: dict | None = None) -> None:
    data = {"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True}
    if markup:
        data["reply_markup"] = markup
    call("sendMessage", data)


def send_voice(chat_id, text: str, lang: str = "en", caption: str = "") -> None:
    from . import voice
    audio = voice.synth(text, lang)
    call("sendVoice", {"chat_id": chat_id, **({"caption": caption[:1000]} if caption else {})},
         files={"voice": ("fogguard.mp3", audio, "audio/mpeg")}, timeout=25)


# ------------------------------------------------------------------ pushing alerts

def push(trip: dict, alert: dict) -> int:
    """Send an alert to every chat linked to the trip. Returns how many chats got it."""
    chats = (trip.get("telegram") or {}).get("chats") or []
    if not chats or not configured():
        return 0
    sent = 0
    for c in chats:
        hi = c.get("lang") == "hi"
        title = alert.get("title_hi") if hi and alert.get("title_hi") else alert["title"]
        msg = alert.get("message_hi") if hi and alert.get("message_hi") else alert["message"]
        try:
            send(c["id"], f"<b>{_esc(title)}</b>\n{_esc(msg)}\n\n{status_text(trip)}", keyboard(trip, c.get("role")))
            try:
                send_voice(c["id"], f"{title}. {msg}", "hi" if hi else "en")
            except Exception as e:
                log.warning("voice note failed: %s", e)
            sent += 1
        except Exception as e:
            log.warning("telegram push to a chat failed: %s", e)
    return sent


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------ webhook

HELP = ("<b>FogGuard</b> watches your train through fog and tells you, before you reach the station, "
        "whether you'll make your connection, and what to do if not.\n\n"
        "Open your trip on the FogGuard website and tap <b>Alerts on Telegram</b> to link it here.\n"
        "Commands: /status /road /voice /hindi /score /stop")


def handle_update(update: dict, mutate, load) -> None:
    """Process one Telegram update. `mutate(trip_id, fn)` and `load(trip_id)` come from the API layer."""
    from . import engine, road
    if "callback_query" in update:
        cq = update["callback_query"]
        chat = cq["message"]["chat"]
        data = cq.get("data", "")
        try:
            call("answerCallbackQuery", {"callback_query_id": cq["id"]})
        except Exception:
            pass
        cmd = {"ok": "/approve", "bk": "/backup", "road": "/road", "fam": "/family", "v:en": "/voice",
               "v:hi": "/hindi", "st": "/status"}.get(data)
        if cmd:
            _command(chat, cmd, mutate, load, engine, road)
        return
    msg = update.get("message") or {}
    chat = msg.get("chat")
    text = (msg.get("text") or "").strip()
    if not chat or not text:
        return
    _command(chat, text, mutate, load, engine, road)


def _trip_for_chat(chat_id) -> str | None:
    ref = _store().get(f"tg:chat:{chat_id}")
    return ref and ref.get("target")


def _role(trip: dict, chat_id) -> str | None:
    return next((c.get("role") for c in (trip.get("telegram") or {}).get("chats", []) if c["id"] == chat_id), None)


def _command(chat: dict, text: str, mutate, load, engine, road) -> None:
    cid = chat["id"]
    word, _, arg = text.partition(" ")
    word = word.split("@")[0].lower()

    if word == "/start" and arg:
        arg = arg.strip()
        if arg.startswith("w"):
            ref = _store().get(f"share:{arg[1:]}")
            role = "family"
        else:
            ref = _store().get(f"tg:code:{arg}")
            role = "owner"
        if not ref:
            send(cid, "That link has expired. Open the trip on FogGuard and tap Alerts on Telegram again.")
            return
        trip_id = ref["target"]
        trip, _ = mutate(trip_id, lambda t: (_attach(t, chat, role), {"outcome": "applied", "actions": [
            f"Telegram {'family watcher' if role == 'family' else 'alerts'} linked"]})[1])
        _store().put({"trip_id": f"tg:chat:{cid}", "status": "meta", "rev": 0, "target": trip_id})
        hello = ("You'll get FogGuard updates for this journey here." if role == "family" else
                 "Linked. FogGuard will message you here the moment your connection is at risk, with buttons to act.")
        send(cid, f"{hello}\n\n{status_text(trip)}", keyboard(trip, role))
        return

    if word in ("/start", "/help"):
        send(cid, HELP)
        return
    if word == "/score":
        from . import grading
        send(cid, grading.summary_text())
        return

    trip_id = _trip_for_chat(cid)
    if not trip_id:
        send(cid, HELP)
        return
    try:
        trip = load(trip_id)
    except LookupError:
        send(cid, "That trip no longer exists. " + HELP)
        return
    role = _role(trip, cid) or "family"

    if word == "/status":
        send(cid, status_text(trip), keyboard(trip, role))
    elif word in ("/voice", "/hindi"):
        from . import voice
        lang = "hi" if word == "/hindi" else "en"
        mutate(trip_id, lambda t: (_set_lang(t, cid, lang), {"outcome": "applied"})[1])
        try:
            send_voice(cid, voice.script(trip, lang), lang)
        except Exception as e:
            log.warning("voice failed: %s", e)
            send(cid, voice.script(trip, lang))
    elif word == "/road":
        try:
            r = road.for_trip(trip)
        except Exception as e:
            send(cid, f"Road option unavailable right now ({type(e).__name__}).")
            return
        mutate(trip_id, lambda t: (t["world"].update(road=_slim(r)), {"outcome": "applied"})[1])
        head = {"road": "Take the road", "road_risky": "Road is faster, but risky", "train": "Stay with the train"}[r["verdict"]]
        send(cid, f"<b>{head}</b>\n{_esc(road.summary_line(r))}\n"
                  f"Route: {r['from_name']} → {r['to_name']} ({r['source']}).\n<i>{_esc(r['assumptions'])}</i>")
    elif word == "/family":
        it = trip.get("itinerary") or {}
        app = os.environ.get("APP_URL", "").rstrip("/")
        link = f"{app}/?share={trip['share_token']}" if app and trip.get("share_token") else None
        tg = link_for(trip)
        parts = ["Forward this to your family:"]
        if it.get("family_message"):
            parts.append(it["family_message"])
        if link:
            parts.append(f"Track my journey live: {link}")
        if tg.get("family_url"):
            parts.append(f"Or get updates on Telegram: {tg['family_url']}")
        send(cid, "\n\n".join(parts))
    elif word in ("/approve", "/backup"):
        if role != "owner":
            send(cid, "Only the traveller can change the plan.")
            return
        plan = trip["plan"]
        want = plan["train_id"] if word == "/approve" else plan.get("backup_train_id")
        if not want:
            send(cid, "There is no backup option right now.")
            return
        ev = {"type": "approve", "source": "telegram", "event_id": f"tg-{cid}-{uuid.uuid4().hex[:6]}",
              "payload": {"train_id": want, "note": "Approved on Telegram"}}
        trip, _ = mutate(trip_id, lambda t: engine.process_event(t, ev))
        row = _plan_row(trip)
        send(cid, f"Done. Your plan is now <b>{row['name'] if row else want}</b>"
                  + (f" at {tu.hhmm(row['dep'])}" if row else "") + ". Book or change the ticket yourself; FogGuard never books.",
             keyboard(trip, role))
    elif word == "/stop":
        mutate(trip_id, lambda t: (_detach(t, cid), {"outcome": "applied", "actions": ["Telegram alerts stopped"]})[1])
        send(cid, "Stopped. You won't get more alerts for this trip.")
    else:
        send(cid, status_text(trip), keyboard(trip, role))


def _set_lang(trip: dict, cid, lang: str) -> None:
    for c in (trip.get("telegram") or {}).get("chats", []):
        if c["id"] == cid:
            c["lang"] = lang


def _detach(trip: dict, cid) -> None:
    tg = trip.get("telegram") or {}
    tg["chats"] = [c for c in tg.get("chats", []) if c["id"] != cid]


def _slim(r: dict) -> dict:
    return {k: v for k, v in r.items()}
