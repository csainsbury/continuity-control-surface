# ADR-001: Corrected standalone prototype contract

Status: accepted for prototype

The uploaded manifesto remains the design charter, but implementation begins with a corrected narrow contract:

- adapters submit drafts; relays create canonical envelopes;
- six event types are required for the stated slice;
- event rows are immutable while delivery metadata is separate;
- idempotency is scoped and hash-checked;
- projection contains no implicit current time;
- explicit references, not clocks, drive correction semantics;
- privacy rejection precedes local persistence;
- the implementation is one independent Python distribution.

This ADR does not declare the manifesto's Gate 0 passed and does not authorise deployment or integration with existing private tracking.
