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

# several setups in a recorded order, each under <out>/<setup>; --order sets the order tasks are handed out
uv run bench/harness/run.py --setup S0,S2,S3,S4 --setup-order random:7 --order random:7 --out .work/bench/runs/pilot-1

# compare finished runs
uv run bench/harness/run.py report .work/bench/runs/s0-1 .work/bench/runs/s2-1
```

Python standard library only. Proofs: `scripts/proof/m5-baselines.sh` (`M5_SKIP_REAL=1` for zero tokens) and `scripts/proof/m5-s3.sh` (`M5S3_SKIP_REAL=1`); transcripts in `docs/proof/`.

## Setups

| | Concurrency | Workspace | How work lands | Who fixes a failure |
|---|---|---|---|---|
| **S0** serial | 1 | own clone, a branch per task | full suite, then trunk moves | same session, resumed |
| **S1** same branch | 4 | one shared checkout, one branch | agents commit straight to it; nothing checks | nobody |
| **S2** GitHub-style | 4 | own clone, a branch per task | in arrival order: rebase onto trunk, full suite on the rebased commit, merge if green | same session, resumed |
| **S4** FIFO + advisory leases | 4 | own clone, a branch per task, shared lease log | identical to S2, plus an advisory lease log nothing enforces | same session, resumed |
| **S3** fleet | 4 | own clone, a branch per task, a lease on what it edits | the agent lands in its session: the queue rebases, the verifier gates, trunk moves | same session, in place; resumed if it ends its turn unlanded |

S0, S2 and S4 run the same landing code (`LaneSetup` in `harness/setups.py`). The difference between S2 and S4 is therefore exactly the advisory lease log and its instructions, and S0 differs from S2 only in concurrency. A landing squashes the task to one commit, rebases it onto trunk, runs the full suite on that exact commit and moves trunk with a compare-and-swap. On a conflict or a red suite the same session is resumed with the same fixed wording in every setup (`FEEDBACK` in `setups.py`), up to `--max-fix-rounds` (default 5, same budget everywhere). A fresh session starts for each task in every setup, so context does not accumulate in S0.

**One test slot.** At most one full-suite run executes at a time across a whole setup, in every setup (review finding C3). The harness's runs take an `flock`; a pytest plugin baked into the image (`agent-image/bench_slot.py`) takes the same lock when an agent's own run collects 500 or more tests. Each run's `slot` block audits this from the recorded intervals: overlaps must be zero.

## The sandbox

The host holds copies of upstream Rich with the solutions in them (pip's vendored copy, the uv cache, other venvs; `research/rich-tasks.md` section 7), and the tasks are one web fetch away. So every agent, in every setup, runs in a container:

- **Filesystem.** Read-only root, `tmpfs` home and `/tmp`, only `/workspace` writable (S4 adds `/shared`; S3 adds read-only mounts only, listed below). No host home, no uv cache, no Docker socket. All capabilities dropped.
- **No Rich.** The image removes pip and `ensurepip`'s bundled wheel. `agent-image/scan_rich.py` looks for Rich as files and inside wheels, zips and tars; it fails the image build if it finds one, and it runs again in each agent container before the agent starts. The scanner's negative controls are in the proof: it fails on the unmodified base image and on planted copies.
- **No history.** `TRUNK_SHA`'s parent is the upstream pin, whose tree has all eight solutions. Agents get the same tree as a commit with no parents, so `git show HEAD~1` has nothing to give. Host-side, `setups.base_commit()` asserts the tree equals `TRUNK_SHA`'s.
- **Egress.** The container sits on an `--internal` Docker network. Its only exit is a small allowlisting proxy (`agent-image/proxy/proxy.py`) that allows `CONNECT api.anthropic.com:443` and refuses and logs everything else, attributed per agent by source IP. DNS and direct connections fail. `--disallowedTools` also removes WebFetch, WebSearch, RemoteTrigger (it starts cloud agents through the allowed host), Workflow and Agent (fan-out and subagents would confound token comparison; no permission mode gates Agent) and the scheduling and worktree tools.
- **Claude Code.** The host's pinned 2.1.319 binary, mounted read-only at `/usr/local/bin/claude`, with its SHA-256 recorded in each run. Mounting beats installing because it is the same bytes the rest of the project was checked against and adds no 340 MB image layer. The auto-updater is off and could not write anyway. The container's home starts empty; the only plugins and skills are those compiled into the binary (`@builtin`).
- **Agent repos are never touched by host git.** A workspace's `.git/config` and hooks are under agent control, and host `git` would honour them. Commits move as bundles over `docker exec` stdio; git commands in an agent's repo run in its container. S3 has one exception: fleetd fetches a candidate from the workspace with `git upload-pack`, the one git command built to serve untrusted repositories (it honours no hooks, and `uploadpack.packObjectsHook` only from protected config), with object checks on, into a trunk.git whose config is its own.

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
| `config` | model requested, effort, turn cap, timeouts, retry budget, `union_changelog`, task list, agents, `order`, `order_resolved`, `setup_position` |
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
| `lease_compliance` | S3, S4: `changed_files`, `inside_lease`, `share`; S3 also `out_of_lease_rejections`, `file_tool_edit_denials` |
| `egress` | `allowed_tunnels_by_host`, `blocked_total`, `blocked_by_agent`, `blocked` (agent, target, time) |
| `account` | `before`, `after`, `five_hour_delta_pct`, `seven_day_delta_pct` |
| `secret_scan` | `hits`, `files`, `docker_inspect_hits`; all must be zero or empty |
| `extras` | per-setup data; S4 has the lease log, S3 has `fleet` (below) |
| `instrument_failures`, `tasks_scored` | tasks the harness, the login or the run failed, by status, and usage-endpoint errors. Reported apart: `pass_rate` is over `tasks_scored`, and paired differences leave these tasks out |
| `scoring` | `final_sha`, `base_sha`, `base_suite`, `final_suite`, `trunk_commits[]` (sha, task, green, failed, newly_broken, files, cpu_s), `regressions`, `agent_written_tests`, `test_config_edits` (tasks that touched `conftest.py` or pytest config; reported, since these setups have no verifier), `hidden_apply_errors`, `hidden_file_overwritten` |
| `tasks[]` | per task: `status`, `landed`, `hidden_pass`, `hidden` (node → outcome), `regressions_at_commit`, `fix_rounds`, `rejections`, `tokens`, `tokens_total`, `rework_tokens`, `cost_usd`, `turns`, `duration_ms`, `duration_api_ms`, `throttle_ms`, `api_retries`, `tool_counts`, `files_read`, `files_edited`, `files_in_bash`, `files_changed`, `cpu_s`, `phases`, `invocations[]` |

`status` is one of `landed`, `rejected_budget`, `rejected`, `agent_failed`, `no_commit` (S1: no commit carries this task's id), and the instrument failures `token_refused`, `rate_limited`, `harness_error`, `not_started`. `phases` holds seconds for `begin_s`, `agent_s`, `hand_over_s`, `lane_wait_s`, `rebase_s`, `suite_wait_s`, `suite_s`.

## The fake agent

`--fake-agent` mounts `harness/fake_agent.py` at `/usr/local/bin/claude` and changes nothing else: same container, same arguments, same token plumbing, real edits and commits, a stream in the real format with synthetic known token counts. Task kinds (`--fake-plan '{"task-id":"kind"}'`):

- `good`: applies `solution.patch` plus a CHANGELOG entry.
- `conflict` (default for `tty-interactive`, `print-empty-end`): also edits line 1 of `rich/console.py`, and writes `console.py` from a copy read before its delay. In a private clone this conflicts at rebase; in a shared checkout it overwrites what others just did.
- `broken` (default for `panel-title-bg`): also breaks `tests/test_markup.py`; fixed when resumed.
- `hopeless`: broken on every attempt, so it exhausts the retry budget.
- `hang`: sleeps until the timeout kills it.

In S3 these go through fleet, so the whole path is testable with zero tokens: the fake speaks MCP to the real `fleet mcp` named by `--mcp-config`, runs the real hook named by `--settings`, syncs after any lease wait, and lands in its session. There `conflict` takes its turn on `rich/console.py`, and `broken` is fixed in the session when `land_wait` reports the failure, by amending. S3 also has `recommit` (the same fix as a new commit), `outlease` (Edit denied, shell edit rejected at landing, lease extended, same commit lands), `parked` (deletes a test, so a human is needed), `nosubmit` (ends its turn unlanded) and `diehold` (dies holding a lease).

The solutions are mounted only in fake mode.

## S3

`S3Fleet` in `harness/s3.py` implements the same `Setup` interface as the other setups, against a real `fleetd` on the host and the real verifier.

**What crosses into the container.** The agent stays at `/workspace`, as everywhere: the working directory is part of the prompt prefix. Four read-only mounts are added, and nothing of fleetd's log, config or workspace index is among them:

| In the container | What | Why |
|---|---|---|
| `/usr/local/bin/fleet` | a static build of `cmd/fleet` | the host's glibc is newer than the image's |
| `/fleet` | the socket's directory (`socket_path` in fleetd's config, a short path under `.work/bench/sock/`) | a run directory can pass the 108-byte limit, and `.fleet` itself must stay out. Root in a rootless container is the host uid, so the socket stays 0600; a read-only mount does not stop `connect()` |
| `/fleet-agent` | this agent's token, `mcp.json`, `settings.json` | read-only, so an agent cannot rewrite its own hook whatever its permission mode. Removed when the run ends |
| `/fleet-trunk.git` | trunk, what `workspace_sync` fetches from | read-only, on top of the disabled push URL and the receive hook, so no push can move it |

**Permission mode: `bypassPermissions`, as in every other setup.** A hook's deny applies in this mode too (confirmed by a real session in the proof), and the reason milestone 3 chose `dontAsk` for agents on the host, that an agent could rewrite its generated config under `.git/`, does not apply to a read-only mount. Only one `--settings` file counts, and the harness has no settings of its own, so fleet's file is the merge.

**The token** reaches the MCP server and the hook through a file (`FLEET_TOKEN_FILE`), not an environment variable: every Bash call inherits the agent's environment, so an `env` would print it into the logs and the model's context, and `docker exec -e` would put it on the host's command line. The file is the agent's own identity, so an agent that goes looking can read it; it just does not leak by accident.

**A workspace** is one per agent with a fresh branch per task from the current trunk, the same as S2. It is standalone: its own objects and no alternates, since an alternates file holds a path, and the host's breaks inside the container while the container's breaks outside. Objects are fetched, not hardlinked: an agent owns its workspace, and a hardlinked object file would share an inode with trunk. This is also what S2's clones cost. It measures 36.3 MB per workspace on Rich against 21.1 MB with alternates (`check_s3.py`).

**Landing by name.** `land_submit` sends the workspace's name, and fleetd looks the host path up in its index and refuses a workspace that is not the caller's. An agent cannot point fleetd at another directory. The path form remains for a person on a plain clone, behind `allow_path_landing` in fleetd's config, which S3 leaves off.

**One test slot.** fleetd takes the same flock around each verification (`test_slot_lock` in its config): the baseline and the check, not the dependency build. Each one is recorded in `.fleet/verify/slots.jsonl` with its interval and its containers' CPU, and these enter `slot` and `cpu.landing_suites_s` like the harness's own suites. One of them is a whole verification: the baseline when this trunk SHA has none, then the candidate's runs.

**A session's end.** Agents land inside their session, so `accept()` only looks at what happened: it waits for the agent's jobs to settle, and if none landed, resumes the same session through the same `--max-fix-rounds` budget, with fixed wording (`S3_FEEDBACK`). A task's jobs are the jobs its agent submitted while running it, since an agent runs one task at a time. When a task ends, however it ended, the harness releases what its agent still holds (`fleet lease release --all`), so no one waits out the TTL; a frozen lease belongs to a job in the lane and stays.

**No human is present.** A job that parks for a human holds the whole lane, so a watcher rejects it automatically within seconds and records it. Each one counts as a human intervention, in `extras.fleet.human_interventions`, with what the verifier flagged.

### `extras.fleet`

| Field | Meaning |
|---|---|
| `lease_denials_by_reason`, `lease_waits`, `lease_wait_total_s` | denials, and time blocked in `lease_acquire` per agent: count, total, longest, how each ended |
| `landings_rejected_by_reason`, `verification_attempts`, `flaky_passes` | what the lane sent back; a failing commit is tried twice before it is rejected |
| `landings[]` | per job: `task`, `agent`, `state`, `reason`, `queue_wait_s`, `verify_s`, `total_s`, `verify_attempts`, `flaky` |
| `hook_calls`, `edit_checks`, `edit_denials`, `edit_denials_by_agent` | PreToolUse hook runs from the stream, and what fleetd decided |
| `lease_compliance` | from the landed diff. 100% by construction for what landed, so `out_of_lease_rejections` and `file_tool_edit_denials` are the numbers that say something. CHANGELOG.md is merged by rule, not leased |
| `tool_usage`, `digest_and_board` | fleet tool calls and the bytes their results returned, per agent |
| `needs_human`, `human_interventions` | jobs parked for a human, each rejected automatically |
| `releases_after_session`, `leases_live_at_end` | what the harness had to release, and what was still live (must be empty) |
| `workspace_events`, `events_by_type`, `daemon_errors` | counts from the log; `level=ERROR` lines in fleetd's log (must be 0) |

`fleet-events.json` and `fleet-jobs.json` in the run directory are the full log and job list. `tasks[].phases` carries `lane_wait_s` (queue wait) and `suite_s` (verification), but `agent_s` includes them, and lease waits, since the session is what waits.

`report` prints per-task paired differences of each later setup against the first when they share tasks and, with more than one run in a setup, a paired bootstrap that resamples tasks and then runs within each setup, so repeats never pass for more tasks.

## Fairness: what to watch

- **CHANGELOG.** Every prompt asks for an entry under `## Unreleased`, and the trunk has no such heading, so any two tasks from the same base conflict on it. S3 merges CHANGELOG by rule. `--union-changelog` gives S2 and S4 git's `merge=union`, off by default so a plain protected-branch repo is what is measured. Run S2 both ways before quoting the comparison (`research/rich-tasks.md` section 8).
- **S4 lands at the end of a turn.** The agent does not run a landing script mid-session: it ends its turn and the harness holds the FIFO lock. That keeps S4 exactly S2's landing, but S3's agents wait in session with `land_wait`. A resume costs a new process and possibly a cold prompt cache where `land_wait` does not, although the CLI's cache writes on this login are 1-hour, so a resume minutes later should still hit it.
- **Rejections differ in kind.** An S2 rejection is a `fix_round` and a resume. An S3 rejection usually reaches the agent inside its session and is not a `fix_round`, and only the session's turn cap limits how often it retries there. So compare `rejections_by_reason` and tokens, never `fix_rounds` or `rework_tokens`, across S3 and S2. Every token stays in the numerator either way.
- **The gate is stricter than S2's.** S2 runs the suite once, on Python 3.13, in the agents' image. S3's verifier runs the baseline for each new trunk SHA and up to three runs per candidate, on the verifier's Python 3.12, and refuses new tests that do not fail without the change. This costs S3 wall-clock and CPU, in `cpu.landing_suites_s`, and can cost it rework that S2 does not pay. It is also what S3 is being measured for.
- **S3 pays for its tools in every request.** The tool definitions and the longer hand-in section are in the prompt prefix. The shared part of `CLAUDE.md` stays byte-identical across setups.
- **One invocation may run twice as long in S3** (`config.invocation_timeout_s`), because the session is what waits for leases and the lane, at no token cost. In S2 that wait is outside the session.
- **Blocked agents do not take other work.** An agent waiting in `lease_acquire` holds its slot while tasks that would not conflict sit in the queue, so the task order affects S3's wall-clock more than S2's. Record it with `--order`, and do not read one order as the setup's speed.
- **Commits.** S2 squashes each task to one trunk commit. S3 lands an agent's commits as they are, and `trunk_commits` has one row per job, so scoring looks at each landing's tip in both. Only that tip is verified, so an agent that fixes a failure with a new commit leaves an untested, possibly broken commit in trunk's history, which `broken_trunk_events` does not see and S2's history cannot have.
- **In-flight candidates are visible.** `/fleet-trunk.git` holds other agents' submitted candidates under `refs/fleet/`. `workspace_sync` fetches only `refs/heads/`, but an agent could look. Nothing there is hidden test material. The same goes for the human API: an agent that removes its token from a call is the threat model's malicious local user, so the proof asserts the log shows no human action beyond the harness's own automatic rejections.
- **Prompt-cache sharing across agents.** All agents have the same `cwd`, the same tools and the same account, so a fresh session's prefix can hit a cache written by another agent or another session on the login. This helps parallel setups a little more than S0, and it helps every run that follows another.
- **Shared account window.** Usage deltas and throttling reflect anything else on the login. Compare `throttle_s` per run and run when the login is otherwise quiet.
- **Fixed effort.** `--effort medium` by default, stated in `config`. Rerunning at a different effort is a different experiment.
- **Measured on a shared box.** Load average at start and end is recorded, and CPU-seconds are the figure to trust when the machine is busy.
