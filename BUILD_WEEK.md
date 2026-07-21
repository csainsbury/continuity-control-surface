# Build Week record

## Competition window

The submission period began July 13, 2026. Two dated private development checkpoints established
the ledger baseline before this primary implementation thread. They remain private evidence and
will not be commits in the clean public repository.

| Date | Evidence location | Contribution |
| --- | --- | --- |
| 2026-07-17 | Private development record | Established the isolated local-first event ledger baseline. |
| 2026-07-17 | Private development record | Added current project, milestone, task, and accepted-decision projections. |
| 2026-07-18 | Primary Codex implementation thread | Audited the baseline; added the Control Surface CLI, Project Explorer, judge demonstration, tests, and submission materials. |
| 2026-07-19 | Primary Codex implementation thread | Hardened local presence transitions and Zellij reads; added the attention-first terminal queue, resumable project context, and opt-in zsh lifecycle hooks. |
| 2026-07-19 | Primary Codex implementation thread | Added explicit iTerm2 identity capture, Zellij container attach, and a keyboard-first terminal attention queue. |
| 2026-07-19 | Primary Codex implementation thread | Added bounded, explicit SSH snapshot pull for headless Linux presence and owner-local iTerm2 bindings without remote execution or terminal-content capture. |
| 2026-07-21 | Primary Codex implementation thread | Tested source-qualified iTerm reveal fail-closed, found owner-visible targeting unreliable, and retained iTerm identity as observe-only. |

This document does not infer the model provenance of the private July 17 work. The repository owner
confirmed that the July 18-19 thread used Codex with GPT-5.6 (SOL).

## Codex and GPT-5.6 contributions

- inspected the README, architecture records, contracts, implementation, tests, and private
  development history;
- verified 24 baseline tests and Ruff before editing;
- designed a sibling public package that preserves the frozen `pccp` implementation;
- implemented a primary `surface` CLI while retaining the existing `pccp` command;
- implemented thin semantic capture commands for findings, attempts, and handoffs using the existing
  event validators and durable local queue;
- implemented the read-only Project Explorer with portfolio attention, structured orientation,
  semantic recent context, decision rationale, forward lanes, timeline, and secondary agent brief;
- implemented deterministic, projection-derived attention badges and priority ordering;
- implemented a deterministic judge demonstration that exercises the existing offline capture,
  synchronization, duplicate-safe replay, projection, and briefing engine;
- expanded the synthetic demonstration to three projects on two logical hosts, including accepted
  rationale, human judgement, failed retryable work, handoffs, and agent-ready work;
- added hostile-value HTML escaping, safe evidence-link allowlisting, navigation, recent-boundary,
  decision, timeline, mutation, and deterministic-output coverage;
- hardened the explorer against DNS rebinding, bounded Timeline rendering to 25-event pages,
  grouped each request from one store snapshot, resolved task references to readable titles, and
  completed system-ready and abandoned task presentation;
- corrected the fictional release sequence, removed absolute judge-output paths, and verified the
  selected-project and six-view navigation at a 390-pixel viewport;
- drafted public, workflow, security, licensing, and judge documentation;
- prepared a preregistered N=1 re-entry protocol without inventing results or claiming
  comprehension;
- implemented a local-only terminal-orientation plane with strict surface incarnation identity,
  mutable owner-protected presence, exact-tuple continuity joins, manual lifecycle CLI, bounded
  Zellij-current capability probing, and an opt-in read-only Execution view;
- verified parallel per-project cardinality with four independently stateful Claude/Codex-labelled
  surfaces, including two surface incarnations sharing one container-level Zellij locator.
- hardened the local presence store against arbitrary-parent permission changes and made close,
  heartbeat, and mode transitions atomic;
- replaced post-capture Zellij truncation with terminating byte-bounded reads;
- redesigned Execution as an attention-first, filterable multi-terminal queue with deterministic
  project context and direct Project Explorer navigation;
- added an opt-in idempotent zsh lifecycle integration that preserves existing hooks and never uses
  `preexec` or captures terminal content.
- added validated iTerm2-current identity registration, structured Zellij attach,
  and a dependency-free `surface execution` TUI without adding remote transport or browser PTY access.
- exercised a publishable four-surface local demonstration with two Claude-labelled surfaces,
  iTerm2 observation, and Zellij container attach; all surface/session identities remained distinct.
- added strict SSH-config host enrollment, pinned remote operational identity, bounded sanitized
  snapshot pull, transactional cache replacement, and explicit iTerm2 bindings for remote surfaces;
  web requests remain read-only cache reads and never execute SSH.
- preserved collision-safe local/remote row keys and the fail-closed reveal route security boundary;
  owner-visible probing did not validate exact iTerm targeting, so iTerm2 rows expose no navigation
  action while explicitly closed surfaces remain view-only.

The July 18 thread did not create all underlying offline and synchronization mechanics. Those
mechanics were part of the private baseline and are exercised through the new public demonstration.

## Human decisions

The repository owner explicitly decided to:

- use the public name **Control Surface** while retaining `pccp` internally;
- freeze `src/pccp/**`, `schemas/**`, and all event contracts;
- derive `NEEDS HUMAN`, `BLOCKED`, and `READY` solely from existing projections;
- order portfolio attention as `NEEDS HUMAN`, `BLOCKED`, `READY`, then unlabelled;
- reject attention scoring, MCP, PostgreSQL, and new event semantics;
- initially limit the product UI to one loopback, read-only page, then explicitly approve an
  opt-in `/execution` route backed by a separate local presence database, with canonical state
  remaining read-only, iTerm2 observe-only, and Zellij navigation container-level;
- describe timeline ordering as deterministic presentation, not cross-host causal inference;
- use an exact handoff-bounded recent-context rule with an eight-event fallback;
- make only allowlisted `http` and `https` evidence references clickable;
- reject Host headers outside localhost, IPv4/IPv6 loopback, and the explicit test host;
- bound Timeline history with transparent older/newer navigation and total counts;
- describe the automated result as briefing retrieval, not agent understanding;
- keep all judge data synthetic and exclude private names, paths, histories, credentials, and data;
- release the public competition repository under the Apache License 2.0, restoring the blueprint's
  documented licensing decision.

## Evidence boundary

The automated judge demo proves that a new store instance can retrieve the same deterministic
briefing from synchronized events. It does not prove comprehension or successful task execution.
A prior manual cold-context evaluation remains separate evidence; it is not represented as an
automated result in this repository.

The Devpost `/feedback` Codex Session ID is submission-form evidence and must be collected from this
primary thread before the deadline. It is intentionally not fabricated or stored here.
