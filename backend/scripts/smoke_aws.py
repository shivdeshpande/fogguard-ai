"""Post-deploy smoke test: API -> DynamoDB, EventBridge -> Lambda -> DynamoDB, replan.

Usage (from the repo root, after `sam deploy`):
    python backend/scripts/smoke_aws.py                 # reads outputs from the 'fogguard' stack
    API_URL=https://... python backend/scripts/smoke_aws.py

Needs boto3 with "botocore[crt]" when the CLI is signed in with `aws login`:
    pip install boto3 "botocore[crt]"

Steps:
 1. GET /api/health
 2. POST /api/trips: a live (non-replay) trip on IN-0545 -> OUT-0910
 3. put_events on the fogguard-feeds bus: inbound train +55 min (source fogguard.feeds)
 4. Poll GET /api/trips/{id} until the feed Lambda has replanned (plan v2, not OUT-0910)
Exits 0 only if every step checks out.
"""
import json
import os
import sys
import time
import urllib.request
import uuid

import boto3

REGION = os.environ.get("AWS_REGION", "us-east-1")
STACK = os.environ.get("STACK_NAME", "fogguard")


def stack_outputs() -> dict:
    cf = boto3.client("cloudformation", region_name=REGION)
    outs = cf.describe_stacks(StackName=STACK)["Stacks"][0].get("Outputs", [])
    return {o["OutputKey"]: o["OutputValue"] for o in outs}


def http_json(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"content-type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def check(ok: bool, msg: str) -> None:
    print(("PASS " if ok else "FAIL ") + msg)
    if not ok:
        sys.exit(1)


def main() -> int:
    outs = {} if os.environ.get("API_URL") and os.environ.get("EVENT_BUS_NAME") else stack_outputs()
    api = (os.environ.get("API_URL") or outs["ApiUrl"]).rstrip("/") + "/api"
    bus = os.environ.get("EVENT_BUS_NAME") or outs.get("FeedBusName", "fogguard-feeds")
    print(f"API {api}\nBus {bus} ({REGION})")

    health = http_json(f"{api}/health")
    check(health.get("ok") is True, f"health ok (llm={health.get('llm')}, model={health.get('model')})")

    trip = http_json(f"{api}/trips", "POST", {"inbound_train": "IN-0545", "onward_train": "OUT-0910"})
    trip_id = trip["trip_id"]
    check(trip["plan"]["train_id"] == "OUT-0910", f"created trip {trip_id} on OUT-0910 (stored in DynamoDB)")

    event_id = f"smoke-{uuid.uuid4().hex[:8]}"
    resp = boto3.client("events", region_name=REGION).put_events(Entries=[{
        "EventBusName": bus,
        "Source": "fogguard.feeds",
        "DetailType": "train_status",
        "Detail": json.dumps({
            "trip_id": trip_id,
            "at": "07:24",
            "event": {"event_id": event_id, "type": "train_status", "source": "train", "ts": "07:20",
                      "payload": {"train_id": "IN-0545", "delay_min": 55}},
        }),
    }])
    check(resp["FailedEntryCount"] == 0, f"EventBridge accepted {event_id} (+55 min delay)")

    plan = {}
    for _ in range(20):
        time.sleep(2)
        state = http_json(f"{api}/trips/{trip_id}")
        plan = state.get("plan", {})
        if event_id in state.get("seen_event_ids", []):
            break
    check(plan.get("version", 1) >= 2 and plan.get("train_id") != "OUT-0910",
          f"feed Lambda replanned: v{plan.get('version')} -> {plan.get('train_id')} "
          f"(backup {plan.get('backup_train_id')})")
    print("Reason:", plan.get("reason"))
    print(f"All checks passed. Trip {trip_id} left in the table for inspection.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
