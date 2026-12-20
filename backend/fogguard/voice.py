"""Spoken trip briefing with Amazon Polly (neural voice "Kajal", Indian English or Hindi).

The script is built from the same deterministic state the dashboard shows; nothing new is
decided here. Useful for elderly travellers or anyone with their hands full on a platform.
"""
from __future__ import annotations

import base64
import os

from . import timeutil as tu

VOICE = os.environ.get("POLLY_VOICE", "Kajal")


def _clock_en(iso: str | None) -> str:
    if not iso:
        return "an unknown time"
    dt = tu.parse(iso)
    h = dt.hour % 12 or 12
    return f"{h}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}" if dt.minute else f"{h} {'AM' if dt.hour < 12 else 'PM'}"


def _clock_hi(iso: str | None) -> str:
    if not iso:
        return "अज्ञात समय"
    dt = tu.parse(iso)
    part = "सुबह" if 4 <= dt.hour < 12 else "दोपहर" if dt.hour < 16 else "शाम" if dt.hour < 20 else "रात"
    h = dt.hour % 12 or 12
    return f"{part} {h} बजकर {dt.minute} मिनट" if dt.minute else f"{part} {h} बजे"


def script(trip: dict, lang: str = "en") -> str:
    names = trip.get("names") or {}
    inter = names.get(trip["interchange"], trip["interchange"])
    dest = names.get(trip["destination"], trip["destination"])
    who = (trip["passenger"].get("name") or "").split()[0] if trip["passenger"].get("name") not in (None, "Passenger") else ""
    w, r, plan = trip["world"], trip.get("risk") or {}, trip["plan"]
    row = next((a for a in trip.get("alternatives", []) if a["train_id"] == plan["train_id"]), None)
    it = trip.get("itinerary") or {}
    platform = ((trip.get("live") or {}).get("last") or {}).get("platform")
    other_stn = row and row.get("from") and row["from"] != trip["interchange"]

    if lang == "hi":
        out = [f"{who + ' जी, ' if who else ''}FogGuard की जानकारी।"]
        if trip["status"] == "ended":
            return " ".join(out + [f"आप {dest} पहुँच गए हैं। सुरक्षित यात्रा के लिए धन्यवाद।"])
        if w.get("onboard"):
            out.append(f"आप {row['name'] if row else 'अगली ट्रेन'} में हैं, {dest} लगभग {_clock_hi(row and row['arr'])} पहुँचेंगे।")
            return " ".join(out)
        if not w.get("inbound_arrived_at"):
            out.append(f"आपकी ट्रेन {inter} लगभग {_clock_hi(r.get('eta'))} पहुँचेगी"
                       + (f", प्लेटफ़ॉर्म {platform} पर" if platform else "") + "।")
        if row:
            changed = plan["train_id"] != trip["legs"]["onward"]["train_id"]
            out.append(("योजना बदली है। " if changed else "") + f"{row['name']} लें, जो {_clock_hi(row['dep'])} चलेगी"
                       + (f" {names.get(row['from'], row['from'])} स्टेशन से" if other_stn else "") + "।")
        if it.get("items"):
            out.append(f"आपके पास लगभग {it['free_min']} मिनट हैं। {_clock_hi(tu.iso(tu.parse(it['return_by'], trip['service_date'])))} तक प्लेटफ़ॉर्म पर लौट आइए।")
        out.append("टिकट और प्लेटफ़ॉर्म स्टेशन पर ज़रूर जाँच लें।")
        return " ".join(out)

    out = [f"{who + ', ' if who else ''}here is your FogGuard update."]
    if trip["status"] == "ended":
        return " ".join(out + [f"You have reached {dest}. Safe travels."])
    if w.get("onboard"):
        out.append(f"You are on board {row['name'] if row else 'your connection'}, due in {dest} at about {_clock_en(row and row['arr'])}.")
        return " ".join(out)
    if not w.get("inbound_arrived_at"):
        late = w.get("inbound_delay_min") or 0
        out.append(f"Your train is expected at {inter} around {_clock_en(r.get('eta'))}"
                   + (f", about {round(late)} minutes late" if late >= 5 else "")
                   + (f", on platform {platform}" if platform else "") + ".")
    fo = trip.get("fog_outlook")
    if fo and fo.get("level") in ("dense", "thick"):
        out.append(f"{fo['level'].capitalize()} fog is {'forecast' if fo['source'] == 'forecast' else 'reported'} there.")
    if row:
        changed = plan["train_id"] != trip["legs"]["onward"]["train_id"]
        out.append(("Your plan has changed. " if changed else "") + f"Take the {row['name']} at {_clock_en(row['dep'])}"
                   + (f" from {names.get(row['from'], row['from'])}" if other_stn else "") + ".")
    if it.get("items"):
        first = it["items"][0]["title"]
        out.append(f"You have about {it['free_min']} minutes. Suggestion: {first}. "
                   f"Be back on the platform by {_clock_en(tu.iso(tu.parse(it['return_by'], trip['service_date'])))}.")
    out.append("Please confirm your ticket and platform at the station.")
    return " ".join(out)


def synth(text: str, lang: str = "en") -> bytes:
    """MP3 bytes for any text (Amazon Polly neural, Indian English or Hindi)."""
    import boto3
    resp = boto3.client("polly").synthesize_speech(
        Text=text[:2900], OutputFormat="mp3", Engine="neural", VoiceId=VOICE,
        LanguageCode="hi-IN" if lang == "hi" else "en-IN")
    return resp["AudioStream"].read()


def speak(trip: dict, lang: str = "en") -> dict:
    text = script(trip, lang)
    audio = synth(text, lang)
    return {"text": text, "lang": lang, "voice": VOICE, "audio_b64": base64.b64encode(audio).decode()}
