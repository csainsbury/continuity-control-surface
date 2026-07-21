# ADR-002: Restore minimal current-state semantics after Gate 0

Status: accepted for prototype revision

## Context

The first reconstructed project history represented findings, failed attempts, evidence, a proposed decision, a decision request and one handoff. Independent Gate 0 review returned FIX-FIRST because accepted direction, milestone/task state, honest freshness coverage and decision rationale were not visible as current state.

## Decision

Add the smallest blueprint-aligned events needed for the 48-hour single-machine trial:

- `core.project.updated`
- `core.milestone.started` and `core.milestone.completed`
- `core.task.created` and `core.task.status_changed`
- `core.decision.accepted`

The projector exposes project status, one current milestone, task states, manually dependency-validated human/agent actions, accepted versus proposed decisions, unresolved questions, latest event/handoff timestamps, and explicit coverage limitations.

The renderer must never equate structural consistency with freshness. Until repository/activity and missing-handoff checks exist it reports temporal freshness as **not assessed**.

## Consequences

- Phase 0 histories must include task acceptance criteria and ownership rather than relying only on handoff prose.
- Decision acceptance records the accepting event actor and references the proposal.
- Full rejected/superseded/implemented/validated decision states, automated dependency solving, missing-handoff inference and cross-host freshness remain deferred.
- This is schema bundle `0.2.0`. The canonical reader preserves baseline-valid `0.1.0` payloads while the new draft/write contract requires non-empty rationale and acceptance criteria; both contracts are published and regression-tested. Old binaries reject the new core types. Pilot upgrades must be atomic: upgrade readers before writing new events, retain JSONL backup, and do not roll back once `0.2.0` events exist.
