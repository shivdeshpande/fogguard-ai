"""Trip state persistence: in-memory (local/tests) or DynamoDB (AWS)."""
from __future__ import annotations

import json
import os
import threading


class ConflictError(Exception):
    pass


class MemoryStore:
    def __init__(self):
        self._items: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, trip_id: str) -> dict | None:
        raw = self._items.get(trip_id)
        return json.loads(raw) if raw else None

    def put(self, trip: dict, expected_rev: int | None = None) -> None:
        with self._lock:
            cur = self.get(trip["trip_id"])
            if expected_rev is not None and cur and cur["rev"] != expected_rev:
                raise ConflictError(trip["trip_id"])
            self._items[trip["trip_id"]] = json.dumps(trip)

    def active_trip_ids(self) -> list[str]:
        return [k for k, v in self._items.items() if json.loads(v)["status"] in ("monitoring", "no_option")]


class DynamoStore:
    """One item per trip: pk=trip_id, status, rev (optimistic lock), doc (JSON)."""

    def __init__(self, table_name: str):
        import boto3
        self.table = boto3.resource("dynamodb").Table(table_name)

    def get(self, trip_id: str) -> dict | None:
        item = self.table.get_item(Key={"trip_id": trip_id}).get("Item")
        return json.loads(item["doc"]) if item else None

    def put(self, trip: dict, expected_rev: int | None = None) -> None:
        from botocore.exceptions import ClientError
        kwargs = {}
        if expected_rev is not None:
            kwargs = {"ConditionExpression": "attribute_not_exists(trip_id) OR rev = :r",
                      "ExpressionAttributeValues": {":r": expected_rev}}
        try:
            self.table.put_item(Item={"trip_id": trip["trip_id"], "status": trip["status"],
                                      "rev": trip["rev"], "doc": json.dumps(trip)}, **kwargs)
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConflictError(trip["trip_id"]) from e
            raise

    def active_trip_ids(self) -> list[str]:
        from boto3.dynamodb.conditions import Attr
        resp = self.table.scan(FilterExpression=Attr("status").is_in(["monitoring", "no_option"]),
                               ProjectionExpression="trip_id")
        return [i["trip_id"] for i in resp.get("Items", [])]


_store = None


def get_store():
    global _store
    if _store is None:
        table = os.environ.get("TRIPS_TABLE")
        _store = DynamoStore(table) if table else MemoryStore()
    return _store
