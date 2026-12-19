"""Alert delivery: always recorded on the trip; on AWS also published to SNS.

Email alerts: each passenger's address is subscribed to the alerts topic with a filter
policy {"recipient": [email]}, and every alert is published with a `recipient` message
attribute, so people only get their own trip's alerts. AWS sends a one-time
confirmation email before anything is delivered.
"""
from __future__ import annotations

import json
import logging
import os
import re

log = logging.getLogger("fogguard")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[a-zA-Z]{2,24}$")


def valid_email(email: str) -> bool:
    return bool(email) and len(email) <= 254 and bool(EMAIL_RE.match(email))


def mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return email
    user, domain = email.split("@", 1)
    return f"{user[0]}***@{domain}"


def _topic() -> str | None:
    return os.environ.get("ALERTS_TOPIC_ARN")


def _find_subscription(sns, topic: str, email: str) -> dict | None:
    token = None
    while True:
        kw = {"TopicArn": topic, **({"NextToken": token} if token else {})}
        resp = sns.list_subscriptions_by_topic(**kw)
        for s in resp.get("Subscriptions", []):
            if s.get("Protocol") == "email" and s.get("Endpoint", "").lower() == email:
                return s
        token = resp.get("NextToken")
        if not token:
            return None


def subscribe(email: str) -> str:
    """Make sure `email` receives its own alerts. Returns pending_confirmation | confirmed | local."""
    email = email.strip().lower()
    topic = _topic()
    if not topic:
        return "local"
    import boto3
    sns = boto3.client("sns")
    sub = _find_subscription(sns, topic, email)
    if sub:
        return "pending_confirmation" if sub["SubscriptionArn"] == "PendingConfirmation" else "confirmed"
    sns.subscribe(TopicArn=topic, Protocol="email", Endpoint=email, ReturnSubscriptionArn=True,
                  Attributes={"FilterPolicy": json.dumps({"recipient": [email]})})
    return "pending_confirmation"


def subscription_status(email: str) -> str:
    topic = _topic()
    if not topic:
        return "local"
    import boto3
    sub = _find_subscription(boto3.client("sns"), topic, email.strip().lower())
    if not sub:
        return "not_subscribed"
    return "pending_confirmation" if sub["SubscriptionArn"] == "PendingConfirmation" else "confirmed"


def _body(trip: dict, alert: dict) -> str:
    body = alert["message"]
    if alert.get("message_hi"):
        hindi_first = trip["passenger"].get("prefs", {}).get("lang") == "hi"
        body = (alert["message_hi"] + "\n\n" + body) if hindi_first else (body + "\n\n" + alert["message_hi"])
    names = trip.get("names") or {}
    leg = trip["legs"]["inbound"]
    lines = [body, "",
             f"Journey: {names.get(trip['origin'], trip['origin'])} → {names.get(trip['interchange'], trip['interchange'])}"
             f" → {names.get(trip['destination'], trip['destination'])} ({leg['train_id']} {leg['name']})"]
    app = os.environ.get("APP_URL", "").rstrip("/")
    if app:
        lines.append(f"Open FogGuard: {app}/")
        if trip.get("share_token"):
            lines.append(f"Family tracking link: {app}/?share={trip['share_token']}")
    lines += ["", "FogGuard never books or cancels tickets. Verify on NTES or at the station enquiry.",
              f"trip {trip['trip_id']} · plan v{alert['plan_version']}"]
    return "\n".join(lines)


def publish(trip: dict, alert: dict) -> str:
    topic = _topic()
    if not topic:
        log.info("ALERT %s: %s", trip["trip_id"], alert["message"])
        return "local"
    import boto3
    email = ((trip.get("notify") or {}).get("email") or "").lower()
    boto3.client("sns").publish(
        TopicArn=topic,
        Subject=f"FogGuard: {alert['title']}"[:100],
        Message=_body(trip, alert),
        MessageAttributes={"trip_id": {"DataType": "String", "StringValue": trip["trip_id"]},
                           "recipient": {"DataType": "String", "StringValue": email or "none"}},
    )
    return "email" if email else "sns"
