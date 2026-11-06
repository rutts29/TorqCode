# Tool use in past sessions on this machine

Question: do benchmark agents edit and search through the shell because of our harness, or is that how the agent harness works anyway?


| | |
|---|---|
| Sessions counted | 26 |
| Bash share of all tool calls | 60.0% (5,298 of 8,828) |
| Bash share per session, p10 / median / p90 | 49% / 63% / 92% |
| Edit + Write share per session, p10 / median / p90 | 1% / 5% / 12% |
| Read share per session, p10 / median / p90 | 0% / 4% / 29% |
| Sessions that used Grep or Glob at all | 0 of 26 |
| Sessions with zero Edit or Write calls | 2 of 26 |

Reading: in normal use on this machine, Claude Code does most of its work through the shell, never uses separate Grep or Glob tools, and makes a small share of its edits through Edit or Write. The benchmark agents' shell-heavy behaviour matches this. It is how the harness works, not something the benchmark container causes.

Limits: one machine, one user, sessions of mixed kinds (coding, research, document work), counted by tool call and not by lines edited. Codex sessions on this machine are too few and too small to count (24 files, 15 tool calls found, all shell `exec`).

Consequence for fleet (already decided in `docs/benchmark/plan.md`): the guarantee is isolation plus the lease check at landing, which does not depend on which tool an agent edits with. Benchmark agents run with the harness's default tool set and full access inside the sandbox, the same in every setup.
