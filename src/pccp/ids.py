from __future__ import annotations

import re
import secrets
import time

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ID_RE = re.compile(r"^(ws|prj|repo|mil|tsk|ses|evt|dec|req|fnd|att|evd)_[0-9A-HJKMNP-TV-Z]{26}$")
_HOST_RE = re.compile(r"^host_[a-z0-9][a-z0-9._-]{1,62}$")
_ACTOR_RE = re.compile(r"^actor_[a-z0-9][a-z0-9._-]{1,62}$")


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def new_id(prefix: str) -> str:
    if prefix not in {
        "ws",
        "prj",
        "repo",
        "mil",
        "tsk",
        "ses",
        "evt",
        "dec",
        "req",
        "fnd",
        "att",
        "evd",
    }:
        raise ValueError("unsupported identifier prefix")
    timestamp = int(time.time() * 1000) & ((1 << 48) - 1)
    randomness = secrets.randbits(80)
    return f"{prefix}_{_encode(timestamp, 10)}{_encode(randomness, 16)}"


def valid_id(value: str, prefix: str | None = None) -> bool:
    match = _ID_RE.fullmatch(value)
    return bool(match and (prefix is None or match.group(1) == prefix))


def valid_host(value: str) -> bool:
    return bool(_HOST_RE.fullmatch(value))


def valid_actor(value: str) -> bool:
    return bool(_ACTOR_RE.fullmatch(value))
