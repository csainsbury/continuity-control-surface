from __future__ import annotations

import re
import secrets
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pccp.ids import valid_actor, valid_host, valid_id

SurfaceObservationState = Literal["observed", "stale", "explicitly_closed", "unknown"]
ReportedMode = Literal[
    "waiting_human", "waiting_tool", "prompt_ready", "working", "idle", "unknown"
]
ReportSource = Literal["user", "adapter"]
ContinuityState = Literal[
    "handoff_confirmed", "handoff_at_risk", "handoff_unknown", "not_applicable"
]
NavigationCapability = Literal["navigable", "observe_only", "unsupported"]
HostReachability = Literal["local", "remote_cached"]
HostTrust = Literal["local", "ssh_config"]
TerminalAdapterName = Literal["generic", "zellij-current", "iterm2-current"]

_OPERATIONAL_ID = re.compile(r"^(srf|enr|hinc)_[0-9a-f]{32}$")
_SAFE_ALIAS = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")
_SAFE_PROVENANCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
_SAFE_ADAPTER_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_-]{0,31}$")
_SAFE_ZELLIJ_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_ITERM_SESSION_ID = re.compile(
    r"^w[0-9]{1,6}t[0-9]{1,6}p[0-9]{1,6}[:.][A-Fa-f0-9][A-Fa-f0-9-]{7,63}$"
)
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def new_operational_id(prefix: Literal["srf", "enr", "hinc"]) -> str:
    return f"{prefix}_{secrets.token_hex(16)}"


def validate_operational_id(value: str, prefix: str) -> str:
    if not _OPERATIONAL_ID.fullmatch(value) or not value.startswith(f"{prefix}_"):
        raise ValueError(f"invalid {prefix} identifier")
    return value


def validate_zellij_session_name(value: str) -> str:
    if not _SAFE_ZELLIJ_NAME.fullmatch(value):
        raise ValueError("invalid Zellij session evidence")
    return value


def validate_iterm2_session_id(value: str) -> str:
    if not _SAFE_ITERM_SESSION_ID.fullmatch(value):
        raise ValueError("invalid iTerm2 session evidence")
    return value


def validate_operational_display(value: str) -> str:
    if _CONTROL_CHARACTERS.search(value):
        raise ValueError("operational display value cannot contain ASCII control characters")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class HostIdentity(StrictModel):
    enrolled_host_id: str
    host_incarnation_id: str
    host_alias: str
    created_at: datetime

    @field_validator("enrolled_host_id")
    @classmethod
    def enrolled_id_valid(cls, value: str) -> str:
        return validate_operational_id(value, "enr")

    @field_validator("host_incarnation_id")
    @classmethod
    def incarnation_id_valid(cls, value: str) -> str:
        return validate_operational_id(value, "hinc")

    @field_validator("host_alias")
    @classmethod
    def alias_valid(cls, value: str) -> str:
        if not _SAFE_ALIAS.fullmatch(value):
            raise ValueError("invalid enrolled-host alias")
        return value

    @field_validator("created_at")
    @classmethod
    def created_at_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("created_at must be timezone-aware")
        return value


class WorkSessionBinding(StrictModel):
    workspace_id: str
    project_id: str
    session_id: str
    created_at: datetime
    objective: str | None = Field(default=None, max_length=240)

    @field_validator("workspace_id")
    @classmethod
    def workspace_valid(cls, value: str) -> str:
        if not valid_id(value, "ws"):
            raise ValueError("invalid workspace identifier")
        return value

    @field_validator("project_id")
    @classmethod
    def project_valid(cls, value: str) -> str:
        if not valid_id(value, "prj"):
            raise ValueError("invalid project identifier")
        return value

    @field_validator("session_id")
    @classmethod
    def session_valid(cls, value: str) -> str:
        if not valid_id(value, "ses"):
            raise ValueError("invalid session identifier")
        return value

    @field_validator("created_at")
    @classmethod
    def created_at_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("created_at must be timezone-aware")
        return value

    @field_validator("objective")
    @classmethod
    def objective_safe(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value or _CONTROL_CHARACTERS.search(value):
            raise ValueError(
                "session objective must be non-empty and contain no control characters"
            )
        return value


class SurfaceRegistration(StrictModel):
    surface_incarnation_id: str
    enrolled_host_id: str
    host_incarnation_id: str
    workspace_id: str
    project_id: str
    session_id: str
    host_id: str
    actor_id: str
    adapter: TerminalAdapterName
    adapter_version: str
    harness: str | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=200)
    local_label: str | None = Field(default=None, max_length=80)
    first_observed_at: datetime
    last_observed_at: datetime
    lease_seconds: int = Field(ge=1, le=86_400)
    reported_mode: ReportedMode = "unknown"
    reported_by: str | None = None
    report_source: ReportSource | None = None
    reported_at: datetime | None = None
    closed_at: datetime | None = None
    native_zellij_session: str | None = None
    native_iterm2_session: str | None = None

    @field_validator("surface_incarnation_id")
    @classmethod
    def surface_id_valid(cls, value: str) -> str:
        return validate_operational_id(value, "srf")

    @field_validator("enrolled_host_id")
    @classmethod
    def enrolled_id_valid(cls, value: str) -> str:
        return validate_operational_id(value, "enr")

    @field_validator("host_incarnation_id")
    @classmethod
    def host_incarnation_valid(cls, value: str) -> str:
        return validate_operational_id(value, "hinc")

    @field_validator("workspace_id")
    @classmethod
    def workspace_valid(cls, value: str) -> str:
        if not valid_id(value, "ws"):
            raise ValueError("invalid workspace identifier")
        return value

    @field_validator("project_id")
    @classmethod
    def project_valid(cls, value: str) -> str:
        if not valid_id(value, "prj"):
            raise ValueError("invalid project identifier")
        return value

    @field_validator("session_id")
    @classmethod
    def session_valid(cls, value: str) -> str:
        if not valid_id(value, "ses"):
            raise ValueError("invalid session identifier")
        return value

    @field_validator("host_id")
    @classmethod
    def host_valid(cls, value: str) -> str:
        if not valid_host(value):
            raise ValueError("invalid continuity host identifier")
        return value

    @field_validator("actor_id")
    @classmethod
    def actor_valid(cls, value: str) -> str:
        if not valid_actor(value):
            raise ValueError("invalid continuity actor identifier")
        return value

    @field_validator("adapter_version")
    @classmethod
    def adapter_version_valid(cls, value: str) -> str:
        if not _SAFE_ADAPTER_VERSION.fullmatch(value):
            raise ValueError("invalid adapter version")
        return value

    @field_validator("reported_by")
    @classmethod
    def reported_by_valid(cls, value: str | None) -> str | None:
        if value is not None and not _SAFE_PROVENANCE.fullmatch(value):
            raise ValueError("invalid report provenance")
        return value

    @field_validator("harness", "model", "local_label")
    @classmethod
    def display_values_safe(cls, value: str | None) -> str | None:
        return validate_operational_display(value) if value is not None else None

    @field_validator("first_observed_at", "last_observed_at", "reported_at", "closed_at")
    @classmethod
    def timestamps_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("presence timestamps must be timezone-aware")
        return value

    @field_validator("native_zellij_session")
    @classmethod
    def zellij_name_valid(cls, value: str | None) -> str | None:
        return validate_zellij_session_name(value) if value is not None else None

    @field_validator("native_iterm2_session")
    @classmethod
    def iterm2_session_valid(cls, value: str | None) -> str | None:
        return validate_iterm2_session_id(value) if value is not None else None

    @model_validator(mode="after")
    def dimensions_consistent(self) -> "SurfaceRegistration":
        if self.last_observed_at < self.first_observed_at:
            raise ValueError("last observation precedes first observation")
        provenance = (self.reported_by, self.report_source, self.reported_at)
        if self.reported_mode == "unknown" and any(value is not None for value in provenance):
            raise ValueError("unknown mode cannot have report provenance")
        if self.reported_mode != "unknown" and any(value is None for value in provenance):
            raise ValueError("explicit mode requires complete report provenance")
        locators = (self.native_zellij_session, self.native_iterm2_session)
        if self.adapter == "generic" and any(locator is not None for locator in locators):
            raise ValueError("generic surface cannot store a navigation locator")
        if self.adapter == "zellij-current" and self.native_zellij_session is None:
            raise ValueError("Zellij surface requires validated current-session evidence")
        if self.adapter == "zellij-current" and self.native_iterm2_session is not None:
            raise ValueError("Zellij surface cannot store an iTerm2 locator")
        if self.adapter == "iterm2-current" and self.native_iterm2_session is None:
            raise ValueError("iTerm2 surface requires validated current-session evidence")
        if self.adapter == "iterm2-current" and self.native_zellij_session is not None:
            raise ValueError("iTerm2 surface cannot store a Zellij locator")
        return self


class PresenceSnapshot(StrictModel):
    surface_incarnation_id: str
    enrolled_host_id: str
    host_incarnation_id: str
    host_alias: str
    workspace_id: str
    project_id: str
    session_id: str
    host_id: str
    actor_id: str
    adapter: TerminalAdapterName
    adapter_version: str
    harness: str | None
    model: str | None
    host_reachability: HostReachability
    host_trust: HostTrust
    observation_state: SurfaceObservationState
    observed_at: datetime
    reported_mode: ReportedMode
    reported_by: str | None
    report_source: ReportSource | None
    reported_at: datetime | None
    continuity_state: ContinuityState
    continuity_reason: str = Field(max_length=300)
    navigation_capability: NavigationCapability
    navigation_limitation: str = Field(max_length=300)

    @field_validator("surface_incarnation_id")
    @classmethod
    def surface_id_valid(cls, value: str) -> str:
        return validate_operational_id(value, "srf")

    @field_validator("enrolled_host_id")
    @classmethod
    def enrolled_id_valid(cls, value: str) -> str:
        return validate_operational_id(value, "enr")

    @field_validator("host_incarnation_id")
    @classmethod
    def host_incarnation_valid(cls, value: str) -> str:
        return validate_operational_id(value, "hinc")

    @field_validator("observed_at", "reported_at")
    @classmethod
    def timestamps_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("snapshot timestamps must be timezone-aware")
        return value

    @field_validator("harness", "model")
    @classmethod
    def display_values_safe(cls, value: str | None) -> str | None:
        return validate_operational_display(value) if value is not None else None


OUTWARD_PRESENCE_KEYS = frozenset(PresenceSnapshot.model_fields)
