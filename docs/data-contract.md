# Prototype data contract

## Authority

Adapters submit `EventDraft`. The local relay validates privacy and schema constraints, then atomically assigns `event_id`, `recorded_at`, and a positive monotonic `host_sequence`. The resulting `CanonicalEvent` is immutable.

## Event set

The prototype implements:

- `core.project.created` and `core.project.updated`
- `core.milestone.started` and `core.milestone.completed`
- `core.task.created` and `core.task.status_changed`
- `core.finding.recorded`
- `core.attempt.recorded`
- `core.decision.proposed`, `core.decision.accepted`, and `core.decision.required`
- `core.session.handoff`

Unknown `core.*` types fail closed. A syntactically valid non-core namespace is retained as an opaque event and produces an unprojected-event warning.

## Idempotency

- `event_id` is globally unique.
- Adapter idempotency is scoped by `(workspace_id, host_id, actor_id, idempotency_key)`.
- `(workspace_id, host_id, host_sequence)` is unique.
- Exact retry returns `duplicate`.
- Reuse of any identity with different canonical/draft content returns `conflict`; it is never silently called a duplicate.
- A relay database must not be reinitialised under an existing `host_id`; host reincarnation is deferred and therefore requires a new host identifier.

## Ordering and corrections

Per-host sequence is preserved. Cross-host timestamps are presentation metadata, not causal truth. Projection uses a stable order `(occurred_at, host_id, host_sequence, event_id)` and resolves corrections by explicit event ID. Missing, self, cross-project, cyclic, and multiply-superseded relationships become integrity warnings rather than timestamp-based guesses.

The full decision accepted/rejected/superseded lifecycle is deliberately deferred; generic `supersedes` is only a prototype correction seam.

## Storage

Local and central event-content tables reject SQL `UPDATE` and `DELETE` using triggers. Local delivery state is separate and may move monotonically from `pending` to `acknowledged` or `rejected`. A crash before acknowledgement leaves an event pending for safe replay. SQLite uses foreign keys, WAL, `synchronous=FULL`, and a busy timeout.

## Determinism

Canonical projected state contains no current wall-clock value. It carries a stable source fingerprint, source event count, latest source-event timestamp, and latest recorded handoff timestamp. Briefing text is a deterministic rendering of that state. Structural consistency is reported separately from temporal freshness. Until an explicit `as_of` and repository/activity coverage contract exists, freshness is reported as `not_assessed` with visible coverage warnings.

## Compatibility and deployment rule

Schema bundle `0.2.0` adds current project, milestone, task, and accepted-decision events. Existing `0.1.0` histories remain readable by the new binary, including boundary-valid records such as a proposed decision with an empty rationale. The `0.2.0` draft/write contract is stricter and requires non-empty rationale and acceptance criteria; the bundle publishes both write payloads and compatibility-read payloads. An old binary rejects the new `core.*` types. Upgrade is therefore atomic at the prototype boundary: deploy all readers/relays before writing a `0.2.0` event, retain a JSONL backup, and do not roll back to `0.1.0` after new event types have been recorded.

## Privacy boundary

Recursive secret-pattern checks, bounded JSON size, strict core schemas, and credential-bearing URL checks run before persistence. Rejections are sanitised and do not echo input. These checks are defence in depth, not comprehensive DLP. No telemetry, transcript capture, evidence-content copying, or external model call exists.
