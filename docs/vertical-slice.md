# Vertical-slice boundary

## Demonstrated logically in tests

1. A relay representing host A accepts a project creation, finding, failed attempt, proposed decision, required human decision, and handoff while no central service is available.
2. Events remain durable and pending across relay object/process restart.
3. One-shot synchronisation delivers them to an immutable central store.
4. Lost acknowledgement is handled by duplicate-safe replay.
5. A client representing host B reads the deterministic project state and briefing.
6. JSONL export restores the same event set and projection into an empty store.
7. Project status, milestone, task transitions, accepted decisions, ownership, acceptance criteria, and manually verified dependency-ready actions project deterministically.
8. Backdated source timestamps do not invert same-host milestone/task entity transitions, and invalid task chains never become executable actions.

## Not yet demonstrated

- two real machines or private-network transport;
- a successful 48-hour real-project re-entry trial (the private Phase 0 reconstruction required bounded current-state fixes first);
- Pi lifecycle/tool registration;
- background retry scheduling or OS services;
- host token provisioning/revocation, TLS, Tailscale, OIDC, or RBAC;
- automated temporal freshness, repository-activity comparison, missing-handoff inference, or cross-host unsynchronised-event coverage;
- automated dependency solving beyond strict manually-authored task states and completed-dependency checks;
- existing private dashboard/project-tracking integration (explicitly prohibited for this implementation);
- Claude Code, Beads, PostgreSQL, or public release.

The loopback, read-only Project Explorer is demonstrated through server-level tests, desktop and
390-pixel browser captures, all six views, mutation rejection, Host-header protection, and strict
projected-value escaping. This does not demonstrate remote deployment, authentication, or a public
hosted service.

Task-backed ready actions are emitted only when the project is active, one milestone is current, the transition chain is valid, and recorded dependencies are completed. Free-form handoff recommendations remain separately labelled as not dependency-validated.
