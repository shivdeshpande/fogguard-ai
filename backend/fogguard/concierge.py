"""Delay Concierge tools: turn waiting time at the interchange into a short plan.

Deterministic planner (always available). The Concierge agent may rephrase the
result, but times and the 'be back by' deadline come from here.
"""
from __future__ import annotations

from datetime import datetime

from . import data_access as da
from . import risk as rk
from . import timeutil as tu

DEBOARD_MIN = 5          # time from train arrival to concourse
BASE_RETURN_BUFFER = 20  # be at the platform this many minutes early


def return_buffer(visibility_m: float | None, sigma_min: float) -> int:
    level = rk.fog_level(visibility_m)
    extra = {"dense": 10, "thick": 5}.get(level, 0)
    return BASE_RETURN_BUFFER + extra + (5 if sigma_min >= 20 else 0)


def _diet_ok(place: dict, diet: str) -> bool:
    if diet == "veg":
        return place.get("veg", True)
    return True


def plan_wait(*, station: str, eta: datetime, transfer_min: float, departure: datetime,
              sigma_min: float, visibility_m: float | None, prefs: dict | None = None,
              train_name: str = "", destination_name: str = "", dest_arrival: str | None = None,
              replanned: bool = True) -> dict:
    prefs = prefs or {}
    diet = prefs.get("diet", "any")
    group = prefs.get("group", "solo")          # solo | family | elderly | kids
    luggage = prefs.get("luggage", "light")     # light | heavy
    budget = prefs.get("budget", "any")         # low | any
    guide = da.station_guide(station)

    buffer = return_buffer(visibility_m, sigma_min)
    start = tu.add_min(eta, DEBOARD_MIN)
    return_by = tu.add_min(departure, -(transfer_min + buffer))
    free = tu.minutes_between(start, return_by)
    night = eta.hour >= 22 or eta.hour < 6
    max_walk = 6 if group in ("elderly", "kids") else 30
    can_leave = not night and group not in ("elderly", "kids") and free >= 75

    items: list[dict] = []
    tips: list[str] = []
    cursor = start

    def add(place: dict, stay: float, title: str | None = None):
        nonlocal cursor
        walk = place.get("walk_min", 0)
        back = walk if place.get("_outside") else 0
        s = tu.add_min(cursor, walk)
        stay = min(stay, tu.minutes_between(s, return_by) - back)  # never overrun the return-by deadline
        if stay < 5:
            return
        e = tu.add_min(s, stay)
        items.append({"start": tu.hhmm(s), "end": tu.hhmm(e), "title": title or place["name"],
                      "detail": place.get("notes", ""), "kind": place.get("kind", "")})
        cursor = tu.add_min(e, walk if place.get("_outside") else 0)

    def pick(kind: str, pool: list[dict], remaining: float) -> dict | None:
        for p in pool:
            if p.get("kind") != kind or p.get("walk_min", 0) > max_walk:
                continue
            if night and not p.get("night_ok", True):
                continue
            if not _diet_ok(p, diet):
                continue
            if budget == "low" and p.get("cost") == "paid":
                continue
            need = p.get("min_stay", 10) + p.get("walk_min", 0) * (2 if p.get("_outside") else 1)
            if need <= remaining:
                return p
        return None

    def remaining() -> float:
        return tu.minutes_between(cursor, return_by)

    in_station = guide.get("in_station", [])
    nearby = [{**p, "_outside": True} for p in guide.get("nearby", [])]

    if free < 15:
        tier = "stay_close"
        tips.append("Head straight to the departure platform; there is little spare time.")
    else:
        if luggage == "heavy" and free >= 60:
            cloak = next((p for p in in_station if p["kind"] == "luggage"), None)
            if cloak:
                add(cloak, 5, "Drop heavy bags at the cloak room")
        if free > 150 and pick("sleep", in_station, remaining()):
            tier = "long_wait"
            p = pick("sleep", in_station, remaining())
            add(p, min(remaining() - 40, 180), "Rest at the retiring room (hourly)")
            f = pick("food", in_station, remaining())
            if f:
                add(f, min(30, remaining()), f"Meal at {f['name']}")
        elif can_leave and pick("food", nearby, remaining() - 10):
            tier = "step_out"
            f = pick("food", nearby, remaining() - 10)
            add(f, min(45, remaining() - 2 * f["walk_min"] - 10), f"Eat at {f['name']}")
            r = pick("rest", in_station, remaining())
            if r:
                add(r, max(10, remaining()), f"Wait at the {r['name'].lower()}")
        else:
            tier = "in_station"
            f = pick("food", in_station, remaining())
            if f:
                add(f, min(35, max(f.get("min_stay", 20), remaining() / 2)), f"Eat at {f['name']}")
            r = pick("rest", in_station, remaining())
            if r and remaining() >= r.get("min_stay", 10):
                add(r, remaining(), f"Wait at the {r['name'].lower()}")
        if luggage == "heavy" and free >= 60:
            tips.append("Collect your bags from the cloak room before going to the platform.")

    items.append({"start": tu.hhmm(return_by), "end": tu.hhmm(departure),
                  "title": f"Head to the platform for {train_name or 'your train'}",
                  "detail": f"~{int(transfer_min)} min platform transfer plus a {buffer} min fog/uncertainty buffer; departs {tu.hhmm(departure)}.",
                  "kind": "platform"})

    if rk.fog_level(visibility_m) in ("dense", "thick"):
        tips.append("Visibility is low: keep checking FogGuard; the plan adapts if the train slips further.")
        tips.append("Smog and fog: a mask from the pharmacy kiosk helps on the platform.")
    if night:
        tips.append("It's late: staying inside the station is the safer choice.")
    if group in ("elderly", "kids"):
        tips.append("Plan keeps walks short and seating close for your group.")
    tips.append("Confirm the platform on the station display boards; platforms can change.")

    dest_hi = {"Chandigarh": "चंडीगढ़", "New Delhi": "नई दिल्ली", "Jaipur": "जयपुर"}.get(destination_name, destination_name)
    eta_txt = f", reaching {destination_name} around {tu.hhmm(dest_arrival)}" if dest_arrival else ""
    eta_hi = f", लगभग {tu.hhmm(dest_arrival)} बजे {dest_hi} पहुँचेंगे" if dest_arrival else ""
    foggy = visibility_m is not None and visibility_m < 1000
    if replanned:
        family_message = (f"Running late{' due to fog' if foggy else ''}, so I won't make my planned connection. "
                          f"Now taking {train_name or 'a later train'}{eta_txt}. FogGuard is tracking the journey.")
        family_message_hi = (f"{'कोहरे के कारण ' if foggy else ''}देर हो रही है, इसलिए पहली योजना वाली ट्रेन नहीं मिल पाएगी। "
                             f"अब {train_name or 'बाद की ट्रेन'} से जा रहे हैं{eta_hi}। FogGuard यात्रा पर नज़र रख रहा है।")
    else:
        family_message = (f"On track for my connection {train_name}{eta_txt}."
                          f"{' Some fog delays on the way;' if foggy else ''} FogGuard is tracking the journey.")
        family_message_hi = (f"कनेक्शन {train_name} समय पर पकड़ने की उम्मीद है{eta_hi}।"
                             f"{' रास्ते में कोहरे से थोड़ी देरी है;' if foggy else ''} FogGuard यात्रा पर नज़र रख रहा है।")
    return {
        "station": station,
        "station_name": da.station_name(station),
        "tier": tier,
        "free_min": round(max(free, 0)),
        "return_buffer_min": buffer,
        "return_by": tu.hhmm(return_by),
        "items": items,
        "tips": tips,
        "family_message": family_message,
        "family_message_hi": family_message_hi,
        "disclaimer": "Illustrative station guide; verify facilities and timings on site. FogGuard never books anything for you.",
    }
