# Benchmark harness

Real headless Claude Code agents work on the 8 Rich tasks in `tasks/` under different coordination setups. The harness measures hidden-test pass rate, wall-clock, CPU-seconds and tokens, and it runs every setup through the same driver, accounting and scorer. A setup can only differ in what it exists to compare.

```sh
# build once
docker build -f bench/agent-image/Dockerfile -t fleet-bench-agent:dev bench/
docker build -t fleet-bench-proxy:dev bench/agent-image/proxy/

# a run
uv run bench/harness/run.py --setup S2 --tasks all --agents 4 --out .work/bench/runs/s2-1

# the whole pipeline for zero tokens
uv run bench/harness/run.py --setup S2 --fake-agent --out .work/bench/runs/fake-s2

# compare finished runs
uv run bench/harness/run.py report .work/bench/runs/s0-1 .work/bench/runs/s2-1
```

Python standard library only. Proof: `scripts/proof/m5-baselines.sh` (`M5_SKIP_REAL=1` for zero tokens); transcripts in `docs/proof/`.

## Setups

| | Concurrency | Workspace | How work lands | Who fixes a failure |
|---|---|---|---|---|
| **S0** serial | 1 | own clone, a branch per task | full suite, then trunk moves | same session, resumed |
| **S1** same branch | 4 | one shared checkout, one branch | agents commit straight to it; nothing checks | nobody |
| **S2** GitHub-style | 4 | own clone, a branch per task | in arrival order: rebase onto trunk, full suite on the rebased commit, merge if green | same session, resumed |
| **S4** FIFO + advisory leases | 4 | own clone, a branch per task, shared lease log | identical to S2, plus an advisory lease log nothing enforces | same session, resumed |
| **S3** fleet | 4 | stub: raises "not wired yet" | see "What S3 needs" | |

S0, S2 and S4 run the same landing code (`LaneSetup` in `harness/setups.py`). The difference between S2 and S4 is therefore exactly the advisory lease log and its instructions, and S0 differs from S2 only in concurrency. A landing squashes the task to one commit, rebases it onto trunk, runs the full suite on that exact commit and moves trunk with a compare-and-swap. On a conflict or a red suite the same session is resumed with the same fixed wording in every setup (`FEEDBACK` in `setups.py`), up to `--max-fix-rounds` (default 5, same budget everywhere). A fresh session starts for each task in every setup, so context does not accumulate in S0.

**One test slot.** At most one full-suite run executes at a time across a whole setup, in every setup (review finding C3). The harness's runs take an `flock`; a pytest plugin baked into the image (`agent-image/bench_slot.py`) takes the same lock when an agent's own run collects 500 or more tests. Each run's `slot` block audits this from the recorded intervals: overlaps must be zero.

## The sandbox

The host holds copies of upstream Rich with the solutions in them (pip's vendored copy, the uv cache, other venvs; `research/rich-tasks.md` section 7), and the tasks are one web fetch away. So every agent, in every setup, runs in a container:

- **Filesystem.** Read-only root, `tmpfs` home and `/tmp`, only `/workspace` writable (S4 adds `/shared`). No host home, no uv cache, no Docker socket. All capabilities dropped.
- **No Rich.** The image removes pip and `ensurepip`'s bundled wheel. `agent-image/scan_rich.py` looks for Rich as files and inside wheels, zips and tars; it fails the image build if it finds one, and it runs again in each agent container before the agent starts. The scanner's negative controls are in the proof: it fails on the unmodified base image and on planted copies.
- **No history.** `TRUNK_SHA`'s parent is the upstream pin, whose tree has all eight solutions. Agents get the same tree as a commit with no parents, so `git show HEAD~1` has nothing to give. Host-side, `setups.base_commit()` asserts the tree equals `TRUNK_SHA`'s.
- **Egress.** The container sits on an `--internal` Docker network. Its only exit is a small allowlisting proxy (`agent-image/proxy/proxy.py`) that allows `CONNECT api.anthropic.com:443` and refuses and logs everything else, attributed per agent by source IP. DNS and direct connections fail. `--disallowedTools` also removes WebFetch, WebSearch, RemoteTrigger (it starts cloud agents through the allowed host), Workflow (fan-out would confound token comparison) and the scheduling and worktree tools.
- **Claude Code.** The host's pinned 2.1.319 binary, mounted read-only at `/usr/local/bin/claude`, with its SHA-256 recorded in each run. Mounting beats installing because it is the same bytes the rest of the project was checked against and adds no 340 MB image layer. The auto-updater is off and could not write anyway. The container's home starts empty; the only plugins and skills are those compiled into the binary (`@builtin`).
- **Agent repos are never touched by host git.** A workspace's `.git/config` and hooks are under agent control, and host `git` would honour them. Commits move as bundles over `docker exec` stdio; git commands in an agent's repo run in its container.

### The login

Agents use the operator's own account login, carefully.

The harness reads the current access token from `~/.claude/.credentials.json` at each agent start and writes it to the stdin of `docker exec`. `agent_entry.sh` moves that pipe to file descriptor 3 and sets `CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR=3`, so Claude Code reads the token from the pipe. It is never in an environment variable, on a command line, or on disk:

- `docker run -e` would persist it in the daemon's container config, and `docker exec -e` would show it in `ps`.
- `CLAUDE_CODE_OAUTH_TOKEN` in the environment would be inherited by the Bash tool's children, so an agent that runs `env` would print it into the logs. The CLI's own scrubbing (`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`) requires bubblewrap, which would mean weakening the container. The smoke run asks the agent to run `env | grep -c sk-ant-` and asserts the answer is `0`.

A container cannot refresh the login: it never sees the refresh token, and the refresh hosts are not on the allowlist. A token with less life left than one agent invocation is refused, with instructions. Every run scans all its outputs for the token prefix, redacts any hit, and fails if there was one; it also checks `docker inspect` of each agent.

## Accounting

Measured against real runs of Claude Code 2.1.319 (`docs/proof/m5-real-smoke/`):

- `modelUsage` and `total_cost_usd` in a result are **cumulative across `--resume`**. `model_usage_since_last_result` is the invocation's own usage, and it includes subagents. The harness uses the latter and asserts the per-invocation numbers add up to the CLI's running total (`accounting_mismatches` must be empty).
- `num_turns` and `duration_ms` are per invocation.
- An invocation killed before its result (timeout) has no totals. Its tokens come from per-message usage, marked `usage_source: messages_lower_bound`: message usage undercounts output and misses subagents.
- **Real agents read and edit mostly through Bash** (`cat`, heredocs), so `Read` and `Edit` tool counts miss most of the work. `duplicated_reads.read_tool` is exact and small; `bash_paths_approx` is the path-matching view, which cannot tell a read from a write or a mention. Lease compliance uses the landed diff, not tool calls.
- `cost_usd` is the CLI's list-price estimate (`costBasis: list`), not a bill.
- CPU-seconds come from each container's `cpu.stat`: `cpu.agent_containers_s` includes the agents' own pytest runs, which are also counted on their own from the plugin's log.
- Account use comes from `tools/claude-usage.sh` before and after, with 1% granularity. That endpoint rate-limits (HTTP 429 → curl exit 22) and is shared with every other session on the login, so the harness retries it. The delta also includes anything else using the login during the run.

## `run.json` (schema version 1)

Written to `<out>/run.json`, with `summary.md` beside it. Stream logs are in `agents/<agent>/<task>.<attempt>.jsonl`, test output in `suites/`, the proxy's log in `proxy/`.

| Field | Meaning |
|---|---|
| `schema_version`, `run_id`, `setup`, `fake_agent` | identity |
| `complete`, `aborted`, `errors` | `complete: false` means do not use this run |
| `config` | model requested, effort, turn cap, timeouts, retry budget, `union_changelog`, task list, agents |
| `environment` | image IDs, Claude version and SHA-256, allowed hosts, cores, load at start and end, UTC start |
| `models` | exact model strings the results reported |
| `tools_offered` | tools the CLI offered the agent |
| `pass_rate`, `tasks_total`, `tasks_landed`, `tasks_hidden_pass` | primary metric |
| `wall` | `run_s` (first assignment to last landing; primary), `throttle_s` (sum of `api_retry` delays, across agents), `scoring_s` |
| `cpu` | `agent_containers_s`, `per_agent_s`, `landing_suites_s`, `landing_suite_runs`, `scoring_suites_s`, `agent_pytest_runs`, `agent_full_suite_runs`, `agent_pytest_cpu_s`, `agent_slot_wait_s` |
| `tokens`, `tokens_total`, `cost_usd` | all tokens spent, by class: `input`, `cache_write`, `cache_read`, `output` |
| `tokens_per_landed_change`, `..._by_class` | all tokens ÷ hidden-test-passing tasks; wasted work stays in the numerator (finding F7) |
| `wasted_tokens`, `wasted_tokens_total`, `wasted_cost_usd` | tokens of tasks that never landed |
| `rework_tokens`, `rework_tokens_total`, `rework_rounds` | tokens and count of resumed fix rounds |
| `merge_conflicts`, `red_suites`, `rejections_by_reason` | what the landing lane sent back |
| `broken_trunk_events`, `regressions_count` | trunk commits with a non-green suite; base-trunk tests not passing on the final trunk |
| `accounting_mismatches` | tasks whose token deltas do not add up to the CLI's total; must be empty |
| `duplicated_reads` | `read_tool` (exact), `bash_paths_approx` (approximate) |
| `slot` | `full_suite_runs`, `overlaps` (must be 0), `overlap_pairs` |
| `lease_compliance` | S4: `changed_files`, `inside_lease`, `share` |
| `egress` | `allowed_tunnels_by_host`, `blocked_total`, `blocked_by_agent`, `blocked` (agent, target, time) |
| `account` | `before`, `after`, `five_hour_delta_pct`, `seven_day_delta_pct` |
| `secret_scan` | `hits`, `files`, `docker_inspect_hits`; all must be zero or empty |
| `extras` | per-setup data; S4 has the lease log |
| `scoring` | `final_sha`, `base_sha`, `base_suite`, `final_suite`, `trunk_commits[]` (sha, task, green, failed, newly_broken, files, cpu_s), `regressions`, `agent_written_tests`, `test_config_edits` (tasks that touched `conftest.py` or pytest config; reported, since these setups have no verifier), `hidden_apply_errors`, `hidden_file_overwritten` |
| `tasks[]` | per task: `status`, `landed`, `hidden_pass`, `hidden` (node → outcome), `regressions_at_commit`, `fix_rounds`, `rejections`, `tokens`, `tokens_total`, `rework_tokens`, `cost_usd`, `turns`, `duration_ms`, `duration_api_ms`, `throttle_ms`, `api_retries`, `tool_counts`, `files_read`, `files_edited`, `files_in_bash`, `files_changed`, `cpu_s`, `phases`, `invocations[]` |

`status` is one of `landed`, `rejected_budget`, `rejected`, `agent_failed`, `no_commit` (S1: no commit carries this task's id), `token_refused`, `harness_error`, `not_started`. `phases` holds seconds for `begin_s`, `agent_s`, `hand_over_s`, `lane_wait_s`, `rebase_s`, `suite_wait_s`, `suite_s`.

## The fake agent

`--fake-agent` mounts `harness/fake_agent.py` at `/usr/local/bin/claude` and changes nothing else: same container, same arguments, same token plumbing, real edits and commits, a stream in the real format with synthetic known token counts. Task kinds (`--fake-plan '{"task-id":"kind"}'`):

- `good`: applies `solution.patch` plus a CHANGELOG entry.
- `conflict` (default for `tty-interactive`, `print-empty-end`): also edits line 1 of `rich/console.py`, and writes `console.py` from a copy read before its delay. In a private clone this conflicts at rebase; in a shared checkout it overwrites what others just did.
- `broken` (default for `panel-title-bg`): also breaks `tests/test_markup.py`; fixed when resumed.
- `hopeless`: broken on every attempt, so it exhausts the retry budget.
- `hang`: sleeps until the timeout kills it.

The solutions are mounted only in fake mode.

## What S3 needs

`S3Fleet` in `harness/setups.py` implements the same `Setup` interface as the other setups:

1. **`prepare()`**: `fleet init` from a trunk the harness provides. Use `setups.base_commit()`, so S3 starts from the same no-history tree; start `fleetd`.
2. **`workspace_for()`**: a workspace that is self-contained under `/workspace` in the container, a clone or something equivalent. A git worktree's `.git` file points at a host path that does not exist in the container, and the shared object store would expose other agents' branches. Keeping every setup's agent at the path `/workspace` keeps system prompts identical.
3. **`mounts()`**: the `fleet` binary read-only, and the `fleetd` socket's directory, bind-mounted. The socket needs no network, so the egress allowlist stays as it is.
4. **`claude_flags()` / `agent_env()`**: `--mcp-config` with `fleet mcp` (`--strict-mcp-config` is already on, and `alwaysLoad` or `ENABLE_TOOL_SEARCH=false` so the tools are not deferred), `--settings` with the PreToolUse hook, and `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` so `land_wait` is not backgrounded. Per-agent identity token through `agent_env()`. Not writable by the agent: a read-only mount.
5. **`begin_task()`**: nothing much; pick up the trunk through `fleet`.
6. **`accept()`**: the agent lands in its session with `land_submit` and `land_wait`. The harness needs one call that says, for an agent and a task, `landed` with its SHA, or `rejected` with a reason, and the feedback text. If the agent ended its turn without landing, `accept()` resumes it through the same budget.
7. **`finish()` and `trunk_commits`**: the final trunk SHA and the ordered `{sha, task}` list, from the event log. Export the event log into the run directory.
8. **The test slot**: the containerised verifier must take the same `flock` on `<run>/slot/lock`, or suites in S3 will overlap and C3 comes back. Its runs should also report CPU-seconds so `cpu.landing_suites_s` means the same thing.
9. **Union merge**: S3's CHANGELOG rule has an equivalent in `--union-changelog` for S2 and S4; see `docs/proof/` and the fairness notes below.
10. **`instructions/S3.md`**: the delimited setup-specific section. Everything else in `CLAUDE.md` stays the same.

## Fairness: what to watch

- **CHANGELOG.** Every prompt asks for an entry under `## Unreleased`, and the trunk has no such heading, so any two tasks from the same base conflict on it. S3 merges CHANGELOG by rule. `--union-changelog` gives S2 and S4 git's `merge=union`, off by default so a plain protected-branch repo is what is measured. Run S2 both ways before quoting the comparison (`research/rich-tasks.md` section 8).
- **S4 lands at the end of a turn.** The agent does not run a landing script mid-session: it ends its turn and the harness holds the FIFO lock. That keeps S4 exactly S2's landing, but S3's agents wait in session with `land_wait`. A resume costs a new process and possibly a cold prompt cache where `land_wait` does not, although the CLI's cache writes on this login are 1-hour, so a resume minutes later should still hit it.
- **Prompt-cache sharing across agents.** All agents have the same `cwd`, the same tools and the same account, so a fresh session's prefix can hit a cache written by another agent or another session on the login. This helps parallel setups a little more than S0, and it helps every run that follows another.
- **Shared account window.** Usage deltas and throttling reflect anything else on the login. Compare `throttle_s` per run and run when the login is otherwise quiet.
- **Fixed effort.** `--effort medium` by default, stated in `config`. Rerunning at a different effort is a different experiment.
- **Measured on a shared box.** Load average at start and end is recorded, and CPU-seconds are the figure to trust when the machine is busy.
