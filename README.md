# fleet

A coordination core for fleets of coding agents on one git repo. It provides intent leases enforced at landing, a single verified landing lane, an append-only event log, and shared context over MCP. It is benchmarked against GitHub-style workflows.

Status: design complete (v0.2), and the build has not started. The design is in [`DESIGN-BRIEF.md`](DESIGN-BRIEF.md), and the handover for agents is in [`CLAUDE.md`](CLAUDE.md).

Core in Go; verifier checker and benchmark harness in Python. Apache-2.0.
