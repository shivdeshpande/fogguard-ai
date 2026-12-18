"""Time helpers. All times are timezone-aware IST datetimes."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def parse(value: str | datetime, service_date: str | None = None) -> datetime:
    """Parse an ISO datetime, or an 'HH:MM' time on the given service date (IST)."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=IST)
    if len(value) <= 5 and ":" in value:
        if not service_date:
            raise ValueError(f"HH:MM time {value!r} needs a service date")
        h, m = (int(x) for x in value.split(":"))
        d = date.fromisoformat(service_date)
        return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=IST)


def iso(dt: datetime) -> str:
    return dt.astimezone(IST).isoformat(timespec="minutes")


def hhmm(dt: datetime | str) -> str:
    if isinstance(dt, str):
        dt = parse(dt)
    return dt.astimezone(IST).strftime("%H:%M")


def minutes_between(a: datetime, b: datetime) -> float:
    """b - a in minutes."""
    return (b - a).total_seconds() / 60.0


def add_min(dt: datetime, minutes: float) -> datetime:
    return dt + timedelta(minutes=minutes)


def day_name(service_date: str) -> str:
    return DAY_NAMES[date.fromisoformat(service_date).weekday()]


def fmt_duration(minutes: float) -> str:
    minutes = int(round(minutes))
    sign = "-" if minutes < 0 else ""
    minutes = abs(minutes)
    h, m = divmod(minutes, 60)
    return f"{sign}{h}h {m:02d}m" if h else f"{sign}{m} min"
