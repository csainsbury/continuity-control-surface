# Submission checklist

Control Surface is entered in the **Developer Tools** category.

## Judge path

From a clean checkout with Python 3.12+ and uv installed:

```bash
uv sync --all-groups
uv run pytest
uv run surface judge-demo
```

Run the exact `Next command:` printed by the demo and open <http://127.0.0.1:8000>. Use the three
projects to verify the `NEEDS HUMAN`, `BLOCKED`, and `READY` projection labels. Open Overview,
Recent, Decisions, Forward, Timeline, and Agent Brief to inspect the deterministic history from
human orientation through the complete agent-facing artifact.

Reference captures are stored in `artifacts/screenshots/control-surface-desktop.png` and
`artifacts/screenshots/control-surface-narrow.png`.

## Required submission actions

- [ ] Publish the repository under the owner-approved Apache License 2.0.
- [ ] Follow `PUBLICATION.md` to export a sanitized tree with one clean public commit.
- [ ] Scan the complete public git history for private names, paths, credentials, and data.
- [ ] Verify installation from a fresh public checkout.
- [ ] Keep the working project available to judges through August 5, 2026.
- [ ] Run `/feedback` in the primary Codex thread and enter that Session ID in Devpost.
- [ ] Complete the Devpost text description in English.
- [ ] Upload a public YouTube demonstration with audio that is shorter than three minutes.
- [ ] Use only original or properly licensed visual and audio material.

If the public repository route changes, share the private repository with both addresses required
by the [official rules](https://openai.devpost.com/rules) before submission.

## Video outline

Do not record until the clean public checkout exists. A completed N=1 result is optional evidence,
not a prerequisite; never imply that the preregistered evaluation has run when it has not.

1. **0:00-0:20 - Pain:** multiple projects and terminals; "Context switching is an orientation
   problem."
2. **0:20-0:55 - Payoff:** real dogfood portfolio; identify where attention is needed; recover
   purpose, milestone, state, and next action.
3. **0:55-1:25 - Memory with reasons:** accepted decision rationale, rejected alternative, failed
   attempt, and retry condition.
4. **1:25-1:50 - Capture:** Codex records a handoff through `surface record-handoff`; no JSON
   appears.
5. **1:50-2:25 - Trust:** the judge demo compresses offline capture, lost acknowledgement,
   duplicate replay, and deterministic retrieval while showing honest uncertainty.
6. **2:25-3:00 - Evidence and close:** show the deterministic judge result and, only if completed,
   the measured N=1 result. Otherwise label the N=1 protocol as preregistered future evidence, then
   close with "Control Surface - never lose the thread."
