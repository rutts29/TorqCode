# Benchmark plan (decided 2026-11-06)

This is the record of the maintainer's benchmark brief of 2026-11-06. It replaces the Rich-only task plan in `DESIGN-BRIEF.md` §5 and every earlier task or repo instruction. Supporting documents: `reviews/benchmark-contamination.md` (why tasks must be novel), `research/benchmark-repos-v3.md` (how the repos were chosen), `reviews/benchmark-repos-v3-review.md` (exact verifier commands per repo and checked candidate issues).

## Repos and workloads

| Workload | Repo | Role |
|---|---|---|
| `bench/workloads/fastmcp` | PrefectHQ/fastmcp, main after v4.1.4 (package at `fastmcp_slim/fastmcp`) | Measured |
| `bench/workloads/dspy` | stanfordnlp/dspy, main after 2026-10-28 (#10719) | Measured |
| `bench/workloads/langchain_v1` | langchain-ai/langchain at `libs/langchain_v1` | Measured |
| `bench/tasks` | Rich, 8 light reverse-PR tasks | Fast smoke workload only |
| `bench/tasks-heavy` | Rich, 8 headline features cut out | Calibration and positive control for the memorisation probe; never measured |

Fallbacks: modelcontextprotocol/python-sdk for the MCP slot only; `libs/core` for the LangChain slot only. Each pin records its SHA and that upstream CI was green.

## Verifier per repo

Commands exactly as in `reviews/benchmark-repos-v3-review.md`, "Verifier scope per repo". No egress (dspy needs loopback for its fake OpenAI server). `uv` lock and wheel cache per repo, `uv` on PATH. No provider keys, no `LANGSMITH_*`/`LANGCHAIN_*` variables. `TZ=UTC`, `LANG=C.UTF-8`, fixed `PYTHONHASHSEED`, isolated `HOME`.

Two decisions taken on 2026-11-07 after the gates, recorded as departures from the review's commands: fastmcp's verifier runs with `--timeout=30` instead of upstream's 5 s in every setup, because on 4 shared vCPUs with agents running a 5 s per-test limit measures the machine (tests failed at random on the untouched pin under load); and in every setup the landing lane reruns the full suite once before rejecting a change on test failures, which is the rule fleet's queue already applies, so all setups pay the same for a flaky failure. Tests that measure the machine (wall-clock assertions that fail on the untouched pin) are quarantined per workload with their reason recorded, and the quarantine is deselected in landing runs, scoring and the verifier alike.

Gate before a repo is accepted: 5 serial and 5 `-n 2` suite runs; any test that is not 5/5 is quarantined; a full run takes at most about 5 minutes on 4 vCPU with agents idle; peak RSS recorded.

## Tasks

- 8 **novel** features per repo, taken from real open feature requests (start from the checked lists in the review). For each: grep the pinned code and keyword-search open and closed PRs. Skip needs-decision or proposal items and anything needing an OAuth provider, Redis, Docker, deno, node or an LLM API. Invent a feature only if a repo cannot supply 8, and say which. (The pilot's 24 tasks all come from open requests. The held-out sets of protocol A8 hold six invented tasks out of sixteen, named in `docs/benchmark/tasks.md`.)
- Size: 60–400 changed source lines, usually several files.
- Each task has: a spec with an explicit API contract; a reference solution (proves it can be done); at least 5 behavioural hidden tests written from the spec, not from the reference, kept outside the repo, failing on base and passing on the reference, with the AST anti-vacuity check applied.
- Each task is solvable alone. No task's pass or fail depends on another task's work.
- Overlap graph per repo from the reference solutions: at least 3 pairs on a hub file and at least 2 disjoint pairs. "Disjoint" means no shared source files; edges to files every module imports do not count. The Amdahl ceiling is published per repo.
- Memorisation probe per task (same model, no repo, no tools) before a task is accepted; transcripts saved. The probe is first run on `bench/tasks-heavy` as a positive control: it must flag most of those tasks, or it is too weak to trust.
- Upstream `AGENTS.md`/`CLAUDE.md` stay verbatim. Fleet's instructions say this is a local fork with no upstream interaction. Nothing is ever opened upstream (no issues, PRs or comments). Throwaway tasks confirm no setup refuses to work.
- All 24 specs are listed in `docs/benchmark/tasks.md` for the maintainer to spot-check.

## Pilot gates (fixed before running)

- Too easy: S0 passes all 8 with a median task time near the landing test time. Too hard: no setup passes a task. Rewrite or drop, then freeze tasks, specs, tests and prompts in a tagged commit before any S3 tuning.
- One S0 calibration run per workload before its pilot, labelled calibration, to set `--task-timeout` and `--max-turns`.

## Measures

- **Primary cost measure:** cost computed from token counts by class × the official per-model price (URL and fetch date recorded in the protocol), cross-checked against Claude Code's reported cost. Raw tokens by class are reported beside it, with the cache-write share per setup. The cache asymmetry stays in: one serial agent reuses a warm cache while four agents each pay cache writes, and that is a real cost of parallelism.
- Benchmark agent model: Claude Sonnet 5.5, fixed in the protocol.
- Exploration tokens before the first edit, per task and setup. Pairwise similarity of landed diffs across setups per task.
- For leases: out-of-lease edits caught at landing, and time from edit to detection. Hook firing counts are not a measure.
- Agents run as people run them: normal tools and full access inside the sandbox, identical flags in every setup.

## Product decisions that came with the brief

- **The guarantee is isolation plus enforcement at landing.** It does not depend on how an agent edits files. The Claude Code edit hook is an optional adapter for earlier warnings; no more effort goes into widening it.
- **Default early warning works for any agent:** the workspace diff is checked against the agent's leases at commit, at `land_submit`, and whenever the agent calls any fleet MCP tool. fleetd owns the workspace, so it runs the check itself.
- **Trunk inside agent containers:** an agent must not be able to delete trunk's hooks or move its refs. Trunk's object store is mounted read-only and hooks and refs are not writable from inside.
- **Workspace microbenchmark:** rerun on a real large repo (`torvalds/linux --depth 1`) on the attached volume instead of the synthetic tree. Build the overlay provider far enough to measure 10/100/1,000 workspaces. Profile the 14–18% slower create once and note the cause.
- **Scale evidence, LLM-free, after the pilot:** synthetic agents driven by the pilot's event logs at N=100 and 1,000, a stub verifier sleeping a sampled time, the load generator in a CPU-quota cgroup, with faults (fleetd crash and replay, lease-holder crash with fencing, verifier timeout). Report p50/p99 against N, queue wait against 3600/V, and the invariants held.
