# Agent workflow

At session start, retrieve the current deterministic briefing before changing code:

```bash
surface brief "$CONTROL_SURFACE_PROJECT_ID" --central-db "$CONTROL_SURFACE_CENTRAL_DB"
```

When the local terminal-orientation plane is configured, start or inspect an explicit work-session
binding without assuming the child process can update its parent shell:

```bash
eval "$(surface session start --format shell ...)"
# Choose explicitly for the current shell: generic, iterm2-current, or zellij-current.
surface terminal register --adapter "$CONTROL_SURFACE_TERMINAL_ADAPTER" --label "SESSION LABEL"
eval "$(surface terminal zsh-init)"
surface session status
```

Pass a bounded `--objective` to `session start`; this owner-local objective is not a canonical event
or outward SSH field. Registration is explicit and never discovered from processes. The opt-in zsh
integration starts one session-scoped heartbeat loop for long-running child TUIs. Do not record
commands, output, history, arbitrary environment, CWD, process data, raw host data, or
inferred waiting state. A user-marked mode must use `surface terminal mode` with user provenance.
Use `surface execution` for the keyboard attention queue; Enter runs only a validated local Zellij
container attach. iTerm2 identities and owner-bound iTerm2 SSH sessions are observe-only. Pull
enrolled remote presence explicitly with `surface remote pull --all`; never describe cached remote
observation as current liveness.

When terminal orientation is configured, report lifecycle modes explicitly:

```bash
surface terminal mode "$CONTROL_SURFACE_SURFACE_ID" working --report-source adapter
# Immediately before asking the human for input:
surface terminal mode "$CONTROL_SURFACE_SURFACE_ID" waiting_human --report-source adapter
```

At completion, record the semantic handoff first, then explicitly close the surface. The optional
`surface terminal zsh-init` integration handles registration, a single session-scoped heartbeat,
and orderly shell exit but does not infer these modes. Never describe a reported mode as automatic
detection. Existing agent TUIs are not adopted; restart them through this explicit workflow.

During work, record durable findings and failed or inconclusive attempts through the semantic CLI.
At the end of work, record a handoff. The commands build and validate the existing event drafts and
capture them durably in the local queue; no hand-authored JSON is part of the normal workflow:

```bash
surface record-finding --statement "..." --epistemic-status tested --implication "..."
surface record-attempt --objective "..." --method "..." --result "..." \
  --outcome failed --failure-reason "..." --retry-when "..."
surface record-handoff --objective "..." --completed "..." --next-action "..."
surface terminal close "$CONTROL_SURFACE_SURFACE_ID"
surface sync-once --relay-db "$CONTROL_SURFACE_RELAY_DB" --central-db "$CONTROL_SURFACE_CENTRAL_DB"
```

Configure capture with `CONTROL_SURFACE_RELAY_DB`, `CONTROL_SURFACE_WORKSPACE_ID`,
`CONTROL_SURFACE_PROJECT_ID`, `CONTROL_SURFACE_SESSION_ID`, `CONTROL_SURFACE_HOST_ID`, and
`CONTROL_SURFACE_ACTOR_ID`. Never put credentials, private project names, private paths, source
histories, or private data in captured values. Do not change `src/pccp/**`, `schemas/**`, or event
contracts for Control Surface work.
