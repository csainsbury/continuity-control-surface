# Security policy

Report suspected vulnerabilities privately to the repository owner rather than opening a public
issue containing credentials, personal information, or private project data.

## Supported boundary

- application servers bind to loopback in both CLIs;
- the central event API requires `SURFACE_API_TOKEN` or the compatible `PCCP_API_TOKEN` name;
- event bodies are bounded and checked for common credential patterns before persistence;
- canonical and local event-content rows are immutable through database triggers;
- projected values are HTML-escaped before the read-only portfolio renders them;
- the portfolio defines a restrictive Content Security Policy and exposes no mutation route;
- no telemetry, transcript capture, model API, or evidence-content upload exists.

These measures are not a substitute for TLS, private-network controls, operating-system file
permissions, backup security, token lifecycle management, or comprehensive data-loss prevention.
Non-loopback deployment is unsupported.
