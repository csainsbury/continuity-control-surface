from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from .presence_models import validate_iterm2_session_id


@dataclass(frozen=True)
class ITerm2Capability:
    adapter: str
    adapter_version: str
    native_session_id: str | None
    reason: str

    @property
    def navigable(self) -> bool:
        return False


def probe_iterm2_current(
    *,
    environment: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> ITerm2Capability:
    environment = environment if environment is not None else __import__("os").environ
    platform = platform if platform is not None else sys.platform
    session_id = environment.get("ITERM_SESSION_ID")
    if platform != "darwin" or environment.get("TERM_PROGRAM") != "iTerm.app" or not session_id:
        return ITerm2Capability(
            adapter="generic",
            adapter_version="manual-1",
            native_session_id=None,
            reason="Current iTerm2 environment evidence is absent; registered observe-only.",
        )
    validate_iterm2_session_id(session_id)
    raw_version = environment.get("TERM_PROGRAM_VERSION", "current")
    version = (
        raw_version if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,31}", raw_version) else "current"
    )
    return ITerm2Capability(
        adapter="iterm2-current",
        adapter_version=version,
        native_session_id=session_id,
        reason=(
            "iTerm2 session identity is validated; exact visible reveal is unavailable "
            "— observe-only."
        ),
    )
