"""Alert delivery: always recorded on the trip; also published to SNS on AWS."""
from __future__ import annotations

import json
import logging
import os

log = logging.getLogger("fogguard")


def publish(trip: dict, alert: dict) -> str:
    topic = os.environ.get("ALERTS_TOPIC_ARN")
    if not topic:
        log.info("ALERT %s: %s", trip["trip_id"], alert["message"])
        return "local"
    import boto3
    body = alert["message"]
    if alert.get("message_hi"):
        hindi_first = trip["passenger"].get("prefs", {}).get("lang") == "hi"
        body = (alert["message_hi"] + "\n\n" + body) if hindi_first else (body + "\n\n" + alert["message_hi"])
    boto3.client("sns").publish(
        TopicArn=topic,
        Subject=f"FogGuard: {alert['title']}"[:100],
        Message=body + "\n\n" + json.dumps({"trip_id": trip["trip_id"], "plan_version": alert["plan_version"]}),
        MessageAttributes={"trip_id": {"DataType": "String", "StringValue": trip["trip_id"]}},
    )
    return "sns"
