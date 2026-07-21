from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .presence_models import PresenceSnapshot, validate_iterm2_session_id, validate_operational_id

_SAFE_REMOTE_ALIAS = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")
_SAFE_SSH_TARGET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,126}$")
_SAFE_REMOTE_PATH = re.compile(r"^(?:/[A-Za-z0-9._-]+)+$")
_SAFE_REMOTE_COMMAND = re.compile(r"^(?:[A-Za-z0-9._-]+|(?:/[A-Za-z0-9._-]+)+)$")


class StrictRemoteModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RemoteHostConfig(StrictRemoteModel):
    remote_alias: str
    ssh_target: str
    remote_presence_db: str
    surface_command: str = "surface"
    enrolled_host_id: str | None = None
    last_host_incarnation_id: str | None = None
    created_at: datetime
    last_pull_at: datetime | None = None

    @field_validator("remote_alias")
    @classmethod
    def alias_valid(cls, value: str) -> str:
        if not _SAFE_REMOTE_ALIAS.fullmatch(value):
            raise ValueError("invalid remote host alias")
        return value

    @field_validator("ssh_target")
    @classmethod
    def ssh_target_valid(cls, value: str) -> str:
        if not _SAFE_SSH_TARGET.fullmatch(value):
            raise ValueError("invalid SSH config target")
        return value

    @field_validator("remote_presence_db")
    @classmethod
    def remote_path_valid(cls, value: str) -> str:
        if not _SAFE_REMOTE_PATH.fullmatch(value):
            raise ValueError("remote presence path must be an absolute safe path")
        return value

    @field_validator("surface_command")
    @classmethod
    def command_valid(cls, value: str) -> str:
        if not _SAFE_REMOTE_COMMAND.fullmatch(value):
            raise ValueError("remote surface command must be a safe name or absolute path")
        return value

    @field_validator("enrolled_host_id")
    @classmethod
    def enrolled_id_valid(cls, value: str | None) -> str | None:
        return validate_operational_id(value, "enr") if value is not None else None

    @field_validator("last_host_incarnation_id")
    @classmethod
    def incarnation_id_valid(cls, value: str | None) -> str | None:
        return validate_operational_id(value, "hinc") if value is not None else None

    @field_validator("created_at", "last_pull_at")
    @classmethod
    def timestamps_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("remote registry timestamps must be timezone-aware")
        return value


class RemoteSurfaceBinding(StrictRemoteModel):
    remote_alias: str
    surface_incarnation_id: str
    local_iterm_session_id: str
    local_label: str | None = Field(default=None, max_length=80)
    created_at: datetime

    @field_validator("remote_alias")
    @classmethod
    def alias_valid(cls, value: str) -> str:
        if not _SAFE_REMOTE_ALIAS.fullmatch(value):
            raise ValueError("invalid remote host alias")
        return value

    @field_validator("surface_incarnation_id")
    @classmethod
    def surface_id_valid(cls, value: str) -> str:
        return validate_operational_id(value, "srf")

    @field_validator("local_iterm_session_id")
    @classmethod
    def iterm_id_valid(cls, value: str) -> str:
        return validate_iterm2_session_id(value)

    @field_validator("created_at")
    @classmethod
    def created_at_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("binding timestamp must be timezone-aware")
        return value


class CachedRemoteSurface(StrictRemoteModel):
    remote_alias: str
    snapshot: PresenceSnapshot
    pulled_at: datetime
    local_label: str | None = None
    local_iterm_session_id: str | None = None

    @field_validator("pulled_at")
    @classmethod
    def pulled_at_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("pull timestamp must be timezone-aware")
        return value
