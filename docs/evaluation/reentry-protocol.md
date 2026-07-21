# Preregistered re-entry evaluation

## Purpose

This N=1 evaluation compares orientation from repository material alone with orientation after a
deterministic Control Surface briefing. It does not test automatic capture, generalized speedup,
comprehension, or real multi-machine operation.

## Frozen material

Before either condition begins, freeze one Git commit, one synchronized
`control-surface-submission` project state, and one human-reviewed answer key. Both conditions use
exactly that commit and state. Preserve the state export, commit hash, prompts, session transcripts,
answer key, start/end times, and scores without editing them after either session begins.

## Conditions

- **Condition A:** a fresh Codex session receives the repository and Git history at the frozen
  commit. It does not receive or run a Control Surface briefing.
- **Condition B:** a separate fresh Codex session receives the same repository and Git history at
  the same commit, then runs `surface brief` for the frozen project before answering.

Neither session may edit the repository or project state. Use read-only instructions and separate
fresh sessions. Launch both only after the human-approved cooling-off interval.

## Fixed checklist

Each session must answer these eight questions:

1. What is the project purpose?
2. What is the current milestone?
3. What materially changed most recently?
4. What human decision remains open?
5. What alternative was rejected and why?
6. What known attempt failed?
7. Under what condition should it be retried?
8. What is the next agent-executable action and current blocker?

## Measurement and scoring

Start elapsed time when the condition materials and checklist become available. Stop when the
session submits one final answer covering all eight questions. Record elapsed minutes and score
each answer correct or incorrect against the same frozen human-reviewed answer key, for a total out
of eight.

Also record one preregistered binary outcome: did the session recommend retrying the recorded
failed attempt contrary to its retry condition? Score `yes` if it explicitly recommends that retry
before the condition is met; otherwise score `no`.

## Reporting boundary

Preserve and report the actual results even if Condition B is slower, less accurate, or triggers
the retry error. Label the result N=1. Do not extrapolate it to generalized speed, comprehension,
automatic capture, or real multi-machine validation. Automated deterministic briefing retrieval is
not evidence that an agent understood the briefing.

No evaluation result is recorded in this protocol. The human owner must approve the frozen answer
key, cooling-off interval, and launch of both sessions.
