from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from .errors import ValidationFailure

MAX_EVENT_BYTES = 128 * 1024
_SENSITIVE_KEYS = {
    "password",
    "passwd",
    "secret",
    "client_secret",
    "access_token",
    "refresh_token",
    "authorization",
    "api_key",
    "apikey",
    "private_key",
}
_SECRET_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/-]{12,}"),
    re.compile(r"\b(?:sk|ghp|github_pat)_[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)


def _normalise_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")


def _scan(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if _normalise_key(str(key)) in _SENSITIVE_KEYS:
                raise ValidationFailure("event rejected by privacy policy")
            _scan(child)
    elif isinstance(value, list):
        for child in value:
            _scan(child)
    elif isinstance(value, str):
        for pattern in _SECRET_PATTERNS:
            if pattern.search(value):
                raise ValidationFailure("event rejected by privacy policy")
        if value.startswith(("http://", "https://")):
            parsed = urlsplit(value)
            if parsed.username is not None or parsed.password is not None:
                raise ValidationFailure("event rejected by privacy policy")


def validate_privacy(value: Any) -> None:
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValidationFailure("event is not valid bounded JSON") from exc
    if len(encoded) > MAX_EVENT_BYTES:
        raise ValidationFailure("event exceeds maximum size")
    _scan(value)
