from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .canonical import sha256
from .errors import ValidationFailure
from .ids import valid_actor, valid_host, valid_id
from .privacy import validate_privacy

Text = Annotated[str, Field(min_length=1, max_length=4000)]
ShortText = Annotated[str, Field(min_length=1, max_length=500)]
TextList = Annotated[list[Text], Field(max_length=50)]
NonEmptyTextList = Annotated[list[Text], Field(min_length=1, max_length=50)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EvidenceRef(StrictModel):
    evidence_id: str
    type: Literal[
        "commit",
        "diff",
        "file",
        "test",
        "benchmark",
        "log",
        "dataset",
        "url",
        "session",
        "manual_note",
    ]
    location: Annotated[str, Field(min_length=1, max_length=2000)]
    description: ShortText
    content_hash: Annotated[str | None, Field(pattern=r"^sha256:[0-9a-f]{64}$")] = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("evidence_id")
    @classmethod
    def evidence_id_valid(cls, value: str) -> str:
        if not valid_id(value, "evd"):
            raise ValueError("invalid evidence identifier")
        return value


class ProjectCreated(StrictModel):
    name: ShortText
    purpose: Text
    stable_constraints: TextList = Field(default_factory=list)
    tags: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=80)]], Field(max_length=30)
    ] = Field(default_factory=list)


class ProjectUpdated(StrictModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "minProperties": 1,
            "anyOf": [
                {"required": ["status"], "properties": {"status": {"type": "string"}}},
                {"required": ["purpose"], "properties": {"purpose": {"type": "string"}}},
                {
                    "required": ["stable_constraints"],
                    "properties": {"stable_constraints": {"type": "array"}},
                },
            ],
        },
    )

    status: Literal["active", "paused", "completed", "archived"] | None = None
    purpose: Text | None = None
    stable_constraints: TextList | None = None

    @model_validator(mode="after")
    def has_change(self) -> "ProjectUpdated":
        if self.status is None and self.purpose is None and self.stable_constraints is None:
            raise ValueError("project update must change at least one field")
        return self


class MilestoneStarted(StrictModel):
    milestone_id: str
    title: ShortText
    objective: Text
    acceptance_criteria: NonEmptyTextList

    @field_validator("milestone_id")
    @classmethod
    def id_valid(cls, value: str) -> str:
        if not valid_id(value, "mil"):
            raise ValueError("invalid milestone identifier")
        return value


class MilestoneCompleted(StrictModel):
    milestone_id: str
    outcome: Text

    @field_validator("milestone_id")
    @classmethod
    def id_valid(cls, value: str) -> str:
        if not valid_id(value, "mil"):
            raise ValueError("invalid milestone identifier")
        return value


TaskStatus = Literal["pending", "ready", "active", "blocked", "review", "completed", "abandoned"]


class TaskCreated(StrictModel):
    task_id: str
    milestone_id: str | None = None
    title: ShortText
    objective: Text
    acceptance_criteria: NonEmptyTextList
    status: TaskStatus
    dependencies: Annotated[list[str], Field(max_length=50)] = Field(default_factory=list)
    owner_type: Literal["human", "agent", "system"]
    owner_id: str

    @field_validator("task_id")
    @classmethod
    def task_id_valid(cls, value: str) -> str:
        if not valid_id(value, "tsk"):
            raise ValueError("invalid task identifier")
        return value

    @field_validator("milestone_id")
    @classmethod
    def milestone_id_valid(cls, value: str | None) -> str | None:
        if value is not None and not valid_id(value, "mil"):
            raise ValueError("invalid milestone identifier")
        return value

    @field_validator("dependencies")
    @classmethod
    def dependencies_valid(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)) or any(not valid_id(value, "tsk") for value in values):
            raise ValueError("invalid task dependency")
        return values

    @field_validator("owner_id")
    @classmethod
    def owner_valid(cls, value: str) -> str:
        if not valid_actor(value):
            raise ValueError("invalid task owner")
        return value

    @model_validator(mode="after")
    def not_self_dependent(self) -> "TaskCreated":
        if self.task_id in self.dependencies:
            raise ValueError("task cannot depend on itself")
        return self


class TaskStatusChanged(StrictModel):
    task_id: str
    from_status: TaskStatus
    to_status: TaskStatus
    reason: Text
    blocked_by_request_ids: Annotated[list[str], Field(max_length=50)] = Field(default_factory=list)

    @field_validator("task_id")
    @classmethod
    def task_id_valid(cls, value: str) -> str:
        if not valid_id(value, "tsk"):
            raise ValueError("invalid task identifier")
        return value

    @field_validator("blocked_by_request_ids")
    @classmethod
    def requests_valid(cls, values: list[str]) -> list[str]:
        if any(not valid_id(value, "req") for value in values):
            raise ValueError("invalid decision request identifier")
        return values

    @model_validator(mode="after")
    def status_changes(self) -> "TaskStatusChanged":
        if self.from_status == self.to_status:
            raise ValueError("task status must change")
        return self


class FindingRecorded(StrictModel):
    finding_id: str
    statement: Text
    epistemic_status: Literal[
        "asserted", "observed", "tested", "accepted", "validated", "superseded"
    ]
    implications: TextList = Field(default_factory=list)
    requires_follow_up: bool = False

    @field_validator("finding_id")
    @classmethod
    def id_valid(cls, value: str) -> str:
        if not valid_id(value, "fnd"):
            raise ValueError("invalid finding identifier")
        return value


class AttemptRecorded(StrictModel):
    attempt_id: str
    objective: Text
    method: Text
    result: Text
    outcome: Literal["succeeded", "failed", "inconclusive"]
    failure_reason: Text | None = None
    conditions: TextList = Field(default_factory=list)
    retry_when: TextList = Field(default_factory=list)

    @field_validator("attempt_id")
    @classmethod
    def id_valid(cls, value: str) -> str:
        if not valid_id(value, "att"):
            raise ValueError("invalid attempt identifier")
        return value

    @model_validator(mode="after")
    def failure_has_reason(self) -> "AttemptRecorded":
        if self.outcome == "failed" and not self.failure_reason:
            raise ValueError("failed attempts require failure_reason")
        return self


class Alternative(StrictModel):
    option: Text
    rejected_because: Text | None = None


class DecisionProposed(StrictModel):
    decision_id: str
    subject: ShortText
    question: Text
    decision: Text
    rationale: TextList
    alternatives_considered: Annotated[list[Alternative], Field(max_length=20)] = Field(
        default_factory=list
    )
    consequences: TextList = Field(default_factory=list)
    reversibility: Literal["easy", "moderate", "hard", "irreversible"] = "moderate"

    @field_validator("decision_id")
    @classmethod
    def id_valid(cls, value: str) -> str:
        if not valid_id(value, "dec"):
            raise ValueError("invalid decision identifier")
        return value


class DecisionProposedDraft(DecisionProposed):
    """Stricter write contract; canonical reads retain 0.1.0 empty-rationale compatibility."""

    rationale: NonEmptyTextList


class DecisionAccepted(StrictModel):
    decision_id: str
    proposal_event_id: str
    acceptance_basis: Text

    @field_validator("decision_id")
    @classmethod
    def decision_id_valid(cls, value: str) -> str:
        if not valid_id(value, "dec"):
            raise ValueError("invalid decision identifier")
        return value

    @field_validator("proposal_event_id")
    @classmethod
    def proposal_valid(cls, value: str) -> str:
        if not valid_id(value, "evt"):
            raise ValueError("invalid proposal event identifier")
        return value


class DecisionOption(StrictModel):
    option: Text
    benefits: TextList = Field(default_factory=list)
    costs: TextList = Field(default_factory=list)


class DecisionRequired(StrictModel):
    request_id: str
    question: Text
    options: Annotated[list[DecisionOption], Field(min_length=1, max_length=20)]
    agent_recommendation: Text | None = None
    blocked_task_ids: Annotated[list[str], Field(max_length=50)] = Field(default_factory=list)
    consequence_of_deferral: Text
    required_by: datetime | None = None
    severity: Literal["low", "medium", "high", "critical"] = "medium"

    @field_validator("request_id")
    @classmethod
    def id_valid(cls, value: str) -> str:
        if not valid_id(value, "req"):
            raise ValueError("invalid request identifier")
        return value

    @field_validator("blocked_task_ids")
    @classmethod
    def task_ids_valid(cls, values: list[str]) -> list[str]:
        if any(not valid_id(value, "tsk") for value in values):
            raise ValueError("invalid task identifier")
        return values


class ChangeRef(StrictModel):
    path: Annotated[str, Field(min_length=1, max_length=1000)]
    summary: Text


class TestRef(StrictModel):
    command: Annotated[str, Field(min_length=1, max_length=1000)]
    result: ShortText
    evidence_id: str | None = None

    @field_validator("evidence_id")
    @classmethod
    def evidence_valid(cls, value: str | None) -> str | None:
        if value is not None and not valid_id(value, "evd"):
            raise ValueError("invalid evidence identifier")
        return value


class SessionHandoff(StrictModel):
    objective: Text
    completed: TextList = Field(default_factory=list)
    changes: Annotated[list[ChangeRef], Field(max_length=100)] = Field(default_factory=list)
    tests: Annotated[list[TestRef], Field(max_length=100)] = Field(default_factory=list)
    finding_event_ids: Annotated[list[str], Field(max_length=100)] = Field(default_factory=list)
    attempt_event_ids: Annotated[list[str], Field(max_length=100)] = Field(default_factory=list)
    decision_event_ids: Annotated[list[str], Field(max_length=100)] = Field(default_factory=list)
    task_event_ids: Annotated[list[str], Field(max_length=100)] = Field(default_factory=list)
    unresolved_questions: TextList = Field(default_factory=list)
    recommended_next_actions: TextList = Field(default_factory=list)
    human_review_required: bool = False

    @field_validator(
        "finding_event_ids", "attempt_event_ids", "decision_event_ids", "task_event_ids"
    )
    @classmethod
    def event_ids_valid(cls, values: list[str]) -> list[str]:
        if any(not valid_id(value, "evt") for value in values):
            raise ValueError("invalid event reference")
        return values


PAYLOAD_MODELS: dict[str, type[StrictModel]] = {
    "core.project.created": ProjectCreated,
    "core.project.updated": ProjectUpdated,
    "core.milestone.started": MilestoneStarted,
    "core.milestone.completed": MilestoneCompleted,
    "core.task.created": TaskCreated,
    "core.task.status_changed": TaskStatusChanged,
    "core.finding.recorded": FindingRecorded,
    "core.attempt.recorded": AttemptRecorded,
    "core.decision.proposed": DecisionProposed,
    "core.decision.accepted": DecisionAccepted,
    "core.decision.required": DecisionRequired,
    "core.session.handoff": SessionHandoff,
}
DRAFT_PAYLOAD_MODELS: dict[str, type[StrictModel]] = {
    **PAYLOAD_MODELS,
    "core.decision.proposed": DecisionProposedDraft,
}
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9_-]*){1,7}$")


class ActorSnapshot(StrictModel):
    type: Literal["human", "agent", "system"]
    harness: Annotated[str | None, Field(max_length=100)] = None
    model: Annotated[str | None, Field(max_length=200)] = None


class EventBase(StrictModel):
    schema_version: Literal[1] = 1
    event_type: str
    workspace_id: str
    project_id: str
    repository_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    host_id: str
    actor_id: str
    actor_snapshot: ActorSnapshot
    occurred_at: datetime
    idempotency_key: Annotated[str, Field(min_length=1, max_length=200)]
    payload: dict[str, Any]
    evidence_refs: Annotated[list[EvidenceRef], Field(max_length=100)] = Field(default_factory=list)
    supersedes: Annotated[list[str], Field(max_length=100)] = Field(default_factory=list)
    confidence: Literal[
        "asserted", "observed", "tested", "accepted", "validated", "provisional", "superseded"
    ] = "asserted"
    human_review_required: bool = False

    @field_validator("event_type")
    @classmethod
    def type_valid(cls, value: str) -> str:
        if not _EVENT_TYPE_RE.fullmatch(value):
            raise ValueError("invalid namespaced event type")
        if value.startswith("core.") and value not in PAYLOAD_MODELS:
            raise ValueError("unsupported core event type")
        return value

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

    @field_validator("repository_id")
    @classmethod
    def repo_valid(cls, value: str | None) -> str | None:
        if value is not None and not valid_id(value, "repo"):
            raise ValueError("invalid repository identifier")
        return value

    @field_validator("task_id")
    @classmethod
    def task_valid(cls, value: str | None) -> str | None:
        if value is not None and not valid_id(value, "tsk"):
            raise ValueError("invalid task identifier")
        return value

    @field_validator("session_id")
    @classmethod
    def session_valid(cls, value: str | None) -> str | None:
        if value is not None and not valid_id(value, "ses"):
            raise ValueError("invalid session identifier")
        return value

    @field_validator("host_id")
    @classmethod
    def host_valid(cls, value: str) -> str:
        if not valid_host(value):
            raise ValueError("invalid host identifier")
        return value

    @field_validator("actor_id")
    @classmethod
    def actor_valid(cls, value: str) -> str:
        if not valid_actor(value):
            raise ValueError("invalid actor identifier")
        return value

    @field_validator("occurred_at")
    @classmethod
    def occurred_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("supersedes")
    @classmethod
    def supersedes_valid(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)) or any(not valid_id(value, "evt") for value in values):
            raise ValueError("invalid or duplicate supersedes reference")
        return values

    @model_validator(mode="after")
    def payload_valid(self) -> "EventBase":
        had_task_event_ids = "task_event_ids" in self.payload
        payload_model = PAYLOAD_MODELS.get(self.event_type)
        if payload_model is not None:
            self.payload = payload_model.model_validate(self.payload).model_dump(
                mode="json", exclude_none=True
            )
        if self.event_type == "core.session.handoff" and not had_task_event_ids:
            self.payload.pop("task_event_ids", None)
        return self


class EventDraft(EventBase):
    @model_validator(mode="after")
    def stricter_write_payload(self) -> "EventDraft":
        had_task_event_ids = "task_event_ids" in self.payload
        payload_model = DRAFT_PAYLOAD_MODELS.get(self.event_type)
        if payload_model is not None:
            self.payload = payload_model.model_validate(self.payload).model_dump(
                mode="json", exclude_none=True
            )
        if self.event_type == "core.session.handoff" and not had_task_event_ids:
            self.payload.pop("task_event_ids", None)
        return self


class CanonicalEvent(EventBase):
    event_id: str
    recorded_at: datetime
    host_sequence: Annotated[int, Field(gt=0)]

    @field_validator("event_id")
    @classmethod
    def event_id_valid(cls, value: str) -> str:
        if not valid_id(value, "evt"):
            raise ValueError("invalid event identifier")
        return value

    @field_validator("recorded_at")
    @classmethod
    def recorded_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("recorded_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    def draft_fingerprint(self) -> str:
        return sha256(
            self.model_dump(
                mode="json",
                exclude={"event_id", "recorded_at", "host_sequence"},
                exclude_none=True,
            )
        )

    def content_hash(self) -> str:
        return sha256(self)


def validate_draft(raw: Any) -> EventDraft:
    validate_privacy(raw)
    try:
        return EventDraft.model_validate(raw)
    except Exception as exc:
        raise ValidationFailure("event draft failed validation") from exc


def validate_event(raw: Any) -> CanonicalEvent:
    validate_privacy(raw)
    try:
        return CanonicalEvent.model_validate(raw)
    except Exception as exc:
        raise ValidationFailure("canonical event failed validation") from exc
