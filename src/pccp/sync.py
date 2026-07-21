from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from .local_queue import LocalQueue
from .privacy import validate_privacy

Transport = Callable[[list[dict[str, Any]]], list[dict[str, str]]]
_ALLOWED_STATUSES = {"accepted", "duplicate", "rejected", "conflict"}


def _validate_results(results: Any, expected_ids: list[str]) -> list[dict[str, str]]:
    if not isinstance(results, list):
        raise ValueError("invalid sync result envelope")
    validated: list[dict[str, str]] = []
    allowed_fields = {"event_id", "status", "code", "reason", "canonical_event_id"}
    for item in results:
        if not isinstance(item, dict) or set(item) - allowed_fields:
            raise ValueError("invalid sync result")
        validate_privacy(item)
        event_id = item.get("event_id")
        status = item.get("status")
        if not isinstance(event_id, str) or status not in _ALLOWED_STATUSES:
            raise ValueError("invalid sync result")
        clean = {"event_id": event_id, "status": status}
        for field in ("code", "reason", "canonical_event_id"):
            value = item.get(field)
            if value is not None:
                if not isinstance(value, str) or len(value) > 500:
                    raise ValueError("invalid sync result detail")
                clean[field] = value
        validated.append(clean)
    received_ids = [item["event_id"] for item in validated]
    if len(received_ids) != len(set(received_ids)) or set(received_ids) != set(expected_ids):
        raise ValueError("sync results do not match attempted events")
    return validated


def sync_once(
    queue: LocalQueue,
    *,
    central_url: str | None = None,
    token: str | None = None,
    transport: Transport | None = None,
) -> dict[str, Any]:
    events = queue.pending()
    if not events:
        return {"status": "idle", "results": []}
    event_ids = [event.event_id for event in events]
    attempt_id = queue.begin_attempt(event_ids)
    payload = [event.model_dump(mode="json", exclude_none=True) for event in events]
    try:
        if transport is not None:
            results = transport(payload)
        else:
            if not central_url:
                raise ValueError("central_url is required")
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            response = httpx.post(
                f"{central_url.rstrip('/')}/v1/events/batch",
                json={"events": payload},
                headers=headers,
                timeout=10.0,
            )
            response.raise_for_status()
            results = response.json()["results"]
        results = _validate_results(results, event_ids)
        queue.apply_results(attempt_id, results)
        return {"status": "completed", "results": results}
    except Exception:
        queue.finish_failed_attempt(attempt_id)
        raise
