from __future__ import annotations

import pytest

from control_surface.iterm2_adapter import probe_iterm2_current


def test_explicit_current_iterm2_evidence_is_identity_validated_observe_only():
    session_id = "w2t2p0:7B63B203-15E8-46F5-B4CC-3AA507395350"
    capability = probe_iterm2_current(
        environment={
            "TERM_PROGRAM": "iTerm.app",
            "TERM_PROGRAM_VERSION": "3.6.11",
            "ITERM_SESSION_ID": session_id,
        },
        platform="darwin",
    )
    assert capability.adapter == "iterm2-current"
    assert capability.adapter_version == "3.6.11"
    assert capability.native_session_id == session_id
    assert capability.navigable is False
    assert capability.reason == (
        "iTerm2 session identity is validated; exact visible reveal is unavailable — observe-only."
    )


def test_iterm2_probe_requires_local_mac_evidence_and_rejects_hostile_ids():
    environment = {
        "TERM_PROGRAM": "iTerm.app",
        "ITERM_SESSION_ID": "w0t0p0:valid",
    }
    assert probe_iterm2_current(environment=environment, platform="linux").adapter == "generic"
    assert probe_iterm2_current(environment={}, platform="darwin").adapter == "generic"
    for hostile in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "w0t0p0:good\nopen bad",
        "--args",
    ):
        with pytest.raises(ValueError, match="invalid iTerm2 session"):
            probe_iterm2_current(
                environment={"TERM_PROGRAM": "iTerm.app", "ITERM_SESSION_ID": hostile},
                platform="darwin",
            )
