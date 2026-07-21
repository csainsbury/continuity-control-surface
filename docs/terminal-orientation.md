# Local terminal orientation

## Competition boundary

Control Surface has two deliberately separate planes:

- the **continuity plane** is the existing immutable event ledger and deterministic project
  projection;
- the **operations plane** is one local mutable SQLite presence store for terminal orientation.

Presence is operational state, never canonical project truth. Heartbeats, explicit modes, close
markers, labels, and native terminal locators do not enter `EventStore`, `LocalQueue`, project projections,
fingerprints, portfolio attention, or event schemas.

The reporter remains local to each enrolled host. An owner-triggered SSH snapshot pull can copy only
the sanitized presence allowlist into the Mac controller cache. There is no automatic process or
agent discovery, waiting inference, background service, remote command execution, tmux integration,
browser PTY, arbitrary stored command, Zellij pane focus, or definitive missing-handoff claim.

## Identity and cardinality

`surface_incarnation_id` is the only terminal-surface lifetime identity. It is a random `srf_*`
value scoped to one local enrolled-host incarnation and is never derived from a PID, TTY, process,
label, or multiplexer name.

A project work session is the immutable tuple `(workspace_id, project_id, session_id)`. An existing
`session_id` cannot be reassigned to another workspace/project in the local presence store. One
project may have any number of simultaneous work sessions and surfaces. Several surfaces may share
one work-session tuple, and several distinct pane-level surfaces may share one Zellij container
locator without being deduplicated.

Optional labels such as `Claude A`, `Claude B`, `GPT A`, and `GPT B` are bounded, local-only display
data. Explicit harness/model values are preserved without inspecting processes.

## Independent dimensions

Every outward-facing surface row keeps these dimensions separate:

| Dimension | Values in this phase |
| --- | --- |
| Host reachability | `local`, `remote_cached` |
| Host trust | `local`, `ssh_config` |
| Observation | `observed`, `stale`, `explicitly_closed`, `unknown` |
| Explicit mode | `waiting_human`, `waiting_tool`, `prompt_ready`, `working`, `idle`, `unknown` |
| Mode provenance | `reported_by`, `report_source`, `reported_at` |
| Continuity | `handoff_confirmed`, `handoff_at_risk`, `handoff_unknown`, `not_applicable` |
| Navigation | `navigable`, `observe_only`, `unsupported` |

`remote_cached` means only that a prior explicit SSH pull succeeded. It does not assert current host
reachability. Silence and age never produce `waiting_human`. A stale timeout is not a death or close signal.
Explicit close is a retained tombstone. Generic shells are `observe_only`.

## Local database

`PresenceStore` creates and marks one dedicated owner-only parent directory (`0700`) and secures the
database/SQLite sidecars (`0600`, where supported). It never chmods an arbitrary pre-existing
repository, home, or temporary directory. An unmarked existing parent is accepted only when it is
already owner-only and contains no unrelated files; unsafe placement is rejected. It owns these
tables:

```text
host_identity
  singleton PK, enrolled_host_id, host_incarnation_id, host_alias, created_at

work_session_bindings
  session_id PK, workspace_id, project_id, created_at, objective (owner-local)

terminal_surfaces
  surface_incarnation_id PK
  enrolled_host_id, host_incarnation_id
  workspace_id, project_id, session_id
  host_id, actor_id, adapter, adapter_version, harness, model
  local_label
  first_observed_at, last_observed_at, lease_seconds
  reported_mode, reported_by, report_source, reported_at
  closed_at

zellij_locators_local
  surface_incarnation_id PK/FK, native_session_name

iterm2_locators_local
  surface_incarnation_id PK/FK, native_session_id

remote_hosts_local
  remote_alias PK, owner-local SSH target/path/command, pinned host identity, pull time

remote_surface_cache_local
  remote_alias/surface_incarnation_id PK, sanitized snapshot, pull time

remote_surface_bindings_local
  remote_alias/surface_incarnation_id PK, owner-local iTerm2 session ID and label
```

Current rows update in place; there is no heartbeat history. Heartbeat and mode use atomic
conditional updates that cannot cross an explicit-close tombstone, and close is one conditional
update. Registration replay for the same
incarnation and attributes is idempotent and does not refresh its observation. Omission never
synthesizes closure. Explicit close cannot be reopened. Closed and stale rows remain until bounded
garbage collection.

## CLI

Start a work session and explicitly update the parent shell:

```bash
eval "$(surface session start \
  --presence-db .control-surface-runtime/presence/presence.sqlite \
  --relay-db .control-surface-runtime/relay.sqlite \
  --workspace-id WORKSPACE_ID \
  --project-id PROJECT_ID \
  --host-id HOST_ID \
  --actor-id ACTOR_ID \
  --adapter generic \
  --label "GPT A" \
  --objective "Review the bounded release decision" \
  --format shell)"
```

The shell output contains the complete existing capture context plus
`CONTROL_SURFACE_PRESENCE_DB`, `CONTROL_SURFACE_SURFACE_ID`,
`CONTROL_SURFACE_TERMINAL_ADAPTER`, `CONTROL_SURFACE_TERMINAL_LABEL`, and
`CONTROL_SURFACE_TERMINAL_LEASE_SECONDS`. Flags override equivalent `CONTROL_SURFACE_*` values. The
command cannot mutate a parent shell without explicit `eval`.

Enable lifecycle hooks explicitly in each zsh that should report presence:

```bash
eval "$(surface terminal zsh-init)"
```

The emitted integration uses `add-zsh-hook` idempotently for `precmd`, `chpwd`, and `zshexit`, while
preserving existing hooks. `precmd` registers, heartbeats, and starts one fixed session-scoped
heartbeat loop; `chpwd` reuses only the explicit project/session environment without inspecting the
directory; and `zshexit` stops the loop before recording explicit close. A racing heartbeat cannot
reopen the close tombstone. A dead stored heartbeat PID is cleared before exactly one replacement
loop starts. The loop is bound to the explicitly supplied owner-shell PID and exits when that direct
parent relationship disappears. It calls only `terminal heartbeat` for the already-known store and
surface ID. It never installs `preexec`, a daemon, or process discovery and never reads commands,
output, history, prompt text, arbitrary environment, or the working directory. It does not infer a
mode. Existing agent TUIs must be restarted through this prospective workflow.

Manual lifecycle commands are:

```bash
surface terminal register --adapter iterm2-current --label "GPT A"
surface terminal list --central-db central.sqlite
surface terminal show "$CONTROL_SURFACE_SURFACE_ID" --central-db central.sqlite
surface terminal open "$CONTROL_SURFACE_SURFACE_ID"
surface terminal heartbeat "$CONTROL_SURFACE_SURFACE_ID"
surface terminal heartbeat-loop "$CONTROL_SURFACE_SURFACE_ID" --interval-seconds 60 --owner-pid "$$"
surface terminal mode "$CONTROL_SURFACE_SURFACE_ID" waiting_human --report-source user
surface terminal close "$CONTROL_SURFACE_SURFACE_ID"
surface session status
```

Lifecycle commands mutate only the local presence database and never imply synchronization.
`terminal open` performs only a supported action derived from the registered adapter; currently
that means validated Zellij session attach. iTerm2 and generic surfaces reject the command as
observe-only. No command or argv is accepted from the user or stored in outward presence.

## Continuity join

The application read model scans one available immutable ledger snapshot and filters on exact
`(workspace_id, project_id, session_id)` equality. It reports:

- an exact matching handoff as `handoff_confirmed`;
- stale or explicitly closed presence without an exact handoff as `handoff_at_risk`, explicitly
  noting incomplete coverage;
- observed presence without an exact handoff as `handoff_unknown`;
- conflicting operational session ownership as a visible conflict rather than selecting a row.

The join exposes bounded semantic event types/count, first/latest recorded display time, latest
handoff objective/recommendations, and existing recorded actor/harness/host metadata. Events without
session IDs remain ordinary history. A reused `session_id` in another workspace/project never
cross-joins. Coverage is labelled **available-ledger coverage**, never complete lifecycle or liveness
coverage. `handoff_missing` is not implemented.

## Zellij-current

The adapter reads only the explicit current-session variables `ZELLIJ` and
`ZELLIJ_SESSION_NAME`, probes `zellij --version` through a byte-capped reader, and verifies the exact
validated session name in byte-capped machine-oriented output. A child that times out or exceeds the
limit is terminated. It never uses `shell=True`, fuzzy fallback, pane discovery, or stored arbitrary
commands.

When validated, the capability is `navigable` and the UI may preview the structured argv equivalent
of `zellij attach SESSION`. Several registered surfaces may intentionally share that preview.

> Session-level navigation; may enter the Zellij container rather than the exact pane.

Absent evidence, unsupported versions, probe failure, or a disappeared current session degrade to
generic `observe_only` without failing registration. `surface terminal open` and Enter in the TUI
execute the fixed structured argv `zellij attach SESSION`; `shell=True` is never used.

## iTerm2-current

The iTerm2 adapter reads only explicit `TERM_PROGRAM`, `TERM_PROGRAM_VERSION`, and
`ITERM_SESSION_ID` values supplied to the shell by iTerm2. It does not inspect processes, window
titles, commands, output, or other environment values. The bounded session identifier is stored
owner-locally. iTerm2 session identity is validated; exact visible reveal is unavailable —
observe-only. The browser and TUI therefore render no iTerm2 navigation control. Malformed identity
evidence is rejected, and native identifiers remain absent from outward snapshots and HTML.

## Execution view

Enable the local Execution route explicitly:

```bash
surface serve --central-db central.sqlite \
  --presence-db .control-surface-runtime/presence/presence.sqlite
```

Open <http://127.0.0.1:8000/execution>. Without `--presence-db`, `/execution` is absent and the
existing portfolio and six Project Explorer views retain their prior output and attention order.
The route preserves loopback Host validation, CSP, no-store headers, escaping, and canonical-state
mutation rejection. Production iTerm2 rows expose no POST action. Local rows use
`local/<surface_incarnation_id>` and cached rows use
`remote/<remote_alias>/<surface_incarnation_id>` as application-only identities, preventing a bare
surface-ID collision from selecting another source. The ephemeral nonce is rendered only in hidden
local reveal fields and is never persisted or included in outward presence. Rows use deterministic
attention order: explicit `waiting_human`, stale/closed `handoff_at_risk`, `prompt_ready`, other
stale/unknown, `idle`, `working`/`waiting_tool`, then closed rows with confirmed/unknown continuity,
followed by project, label, and source-qualified identity.
Summary counts and query-parameter filters cover project, harness, model, mode, observation, and
continuity. Manual refresh and an optional bounded no-JavaScript refresh interval are available.
Each row resolves terminal objective only from the owner-local session binding, then the latest
exact-session semantic handoff; task, milestone, attempt, finding, decision, and project objectives
are never treated as the terminal's current objective. The collapsed row leads with mode, label,
project, harness/model, observed time, actionable question or continuity risk, and navigation.
Project purpose/milestone, next actions, all six history links, and forensic provenance are
collapsed. Filters are hidden until explicitly shown, and manual refresh only rereads local state.

The terminal-native queue uses the same deterministic ordering and context:

```bash
surface execution --central-db central.sqlite \
  --presence-db .control-surface-runtime/presence/presence.sqlite
```

Use arrows or `j`/`k` to move, `/` to filter, `r` to reread local cache, and Enter or `o` to run a
supported Zellij action for the selected surface. `--format text` provides a non-interactive
snapshot. Generic and iTerm2 surfaces remain visibly view-only. Use `--pull-remote` to perform one explicit pull of every
enrolled host before rendering; ordinary TUI and browser refreshes do not execute network requests.
The TUI preserves selection by the same source-qualified row key, including local/remote surface-ID
collisions.

Explicitly closed tombstones are always view-only in the web view, TUI, text output, and
`surface terminal open`. Their last reported mode remains visible only as provenance, for example
`CLOSED` with `LAST MODE WORKING`. A closed handoff-at-risk row retains attention priority; a closed
handoff-confirmed row sorts below active work. Stale Zellij bindings remain explicitly actionable
because age is not proof of closure; stale iTerm2 bindings remain observe-only.

## Explicit SSH snapshot pull

The controller accepts an SSH **config alias**, not an arbitrary command. Enrollment validates a
bounded target, absolute remote presence path, and fixed `surface` executable name. Pull executes a
structured argv equivalent to:

```text
ssh [fixed safety options] -- SSH_CONFIG_ALIAS surface terminal list \
  --presence-db /ABSOLUTE/REMOTE/PRESENCE.sqlite --format json
```

The local process uses a structured argv without `shell=True`. Because OpenSSH transmits a remote
command through the configured remote shell, every variable token is restricted to an allowlist
that excludes shell syntax. Batch mode, strict host-key checking, disabled forwarding, no TTY, an
eight-second timeout, a 512 KiB stdout limit, an 8 KiB diagnostic limit, and a 512-surface limit are
enforced. Malformed or non-allowlisted output cannot replace the last valid cache. The first non-empty
pull pins the enrolled operational host identity; a changed identity requires a deliberate new
enrollment rather than silent acceptance.

```bash
export CONTROL_SURFACE_PRESENCE_DB=.control-surface-runtime/presence/presence.sqlite
surface remote enroll lab-linux \
  --ssh-target lab-linux \
  --remote-presence-db /var/lib/control-surface/presence.sqlite
surface remote pull lab-linux
surface remote list
```

From the Mac iTerm2 session that owns an SSH connection to a listed surface:

```bash
surface remote bind lab-linux SURFACE_ID --label "GPT A"
```

The binding stores the local iTerm2 session ID and optional label only in the owner-protected
controller database. It is an explicit identity association for observation, not a visible reveal
capability. Multiple remote Zellij panes remain distinct surfaces even if they share a container,
but Control Surface does not claim exact pane focus inside the remote container. A mistaken
association remains unchanged unless the operator runs `surface remote bind ... --replace` from the
intended iTerm2 session.

## Four-surface dogfood demonstration

The local Build Week navigation demonstration uses the publishable `control-surface-submission`
project with four independently registered surfaces: `Claude A`, `Claude B`, `GPT iTerm`, and
`GPT Zellij`. Each has a distinct `surface_incarnation_id` and `session_id`. `GPT iTerm` explicitly
reports waiting for human input, `Claude B` is prompt-ready, `GPT Zellij` is working, and
`Claude A` has a one-second lease to demonstrate stale/at-risk presence. The waiting iTerm2 row
sorts first and exposes the current project decision, observe-only limitation, and all six Project
Explorer links. The Zellij row retains a separate identity and an executable container attach.

The live macOS run registered iTerm2 3.6.10 and Zellij 0.44.1 from explicit current-session evidence.
Owner-visible probing did not establish reliable exact iTerm2 reveal, so that adapter is now
observe-only. Zellij attached to the named local container before a manual detach returned to
Control Surface. This remains container-level Zellij navigation and does not claim exact pane focus.

## Privacy inventory

The sanitized outward presence object contains only:

```text
surface_incarnation_id, enrolled_host_id, host_incarnation_id, host_alias,
workspace_id, project_id, session_id, host_id, actor_id,
adapter, adapter_version, harness, model,
host_reachability, host_trust,
observation_state, observed_at,
reported_mode, reported_by, report_source, reported_at,
continuity_state, continuity_reason,
navigation_capability, navigation_limitation
```

It excludes local labels, native Zellij/iTerm2 locators, SSH targets, remote database paths, attach previews, commands/argv, terminal content,
stdin/stdout/stderr, scrollback, history, prompts/titles, arbitrary environment, CWD/full paths,
usernames, raw hostnames/addresses, SSH material, process command lines, and raw diagnostics. Local
labels and native locators remain only in the owner-protected local store and escaped local UI.

## Later gates

Separate human checkpoints are still required before adding remote execution, automatic polling,
tmux, Zellij pane-level focus, or browser terminal operation. Each gate
needs its own privacy, identity, transport, failure, and compatibility review.
