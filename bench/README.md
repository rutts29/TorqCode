# Benchmark harness

Real headless Claude Code agents work on a workload's tasks under different coordination setups. The harness measures hidden-test pass rate, wall-clock, CPU-seconds, tokens and cost, and it runs every setup on every workload through the same driver, accounting and scorer. A setup can only differ in what it exists to compare.

```sh
# build once
docker build -f bench/agent-image/Dockerfile -t fleet-bench-agent:dev bench/          # the Rich workloads
docker build -t fleet-bench-proxy:dev bench/agent-image/proxy/
docker build -t fleet-bench-base:dev -f bench/workloads/tools/Dockerfile.base bench/workloads/tools   # the repo workloads
docker build -f bench/agent-image/Dockerfile.uv -t fleet-bench-agent-uv:dev bench/
docker build -f verifier/repo/Dockerfile -t fleet-verifier:repo verifier/             # S3 on a repo workload

# a run: --workload is bench/tasks (the default), bench/tasks-heavy or bench/workloads/<repo>
uv run bench/harness/run.py --workload bench/workloads/fastmcp --setup S2 --agents 4 --out DIR

# the whole pipeline for zero tokens
uv run bench/harness/run.py --setup S2 --fake-agent --out .work/bench/runs/fake-s2

# several setups in a recorded order, each under <out>/<setup>; --order sets the order tasks are handed out
uv run bench/harness/run.py --setup S0,S2,S3,S4 --setup-order random:7 --order random:7 --out .work/bench/runs/pilot-1

# compare finished runs
uv run bench/harness/run.py report .work/bench/runs/s0-1 .work/bench/runs/s2-1
```

Python standard library only. Proofs: `scripts/proof/m5-baselines.sh` (`M5_SKIP_REAL=1` for zero tokens), `scripts/proof/m5-s3.sh` (`M5S3_SKIP_REAL=1`) and `scripts/proof/m5-multi.sh` (`M5M_SKIP_REAL=1`); transcripts in `docs/proof/`.

## Workloads

`harness/workload.py` holds everything repo-specific; the driver, the setups and the scorer ask it. Each workload has one trunk cache, its own timeouts and its own leak target.

| | `bench/tasks`, `bench/tasks-heavy` (Rich) | `bench/workloads/<repo>` |
|---|---|---|
| Description | derived from `TRUNK_SHA` and `build_trunk.sh` | `repo.json`: pin, clone, sync, verifier command, env, hubs, package roots |
| Trunk | the pin with features cut out | the pin |
| Image | `fleet-bench-agent:dev`, dependencies baked in | `fleet-bench-agent-uv:dev`, the gate's base plus the harness's scan, entry script and slot plugin |
| Dependencies | in the image | the repo's venv, read-only at `/opt/venv`, as `gate.py sync` built it with bytecode |
| Suite tree | the worktree at `/repo` | a copy at `/workspace` that is a one-commit git repo, because tests call `git rev-parse` and a worktree's `.git` names a host path; `/tmp` allows execution, because tests run helpers from `tmp_path` |
| Suite command | `python -m pytest tests` | `repo.json`'s `verifier` plus `parallel_args`, in `workdir`; hidden test files outside its test path are extra targets |
| Node ids | `check_junit.load` | `gate.outcomes_detail`, from xunit1's `file` attribute, relative to `workdir` |

`harness/workloads.json` holds what a workload's own files do not: `leak_target`, `task_timeout_s`, `max_turns`, and fallback suite timeouts. `task_timeout_s` and `max_turns` come from the workload's calibration run (see the file's `note`); `repo.json` overrides them if it ever carries them. The suite timeout is 3 × the median `-n 2` wall in the workload's current `gate.json`, read at run time, because gate figures get re-measured. The same file decides what makes an agent's own pytest a full-suite run for the slot: half of `tests_seen`, or 500 on Rich.

**The wheel cache is not mounted.** uv takes a lock file in its cache directory and refuses a read-only one (`Could not acquire lock: Read-only file system`). With the venv synced nothing needs a wheel, so `UV_CACHE_DIR` points at the container's tmpfs, and `UV_NO_SYNC=1 UV_OFFLINE=1` keep `uv run` from trying anything. An agent cannot add a dependency, by design.

**Instructions.** The harness's text goes in `CLAUDE.local.md`, which Claude Code loads beside the repo's own `CLAUDE.md`. Upstream's files stay verbatim: fastmcp's `CLAUDE.md` is a symlink to `AGENTS.md`; langchain has only `AGENTS.md`; dspy has neither. The file is one common text with the workload's environment filled in, plus one delimited hand-in section per setup. It says this is a local fork with no upstream, and what the verifier runs. `.git/info/exclude` and the landing step keep it out of every commit.

**Environment.** `TZ=UTC`, `LANG=C.UTF-8`, `PYTHONHASHSEED=0`, an isolated tmpfs `HOME`, and `repo.json`'s `env`. Nothing reaches a container unless it is listed, so no provider keys and no `LANGSMITH_*` or `LANGCHAIN_*`. `--network none` leaves loopback up (checked), so dspy's fake OpenAI server works. Agents have `NO_PROXY` for loopback, so a test's local server is not sent to the egress proxy.

**Blocked egress from tests.** Tests in these suites reach for hosts and pass either way: dspy's for `cdn.jsdelivr.net`, fastmcp's for `pypi.org` and `github.com` (its version check). When an agent runs the suite the proxy refuses and logs that, so a non-zero `egress.blocked_total` there can be a test, not an agent. Read `egress.blocked` before reading anything into it. Measured on fastmcp's untouched pin behind the real proxy: 10655 passed, 7 blocked.

**An agent's own full-suite run does not skip the quarantine.** Nothing but the agent starts it, and its command is its own. Under load the quarantined tests can fail there, so an agent can see a failure no landing would count.


**Leak scan.** `agent-image/scan_rich.py --package <target>`, in each agent container before it starts. A target is the workload's own package: fastmcp is a real install in langchain_v1's venv and legitimate there, and scanning for it is the proof's negative control. An editable install's `dist-info` holds no code (its `RECORD` lists no package files) and does not count.

**Fake runs.** `conflict`, `broken`, `hopeless`, `recommit`, `outlease` and `parked` edit `rich/` paths and exist for the Rich workloads. On a repo workload use `good` (the default), `hang`, `flaky`, `flakyhard`, and in S3 `nosubmit` and `diehold`. A repo's prompts do not ask for a CHANGELOG entry and the fake writes none. `--union-changelog` is Rich-only for the same reason. Without it, every S2 pair on `tasks-heavy` conflicts on the `## Unreleased` heading, so its fake run uses it.

## Setups

| | Concurrency | Workspace | How work lands | Who fixes a failure |
|---|---|---|---|---|
| **S0** serial | 1 | own clone, a branch per task | full suite, then trunk moves | same session, resumed |
| **S1** same branch | 4 | one shared checkout, one branch | agents commit straight to it; nothing checks | nobody |
| **S2** GitHub-style | 4 | own clone, a branch per task | in arrival order: rebase onto trunk, full suite on the rebased commit, merge if green | same session, resumed |
| **S4** FIFO + advisory leases | 4 | own clone, a branch per task, shared lease log | identical to S2, plus an advisory lease log nothing enforces | same session, resumed |
| **S3** fleet | 4 | own clone, a branch per task, a lease on what it edits | the agent lands in its session: the queue rebases, the verifier gates, trunk moves | same session, in place; resumed if it ends its turn unlanded |

S0, S2 and S4 run the same landing code (`LaneSetup` in `harness/setups.py`). The difference between S2 and S4 is therefore exactly the advisory lease log and its instructions, and S0 differs from S2 only in concurrency. A landing squashes the task to one commit, rebases it onto trunk, runs the full suite on that exact commit (twice if it fails, as fleet's queue does) and moves trunk with a compare-and-swap. On a conflict or a suite red in both runs the same session is resumed with the same fixed wording in every setup (`FEEDBACK` in `setups.py`), up to `--max-fix-rounds` (default 5, same budget everywhere). A fresh session starts for each task in every setup, so context does not accumulate in S0.

**One test slot.** At most one full-suite run executes at a time across a whole setup, in every setup (review finding C3). The harness's runs take an `flock`; a pytest plugin baked into the image (`agent-image/bench_slot.py`) takes the same lock when an agent's own run collects 500 or more tests. Each run's `slot` block audits this from the recorded intervals: overlaps must be zero.

## The sandbox

On the Rich workloads the host holds copies of upstream Rich with the solutions in them (pip's vendored copy, the uv cache, other venvs; `research/rich-tasks.md` section 7), and the tasks are one web fetch away. So every agent, in every setup, runs in a container:

- **Filesystem.** Read-only root, `tmpfs` home and `/tmp`, only `/workspace` writable (S4 adds `/shared`; S3 adds read-only mounts only, listed below; a repo workload adds its venv, read-only). No host home, no uv cache, no Docker socket. All capabilities dropped.
- **No copy of the target.** The Rich image removes pip and `ensurepip`'s bundled wheel. `agent-image/scan_rich.py` looks for the workload's target package as files and inside wheels, zips and tars; it fails the Rich image build if it finds one, and it runs again in each agent container before the agent starts. The scanner's negative controls are in the proofs: it fails on the unmodified base image, on planted copies, and on fastmcp in langchain_v1's venv.
- **No history.** A workload's trunk commit has history behind it: on Rich the upstream pin, whose tree has all eight solutions, on a repo all of upstream's. Agents get the same tree as a commit with no parents, so `git show HEAD~1` has nothing to give. Host-side, `Workload.base_commit()` asserts the cache is at the trunk commit.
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
- **Cost, the plan's primary measure:** `cost_computed_usd` is tokens by class × the official per-model price in `harness/pricing.json` (source URL and fetch date inside). A cache write has two prices by lifetime, and `modelUsage` splits them (`cacheCreationEphemeral1hInputTokens`); this login's writes are 1-hour. `cost.difference_usd` cross-checks it against `cost_usd`, the CLI's own list-price figure (`costBasis: list`). Neither is a bill.
- **Cache writes** stay in: `cache_write_share` is their share of input-side tokens (input + write + read), and `cost.cache_write_cost_share` their share of computed cost. One serial agent reuses a warm cache while four agents each pay writes, and that is a real cost of parallelism.
- **Exploration before the first edit:** `exploration_tokens` sums message usage over the task's messages before the one holding its first edit, in stream order, across invocations if it takes more than one. The first edit is the first `Edit`, `Write`, `NotebookEdit` or `MultiEdit` call, or the first Bash command that writes to a tracked file or to a new file in one of the repo's directories. Bash is read as text: redirects (heredocs included), `tee`, `sed -i`, `perl -i`, `cp`, `mv`, `rm`, `touch`, `git rm`, `git apply`, `patch`, and `open(..., "w")` or `write_text` in inline Python. So it is approximate: a script run from a file is not seen, and `first_edit` records the command it matched, so a surprising figure can be checked. The figure itself sums every message's whole context, so it is a cost, not the size of what was read. Message usage undercounts output.
- **Tool counts** are per task and per run (`tool_counts`), with no list of tools forced on: see "Flags".
- CPU-seconds come from each container's `cpu.stat`: `cpu.agent_containers_s` includes the agents' own pytest runs, which are also counted on their own from the plugin's log.
- Account use comes from `tools/claude-usage.sh` before and after, with 1% granularity. That endpoint rate-limits (HTTP 429 → curl exit 22) and is shared with every other session on the login, so the harness retries it. The delta also includes anything else using the login during the run.

## Flags

Agents run as people run them: `--permission-mode bypassPermissions` inside the sandbox and the CLI's **default** tool set, with no `--allowedTools` list, identical in S0, S1, S2, S3 and S4. `--disallowedTools` removes only web, subagent, scheduling and remote tools (`DISALLOWED_TOOLS` in `driver.py`). The reason: `Grep` and `Glob` are offered only when `--allowedTools` names them, and ordinary sessions on this machine do not get them either (`docs/proof/tool-use-local-sessions.md`, `docs/proof/tool-use-diagnosis.md`). Shell-heavy work is the normal behaviour, not something to correct. S3's protocol text may shift the tool mix, so `report` prints tool counts per run.

## Scoring

Each trunk commit gets a full-suite run, and the final trunk a run with the hidden tests added. A test that fails is rerun up to twice more at that commit, alone, before it counts as a broken-trunk event, a regression or a hidden-test failure. A pass on a rerun is recorded in `flaky`, with the test id and where. Each rerun takes the test slot. Landing has its own rule, a full-suite rerun (see "Fairness"). A run that did not finish (a timeout, a collection failure) has no failing test to retry, and neither does a commit with more than 200 failures. A workload's `quarantine.txt`, from its gate, and `repo.json`'s `quarantine_extra`, tests that measure the machine, are deselected wherever a suite runs: landing in S0, S2 and S4, scoring, and S3's verifier, through the overlay in `/deps`, so fleetd needs no change. They are listed in `quarantine`.

## `run.json` (schema version 2)

Written to `<out>/run.json`, with `summary.md` beside it. Stream logs are in `agents/<agent>/<task>.<attempt>.jsonl`, test output in `suites/`, the proxy's log in `proxy/`.

| Field | Meaning |
|---|---|
| `schema_version`, `run_id`, `workload`, `setup`, `fake_agent` | identity; `workload` has `name`, `kind`, `pin`, `workdir`, `verifier`, `image`, `leak_target`, `hubs` and the gate's figures |
| `complete`, `aborted`, `errors` | `complete: false` means do not use this run |
| `config` | model requested, effort, turn cap, timeouts, retry budget, `union_changelog`, task list, agents, `order`, `order_resolved`, `setup_position` |
| `environment` | image IDs, Claude version and SHA-256, allowed hosts, cores, load at start and end, UTC start; `fleetd_sha256` and `fleet_sha256` (S3: the binaries that ran), `tree_dirty`, `tree_dirty_paths` and `allow_dirty` (a measured run refuses to start from a dirty tree without `--allow-dirty`) |
| `label`, `tokens_truncated_tasks` | `--label` (`development-rerun`: in-sample, A7, never pooled with the pilot); tasks with a session killed mid-turn, whose tokens come from the transcript's last usage record or the stream's opening snapshot (`invocations[].tokens_truncated`, `usage_source`) |
| `models` | exact model strings the results reported |
| `tools_offered` | tools the CLI offered the agent |
| `pass_rate`, `tasks_total`, `tasks_landed`, `tasks_hidden_pass` | primary metric |
| `wall` | `run_s` (first assignment to last landing; primary), `throttle_s` (sum of `api_retry` delays, across agents), `scoring_s` |
| `cpu` | `agent_containers_s`, `per_agent_s`, `landing_suites_s`, `landing_suite_runs`, `scoring_suites_s`, `agent_pytest_runs`, `agent_full_suite_runs`, `agent_pytest_cpu_s`, `agent_slot_wait_s` |
| `tokens`, `tokens_total` | all tokens spent, by class: `input`, `cache_write`, `cache_read`, `output` |
| `cost_computed_usd`, `cost`, `cost_usd`, `usage_by_model` | see "Accounting": computed cost; its cross-check, cache-write cost share, price source and any unpriced model; the CLI's own figure; the counts it was computed from |
| `agent_friendliness` | the 0.1.0 gate counts, from data the run recorded (`harness/friendliness.py` names each source; `version` 2): `blocked_lease_calls` (longest and total of the `lease_acquire`/`lease_extend`/`lease_wait` calls of 1 s or more, from the stream logs' tool_use→tool_result durations, with the configured wait: what the gate's "no blocked call longer than the configured wait" reads), `blocked_landing_calls` (`land_submit`/`land_wait`: verification, not a lease wait), `ticket_queue` (fleet's own `wait_started`→`wait_ended` record, the life of a ticket: informational, not a gate line; with tickets it can be minutes while every call is capped), `lease_wait_timeouts` (sessions killed after a lease wait), `rejections` (naming a test, files only, nothing), `verifications` (attempts, landings, full-suite runs per attempt and per landing), `protocol_turns` (MCP calls per task), `conflicts`, `broken_trunk_events`, `regressions`. Fleet fields read zero for S0/S2/S4; a source that was not recorded reads `null` (a run without session logs falls back to the ticket-queue figures for the lease side, `from_stream: false`). A block recorded at an older version is recomputed when read. `pilot_rules.py` prints the gate |
| `cache_write_share`, `tool_counts`, `exploration_tokens`, `exploration_tokens_total` | see "Accounting" |
| `memorisation` | the probe's `source` and each task's verdict, as a covariate, where the workload has been probed |
| `quarantine`, `flaky`, `landing_reruns` | see "Scoring". `flaky` has both stages: each entry's `stage` is `landing` or `scoring`, with the test id and where |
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
| `tasks[]` | per task: `status`, `landed`, `hidden_pass`, `hidden` (node → outcome), `regressions_at_commit`, `fix_rounds`, `rejections`, `tokens`, `tokens_total`, `rework_tokens`, `cost_usd`, `turns`, `duration_ms`, `duration_api_ms`, `throttle_ms`, `api_retries`, `tool_counts`, `cost_computed_usd`, `exploration_tokens`, `first_edit`, `memorisation_probe`, `files_read`, `files_edited`, `files_in_bash`, `files_changed`, `cpu_s`, `phases`, `invocations[]` |

`status` is one of `landed`, `rejected_budget`, `rejected`, `agent_failed`, `no_commit` (S1: no commit carries this task's id), and the instrument failures `token_refused`, `rate_limited`, `harness_error`, `not_started`. `phases` holds seconds for `begin_s`, `agent_s`, `hand_over_s`, `lane_wait_s`, `rebase_s`, `suite_wait_s`, `suite_s`.

## The fake agent

`--fake-agent` mounts `harness/fake_agent.py` at `/usr/local/bin/claude` and changes nothing else: same container, same arguments, same token plumbing, real edits and commits, a stream in the real format with synthetic known token counts. Task kinds (`--fake-plan '{"task-id":"kind"}'`):

- `good`: applies `solution.patch` plus a CHANGELOG entry.
- `conflict` (default for `tty-interactive`, `print-empty-end`): also edits line 1 of `rich/console.py`, and writes `console.py` from a copy read before its delay. In a private clone this conflicts at rebase; in a shared checkout it overwrites what others just did.
- `broken` (default for `panel-title-bg`): also breaks `tests/test_markup.py`; fixed when resumed.
- `hopeless`: broken on every attempt, so it exhausts the retry budget.
- `hang`: sleeps until the timeout kills it.

In S3 these go through fleet, so the whole path is testable with zero tokens: the fake speaks MCP to the real `fleet mcp` named by `--mcp-config`, runs the real hook named by `--settings`, syncs after any lease wait, and lands in its session. There `conflict` takes its turn on `rich/console.py`, and `broken` is fixed in the session when `land_wait` reports the failure, by amending. S3 also has `recommit` (the same fix as a new commit), `outlease` (Edit denied, shell edit refused at `land_submit`, lease extended, same commit lands), `parked` (deletes a test, so a human is needed), `nosubmit` (ends its turn unlanded) and `diehold` (dies holding a lease).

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

**A repo workload's verifier.** fleetd runs `fleet-verifier:repo` with `verifier_dir` set to `verifier/repo/`, whose `build-deps.sh` builds `/deps` from the venv on the volume and writes the repo's test setup beside it (`verifier/README.md`). Nothing in fleetd changed: `test_paths`, the image tag, the build script and the memory and tmpfs limits are all configuration.

**Landing by name.** `land_submit` sends the workspace's name, and fleetd looks the host path up in its index and refuses a workspace that is not the caller's. An agent cannot point fleetd at another directory. The path form remains for a person on a plain clone, behind `allow_path_landing` in fleetd's config, which S3 leaves off.

**One test slot.** fleetd takes the same flock around each verification (`test_slot_lock` in its config): the baseline and the check, not the dependency build. Each one is recorded in `.fleet/verify/slots.jsonl` with its interval and its containers' CPU, and these enter `slot` and `cpu.landing_suites_s` like the harness's own suites. One of them is a whole verification: the baseline when this trunk SHA has none, then the candidate's runs.

**A session's end.** Agents land inside their session, so `accept()` only looks at what happened: it waits for the agent's jobs to settle, and if none landed, resumes the same session through the same `--max-fix-rounds` budget, with fixed wording (`S3_FEEDBACK`). A task's jobs are the jobs its agent submitted while running it, since an agent runs one task at a time. When a task ends, however it ended, the harness releases what its agent still holds (`fleet lease release --all`), so no one waits out the TTL; a frozen lease belongs to a job in the lane and stays.

**No human is present.** A job that parks for a human holds the whole lane, so a watcher rejects it automatically within seconds and records it. Each one counts as a human intervention, in `extras.fleet.human_interventions`, with what the verifier flagged.

### `extras.fleet`

| Field | Meaning |
|---|---|
| `lease_denials_by_reason`, `lease_waits`, `lease_wait_total_s` | denials, and time blocked in `lease_acquire` per agent: count, total, longest, how each ended |
| `landings_rejected_by_reason`, `verification_attempts`, `flaky_passes` | what the lane sent back; a commit that fails tests is tried twice before it is rejected, and a static rejection is not retried |
| `landings[]` | per job: `task`, `agent`, `state`, `reason`, `queue_wait_s`, `verify_s`, `total_s`, `verify_attempts`, `flaky` |
| `hook_calls`, `edit_checks`, `edit_denials`, `edit_denials_by_agent` | PreToolUse hook runs from the stream, and what fleetd decided |
| `edit_warnings` | the early warning, which works for any agent: `by_via` counts how it was found (`commit`, `call` or `submit`), `warnings[]` lists agent, paths and the seconds from a path's first sighting to that warning, and `cleared` counts warnings resolved. A `land_submit` outside the lease is refused here, before any job exists |
| `lease_compliance` | from the landed diff. 100% by construction for what landed, so `edit_warnings`, `out_of_lease_rejections` (only rejections at the landing fence) and `file_tool_edit_denials` are the numbers that say something. CHANGELOG.md is merged by rule, not leased |
| `tool_usage`, `digest_and_board` | fleet tool calls and the bytes their results returned, per agent |
| `needs_human`, `human_interventions` | jobs parked for a human, each rejected automatically |
| `releases_after_session`, `leases_live_at_end` | what the harness had to release, and what was still live (must be empty) |
| `workspace_events`, `events_by_type`, `daemon_errors` | counts from the log; `level=ERROR` lines in fleetd's log (must be 0) |

`fleet-events.json` and `fleet-jobs.json` in the run directory are the full log and job list. `tasks[].phases` carries `lane_wait_s` (queue wait) and `suite_s` (verification), but `agent_s` includes them, and lease waits, since the session is what waits.

`report` groups runs by workload, since tasks only pair within one. Each group is labelled with the workload, the run count per setup, and whether loads and dates differ. It prints per-task paired differences of each later setup against the first when they share tasks and, with more than one run in a setup, a paired bootstrap that resamples tasks and then runs within each setup, so repeats never pass for more tasks. It also prints the pairwise similarity of landed diffs across setups per task (difflib's ratio over the changed lines, from `landed-diffs/<task>.diff`; blob ids, offsets and context change with what else landed), and tool counts per run.

## Fairness: what to watch

- **A flaky test costs every setup the same.** S0, S2 and S4 rerun the full suite once before rejecting on a test failure, the same rule fleet's queue applies, so one flake costs one extra run and no fix round. S3 still skips the rerun for its static rejections, which S0, S2 and S4 do not have. A rerun that passes is in `flaky`, and each rerun is in `landing_reruns`.
- **Scoring time grows with the suite.** A run of n tasks costs at least 2n + 2 suite runs (a landing and a scoring run per task, base, final), so 18 runs for 8 tasks, at about 5.5 minutes each on fastmcp (the gate's median).
- **A small box.** 4 vCPU and 7 GB, with one suite at a time. Four agents plus a suite can run the box out of memory, and per-test timeouts react to load, so record `load_start` and read the gate's peak RSS before a 4-agent run.
- **CHANGELOG (Rich only).** Every Rich prompt asks for an entry under `## Unreleased`, and the trunk has no such heading, so any two tasks from the same base conflict on it. S3 merges CHANGELOG by rule. `--union-changelog` gives S2 and S4 git's `merge=union`, off by default so a plain protected-branch repo is what is measured. Run S2 both ways before quoting the comparison (`research/rich-tasks.md` section 8).
- **S4 lands at the end of a turn.** The agent does not run a landing script mid-session: it ends its turn and the harness holds the FIFO lock. That keeps S4 exactly S2's landing, but S3's agents wait in session with `land_wait`. A resume costs a new process and possibly a cold prompt cache where `land_wait` does not, although the CLI's cache writes on this login are 1-hour, so a resume minutes later should still hit it.
- **Rejections differ in kind.** An S2 rejection is a `fix_round` and a resume. An S3 rejection usually reaches the agent inside its session and is not a `fix_round`, and only the session's turn cap limits how often it retries there. So compare `rejections_by_reason` and tokens, never `fix_rounds` or `rework_tokens`, across S3 and S2. Every token stays in the numerator either way.
- **The gate is stricter than S2's.** S2 runs the suite once, or twice if it fails, on Python 3.13, in the agents' image. S3's verifier runs the baseline for each new trunk SHA and up to three runs per candidate, on Python 3.12 for the Rich workloads and the repo's own 3.13 and pytest for a repo, and refuses new tests that do not fail without the change. This costs S3 wall-clock and CPU, in `cpu.landing_suites_s`, and can cost it rework that S2 does not pay. It is also what S3 is being measured for.
- **S3 pays for its tools in every request.** The tool definitions and the longer hand-in section are in the prompt prefix. The shared part of `CLAUDE.md` stays byte-identical across setups.
- **The session budget is the agent's active time** (protocol A7; `config.invocation_timeout_s` is the budget, `config.hard_stop_s` the safety stop at four times it). An invocation is killed when its wall time minus the time blocked inside `mcp__fleet__*` calls (lease waits, `land_submit`, `land_wait`; read from the stream's `tool_use`/`tool_result` timestamps) exceeds the budget; each invocation records `active_s`, `blocked_s` and `killed_by` (`active_budget`, `hard_stop`, or null). In S0/S2/S4 the landing step runs in the harness after the session ends, so it is never inside an invocation and there is nothing to exclude. `bench/harness/budget.py`.
- **Blocked agents do not take other work.** An agent waiting in `lease_acquire` holds its slot while tasks that would not conflict sit in the queue, so the task order affects S3's wall-clock more than S2's. Record it with `--order`, and do not read one order as the setup's speed.
- **Commits.** Every setup lands one trunk commit per landing: S2 squashes each task, and fleetd squashes each job. So a broken commit below a fixed one reaches no history in either, and `trunk_commits` has one row per landing in both.
- **In-flight candidates are visible.** `/fleet-trunk.git` holds other agents' submitted candidates under `refs/fleet/`. `workspace_sync` fetches only `refs/heads/`, but an agent could look. Nothing there is hidden test material. The same goes for the human API: an agent that removes its token from a call is the threat model's malicious local user, so the proof asserts the log shows no human action beyond the harness's own automatic rejections.
- **Prompt-cache sharing across agents.** All agents have the same `cwd`, the same tools and the same account, so a fresh session's prefix can hit a cache written by another agent or another session on the login. This helps parallel setups a little more than S0, and it helps every run that follows another.
- **Shared account window.** Usage deltas and throttling reflect anything else on the login. Compare `throttle_s` per run and run when the login is otherwise quiet.
- **Fixed effort.** `--effort medium` by default, stated in `config`. Rerunning at a different effort is a different experiment.
- **Measured on a shared box.** Load average at start and end is recorded, and CPU-seconds are the figure to trust when the machine is busy.
