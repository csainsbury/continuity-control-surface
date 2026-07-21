# Control Surface

Control Surface is a local-first continuity explorer for agent-driven projects. It turns an
append-only event ledger into a deterministic multi-project portfolio and a structured orientation
layer for returning humans and agents. **Never lose the thread.**

The public product is `surface`. The established `pccp` Python package and CLI remain available as
compatibility interfaces for the underlying ledger.

## Judge quick start

Requirements: Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --all-groups
uv run surface judge-demo
```

The command creates one clearly disclosed fictional demo workspace using synthetic events. It
captures events offline on two logical hosts, simulates a lost central acknowledgement, replays the
pending events safely, synchronizes the second logical host, retrieves a briefing through a fresh
store instance, and prints one exact follow-up command using relative paths. Run that command, then
open <http://127.0.0.1:8000>.

The generated portfolio contains:

- **Release Relay** shows `NEEDS HUMAN` and `READY`.
- **Schema Harbor** shows `BLOCKED`.
- **Briefing Forge** shows `READY`.

These badges are direct labels over existing deterministic projections. They do not use scores,
ranking, inference, or new event semantics.

## Project Explorer

The portfolio rail answers where attention is required and why. Selecting a project opens a
server-rendered explorer with six keyboard-accessible views:

- **Overview** follows purpose, current milestone, present state, and next action. It also exposes
  accepted direction, tasks, attention, and explicit freshness and coverage limits.
- **Recent** uses one exact rule: with at least two handoffs, show events strictly after the
  penultimate handoff through the latest handoff plus subsequent events; otherwise show the latest
  eight canonical events. Both paths use deterministic display order.
- **Decisions** separates human judgement, accepted direction, and proposals, with rationale,
  tradeoffs, rejected alternatives, acceptance basis, actor, evidence, and trace links.
- **Forward** separates human actions, agent-ready work, system-ready work, blockers, unresolved
  questions, and recommended next actions. Task references use readable titles with IDs retained as
  secondary trace detail.
- **Timeline** provides semantic event labels, expandable detail, evidence, and internal references.
  It shows at most 25 events per page with total count and explicit older/newer navigation. Its
  deterministic display order is for exploration: cross-host timestamps do not establish causality.
- **Agent Brief** retains the complete deterministic text briefing as a secondary artifact for
  session start, export, and forensic comparison.

## Product behavior

- local event capture remains durable while central storage is unavailable;
- central ingestion is immutable and duplicate-safe;
- projection and text briefing are deterministic for a fixed event set;
- one loopback FastAPI application presents the portfolio, Project Explorer, and optional Execution view;
- each request loads the immutable event store once and groups project history from that snapshot;
- every projected value inserted into HTML is escaped, and only `http` and `https` evidence URLs
  become external links;
- `surface` retains the administrative commands exposed by `pccp`;
- the web server binds to loopback and rejects non-loopback Host headers;
- project, event, and presence state remain read-only; the optional Execution view renders only
  validated local Zellij attach actions. iTerm2 surfaces are identity-validated observe-only.

## Local terminal orientation

An opt-in operations plane can show where project work is manually registered without changing
canonical history or portfolio attention:

```bash
eval "$(surface session start \
  --presence-db .control-surface-runtime/presence/presence.sqlite \
  --relay-db relay.sqlite \
  --workspace-id WORKSPACE_ID \
  --project-id PROJECT_ID \
  --host-id HOST_ID \
  --actor-id ACTOR_ID \
  --adapter iterm2-current \
  --label "GPT A" \
  --format shell)"

eval "$(surface terminal zsh-init)"
surface terminal mode "$CONTROL_SURFACE_SURFACE_ID" waiting_human --report-source user
surface terminal list --central-db central.sqlite
surface execution --central-db central.sqlite
surface serve --central-db central.sqlite \
  --presence-db .control-surface-runtime/presence/presence.sqlite
```

Open <http://127.0.0.1:8000/execution>. Every `surface_incarnation_id` remains a distinct row, so
one project may show several concurrent Claude/Codex sessions and multiple pane-level rows may share
one container-level Zellij action. The attention-first queue sorts explicit human waits first and
supports project, harness, model, mode, presence, and continuity filters. `surface execution` is a
keyboard TUI: use arrows or `j`/`k`, then Enter to run a supported action. iTerm2 session identity
is validated; exact visible reveal is unavailable — observe-only. Validated Zellij evidence runs a
structured session-level attach and may enter the container rather than the exact pane. Closed
surfaces and generic shells remain view-only; stale Zellij navigation is explicitly labelled.

For an explicitly configured headless Linux host, enroll an SSH config alias and pull its sanitized
presence snapshot before opening the queue:

```bash
export CONTROL_SURFACE_PRESENCE_DB=.control-surface-runtime/presence/presence.sqlite
surface remote enroll lab-linux \
  --ssh-target lab-linux \
  --remote-presence-db /var/lib/control-surface/presence.sqlite
surface remote pull lab-linux
surface remote bind lab-linux SURFACE_ID --label "Claude A"
surface execution --central-db central.sqlite --pull-remote
```

`remote bind` is run inside the owning Mac iTerm2 SSH session. It records a validated owner-local
identity association for observation; it does not enable visible reveal. Focus inside a shared
remote Zellij container remains operator-managed. Page refresh never executes SSH, and cached
remote observation is not represented as live reachability. Correct an existing owner-local
association deliberately with `remote bind ... --replace`.

The optional zsh integration uses `add-zsh-hook` for `precmd`, `chpwd`, and `zshexit`. It registers,
heartbeats, and explicitly closes from configured `CONTROL_SURFACE_*` values only; it never installs
`preexec` or captures commands, output, history, prompts, arbitrary environment, or full paths.
Waiting modes remain explicit reports. This slice has no auto-discovery, remote execution, browser
PTY, terminal-content access, or definitive missing-handoff inference. See
[local terminal orientation](docs/terminal-orientation.md) for the schema, privacy inventory, join
rules, and post-competition gates.

The automated demo establishes **deterministic fresh-context briefing retrieval**. It does not
claim that an agent read, interpreted, or understood the briefing. A prior manual cold-context
evaluation remains separate evidence and is not counted as an automated acceptance test.

## Semantic capture

The normal workflow records useful context locally and synchronizes it explicitly later:

```bash
surface record-finding \
  --statement "The clean archive omitted an untracked Explorer module." \
  --epistemic-status tested \
  --implication "Commit the complete checkpoint before export." \
  --requires-follow-up

surface record-attempt \
  --objective "Export before checkpointing" \
  --method "Run git archive HEAD" \
  --result "The untracked Project Explorer was absent" \
  --outcome failed \
  --failure-reason "git archive includes committed files only" \
  --retry-when "The reviewed checkpoint is committed"

surface record-handoff \
  --objective "Prepare measured re-entry" \
  --completed "Implemented ergonomic semantic capture" \
  --unresolved-question "What does the preregistered trial show?" \
  --next-action "Run the fixed evaluation" \
  --human-review-required

surface sync-once --relay-db relay.sqlite --central-db central.sqlite
surface brief PROJECT_ID --central-db central.sqlite
surface serve --central-db central.sqlite
```

Each record command accepts explicit context flags or equivalent environment defaults. Flags take
precedence.

| Flag | Environment variable | Required |
| --- | --- | --- |
| `--relay-db` | `CONTROL_SURFACE_RELAY_DB` | yes |
| `--workspace-id` | `CONTROL_SURFACE_WORKSPACE_ID` | yes |
| `--project-id` | `CONTROL_SURFACE_PROJECT_ID` | yes |
| `--session-id` | `CONTROL_SURFACE_SESSION_ID` | yes |
| `--host-id` | `CONTROL_SURFACE_HOST_ID` | yes |
| `--actor-id` | `CONTROL_SURFACE_ACTOR_ID` | yes |
| `--actor-type` | `CONTROL_SURFACE_ACTOR_TYPE` | defaults to `agent` |
| `--harness` | `CONTROL_SURFACE_HARNESS` | defaults to `codex` |
| `--model` | `CONTROL_SURFACE_MODEL` | defaults to `gpt-5.6-sol` |
| `--confidence` | `CONTROL_SURFACE_CONFIDENCE` | defaults to `asserted` |
| `--occurred-at` | `CONTROL_SURFACE_OCCURRED_AT` | current UTC time |
| `--idempotency-key` | `CONTROL_SURFACE_IDEMPOTENCY_KEY` | generated |

Use repeatable `--evidence TYPE LOCATION DESCRIPTION` groups to attach references without loading
their content. Durable local capture does not imply synchronization; run `surface sync-once`
explicitly when a central store is available. `surface enqueue` remains available for compatibility
and administrative use.

Authenticated relay and central HTTP commands accept `SURFACE_API_TOKEN`; the existing
`PCCP_API_TOKEN` name remains supported for compatibility.

## Versioning

Control Surface application release `0.3.0` and schema bundle `0.2.0` are distinct versions. The
application version describes the distributable CLI and Explorer; the schema bundle version
describes the published event validation contracts retained under `schemas/`.

## Supported platforms

- Python 3.12+
- macOS and Linux
- loopback web access through a modern browser

Windows has not been verified for this submission. No external service, model call, private
network, or proprietary hardware is required for the judge demo.

## Architecture boundary

`src/control_surface` is a public application layer over `src/pccp`. The Build Week work does not
rename or modify the `pccp` package, event schemas, or event contracts. It does not add MCP,
PostgreSQL, background services, or attention scoring.

See [the data contract](docs/data-contract.md) and [vertical-slice boundary](docs/vertical-slice.md)
for the ledger semantics and deliberate deferrals.

## Built with Codex and GPT-5.6

The repository owner confirmed that the primary July 18 implementation thread used Codex with
GPT-5.6 (SOL). Codex inspected the repository and history, verified the baseline, implemented the
public CLI and Project Explorer layer, built a deterministic judge demonstration over the existing
engine, wrote focused security and behavior tests, and prepared the submission documentation.

The human owner made the controlling product decisions: freeze the internal package and schemas,
use projection-only attention badges, keep canonical state read-only, keep retrieval claims
narrow, prohibit private submission data, and publish the repository under Apache-2.0.

[BUILD_WEEK.md](BUILD_WEEK.md) separates the dated baseline from this thread's contributions and
records the verification evidence. [SUBMISSION.md](SUBMISSION.md) contains the judge and submission
checklist.

## License

The repository owner explicitly selected the Apache License 2.0 for the public submission. See
[LICENSE](LICENSE).
