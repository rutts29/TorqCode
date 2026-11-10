# agno: authoring notes for the 8 tasks

Built by a builder agent on 2026-11-10 on the base in `NOTES.md` (pin `f9272ec2dfd7`, venv, selection, gate). Every task comes from a real open feature request in agno-agi/agno, chosen by the coordinator from the search report; every one has a public attempt or a sibling-issue attempt, recorded per task below and in its `task.in.json` (the relaxed rule of 2026-11-10). No spare was used.

Sizes are `behavioural_source_lines` from `make_patches.py` (non-blank changed lines, tests excluded). The validator caps a reference solution at 400 lines; every reference here is under 310. What each task leaves out is named below with its reason.

| order | id | issue | lines | files |
|---|---|---|---|---|
| 1 | steer-run | [#10513](https://github.com/agno-agi/agno/issues/10513) | 305 | 11 |
| 2 | output-parse-error | [#10752](https://github.com/agno-agi/agno/issues/10752) | 148 | 8 |
| 3 | workflow-hooks | [#9298](https://github.com/agno-agi/agno/issues/9298) | 271 | 2 |
| 4 | replay-fixtures | [#8961](https://github.com/agno-agi/agno/issues/8961) | 128 | 4 |
| 5 | background-summary | [#8746](https://github.com/agno-agi/agno/issues/8746) | 170 | 3 |
| 6 | refresh-tools | [#8688](https://github.com/agno-agi/agno/issues/8688) | 133 | 5 |
| 7 | trailing-context | [#9543](https://github.com/agno-agi/agno/issues/9543) | 99 | 8 |
| 8 | multi-workflow-tools | [#9293](https://github.com/agno-agi/agno/issues/9293) | 172 | 1 |

None of the issues has a maintainer comment (the report's finding: agno's core team rarely comments on feature requests), so wherever an issue left a name or shape open, the prompt fixes it, preferring the issue author's own proposal.

## Tasks

### 1. steer-run: steer a running agent or team with new user input (#10513, opened 2026-09-23)

- **Prompt fixes:** the author's design almost entirely (static `Agent.steer` / `asteer` and `Team.steer` / `asteer` returning bool; delivery after the tool batch and before the next request; pending input keeps a finishing run going and overrides `stop_after_tool_call`; atomic take-or-close at finish; `RunSteered` event with message id and content; pluggable in-memory manager). The prompt fixes the manager interface (`open`, `push`, `take(close_if_empty)`, `close`, `set_steering_manager`, `get_steering_manager` in `agno.run.steering`) and that the event classes are `RunSteeredEvent` / `TeamRunSteeredEvent` with `message_id` and `content`.
- **Covers:** Agent and Team (the leader's loop, including tasks mode), run and arun, streaming or not. **Cut:** holding input across a human-in-the-loop pause until `continue_run` (the prompt states that a pause closes the inbox): it needs the pause and continue paths of both Agent and Team to carry an inbox, and it is the least settled part of the issue's design. The issue's own follow-ups (Redis manager, AgentOS route, interfaces) were out of its first PR anyway.
- **Attempts:** PR #10514, open, opened 2026-09-23 by the issue author, one minute after the issue (+1403/-13, Agent and Team). Not read beyond its file list.
- **Tests:** steer from inside a tool (run id from `run_context`) and from inside the scripted model (run id from the `run_response` kwarg the model loop passes); no threads or sleeps.

### 2. output-parse-error: tell the caller when an `output_schema` reply did not parse (#10752, opened 2026-10-02)

- **Prompt fixes:** the issue left the flag name to maintainers and offered both outcomes; the prompt makes one setting `on_output_parse_error = "ignore" | "error" | "raise"` on Agent and Team, the exception `agno.exceptions.OutputParseError(content, schema_name)` with message prefix `Response did not match output_schema '<name>'`, that empty/None replies and dict-schema replies count, that `parse_response=False` disables it, and that the failure goes through normal error handling so `retries` fire.
- **Covers:** Agent run, arun, continue_run, acontinue_run, streaming or not; Team run and arun, streaming or not. **Not covered:** Team `continue_run`, because at the pin a continued team run is never converted to `output_schema` (its run context carries no schema), so there is nothing to fail; the fallback-model side, which the author themself scoped out (#8630).
- **Attempts:** PR #10782, open, opened 2026-10-03 (+1559/-32).
- **Doubtful:** in a streaming run, "raise" mode yields the `RunErrorEvent` and then raises out of the iteration; the prompt states this order explicitly.

### 3. workflow-hooks: Workflow `pre_hooks` / `post_hooks` with continue parity (#9298, opened 2026-08-02)

- **Prompt fixes:** the hook argument set (by name, as Agent hooks, plus `is_continue`), timing on streams (pre before the first step, post after the last event), that post-hooks run on a paused run and again after the continued run, that a rejected continue runs no hooks, that a pre-hook's input change is recorded on `run_output.input` (so a continued run resumes with it), background hooks via `@hook(run_in_background=True)`, check-error propagation, and no new events.
- **Cut:** part 3 of the issue (AgentOS-level `workflow_pre_hooks` / `workflow_post_hooks`, merged at resolution and `from_dict` time): it needs a running AgentOS. Also cut: workflow-agent mode (`agent=`) and background / websocket runs, which go through AgentOS-shaped paths.
- **Attempts:** none for #9298 itself. Its sibling #9084 (Agent/Team continue-run hooks) has PR #9085 (closed, opened 2026-07-21) and PR #9102 (open, opened 2026-07-22); neither touches a workflow file.
- **Probe:** `guessable` (`pre_hooks`, `post_hooks`): the obvious names, fixed by the issue for parity with Agent and Team. Accepted under the README rule.

### 4. replay-fixtures: offline replay fixtures for agent runs (#8961, opened 2026-07-15)

- **Prompt fixes:** the exact JSON keys, the fixture kind string `agno.agent_run_replay`, schema version 1, `producer_version` = `agno.__version__`, what `replay` returns (`RunOutput.from_dict` plus the fixture's messages), the error type `ReplayFixtureError(ValueError)` and when it is raised, `FileNotFoundError` for a missing path, and a `max_bytes` limit on playback.
- **Cut:** recorded-event playback for streaming, the cookbook example, Team/Workflow (the issue's own non-goals). "No credentials" is met by writing no agent or model configuration at all.
- **Attempts:** PR #6338 (maintainer, closed the day it opened, 2026-02-06): capture into a DB table, no playback and no file fixture, a different layer. PR #8092 (merged, opened 2026-05-24) is checkpointing, which the issue cites as complementary.
- **Note:** `run()` already takes `**kwargs`, so on the pin `record_replay_to` is swallowed silently; those tests fail on the missing file (`FileNotFoundError`) or on the missing `replay` method, which `expect_on_trunk` covers.

### 5. background-summary: session summaries in the background (#8746, opened 2026-07-04)

- **Prompt fixes:** an Agent flag `session_summary_in_background` (the issue's first suggestion); the issue's three "maintainer call" points: no summary events when backgrounded, the job re-reads the latest stored session and sets only its summary, sync runs backgrounded too (on `agent.background_executor`) rather than left inline. It adds the wait handles a caller and a test need: `wait_for_session_summaries(timeout)` and `await_session_summaries(timeout)`, returning False on timeout.
- **Covers:** run, arun, continue_run, acontinue_run, streaming or not. **Cut:** Team (the issue is about Agent runs).
- **Attempts:** PR #8762 (closed, opened 2026-07-05, team managers only), PR #9093 (open, opened 2026-07-21, +541/-134).
- **Tests:** the summary model blocks on an event the test opens after it has seen the run complete (bounded at 5 s, so a wrong implementation fails instead of hanging).
- **Reference detail:** the job summarises a copy of the session (the run keeps storing and scrubbing its own) and also sets the summary on the run's live session, so a summary that finishes before the run stores its session is not lost.

### 6. refresh-tools: re-resolve callable tools between model steps (#8688, opened 2026-07-01)

- **Prompt fixes:** the issue named the flag (`refresh_tools_per_step`) and the mechanism (a resolver into the model loop reusing `get_tools` + `determine_tools_for_model`); the prompt fixes the resolver keyword (`tools_resolver` on all four `Model` loop methods), when it is called (before every request but the first), async resolvers, `None` meaning no change, the `cache_callables` interaction, and `add_tool` / `set_tools` during a run.
- **Covers:** run, arun, continue_run, acontinue_run, streaming or not. **Cut:** Team (the issue says optional).
- **Attempts:** PR #8718 (closed, opened 2026-07-02, the author's), PR #9088 (closed, opened 2026-07-21), PR #9089 (open, opened 2026-07-21, a ToolRegistry design); PR #11219 (closed, opened 2026-10-21, for #11218, provider tool search, cross-referenced only); for the overlapping #6299: PR #6784 (open, opened 2026-02-28) and PR #11330 (closed, opened 2026-10-27).

### 7. trailing-context: time and location as a trailing message (#9543, opened 2026-08-13)

- **Departure from the issue:** the issue asks to change the default placement. The pinned tests `tests/unit/{agent,team}/test_datetime_format.py` and `tests/unit/agent/test_location_context.py` assert the lines are in the system message, and a reference solution may not edit pinned tests, so the prompt makes it an opt-in flag `dynamic_context_as_message` on Agent and Team with the default unchanged.
- **Prompt fixes:** the message's role (`user`), exact content (`<dynamic_context>` block), position (just before the user message), and that it is not kept in the run output, the session or later history; serialisation in `to_dict` / `from_dict`.
- **Attempts:** PR #9544, open, opened 2026-08-13 by the issue author (changes the default and edits both pinned test files).
- **Size:** 99 lines over 8 files; this is the real size of the opt-in, not a cut.

### 8. multi-workflow-tools: several WorkflowTools on one agent (#9293, opened 2026-07-31)

- **Prompt fixes:** of the issue's three acceptable APIs, an explicit `tool_name` on `WorkflowTools` (think/analyze renamed with it) plus `MultiWorkflowTools` (dict keys or keys derived from id/name, one shared think/analyze); the workflow's name and description in the run tool's description (the issue's point 3); the name validation rule. A lone `WorkflowTools` keeps its names (backward compatible). `include_tools` / `exclude_tools` are left out of the prompt because they already fail on `WorkflowTools` at the pin (its tools are registered after `Toolkit.__init__` checks the filters).
- **Attempts:** PR #9303, open, opened 2026-08-02 (+325/-39); PR #10859, open, opened 2026-10-06 (generic toolkit name prefix, issue #9408).
- **Probe:** `guessable` (`tool_name`, `MultiWorkflowTools`): both names come from the issue's own list of acceptable APIs. Accepted under the README rule.

## Overlap (`overlap.txt`, landing 157.5 s, the gate's median `-n 2` wall)

- Lease-contending pairs and disjoint pairs are in `overlap.txt`; `--check`: PASS (15 pairs on the busiest hub, 13 disjoint pairs).
- **Doubtful: the hub is too concentrated for the README's guidance.** `libs/agno/agno/agent/agent.py` is touched by 6 tasks (15 pairs) and `agent/_run.py` by 5 (10 pairs), so the Amdahl ceiling with exclusive file leases is 1.33x (uniform) to 1.44x (linear, T=20) against 2.35x-3.60x without conflicts (estimates until calibration). Every Agent option and public method lives in `agent.py`, so any Agent-level request lands there. Only workflow-hooks and multi-workflow-tools stay off the Agent files. If the coordinator wants the README's 3-4 tasks per hub, the candidates to swap out are trailing-context, refresh-tools or background-summary; the spares #9084 / #8370 / #7781 would not help (#9084 and #8370 also edit the Agent run files; #7781 is a new `hooks/audit.py`, which would).
- The reference solutions apply in forward, reverse and shuffled order with the same tree; the shared regions were placed so no two patches touch adjacent lines (checked with `git apply` in both orders after each task, and by validation step 7).

## Memorisation probe (`docs/proof/memorisation-agno/`)

Same model, no repo, no tools, 2026-11-10: 6 `clean`, 2 `guessable` (workflow-hooks, multi-workflow-tools; above), 0 `memorised`. Every task's "exists" answer was UNSURE. The probe ran before steer-run, output-parse-error, background-summary and refresh-tools were widened (Team steering; Team streaming; continue_run paths); their probe descriptions and names did not change, so it was not rerun.

## Workload changes made here

- **`repo.json`:** the selection moved from the command into `env.PYTEST_ADDOPTS` (generated by `selection.py --write`, which now emits it). The command pasted into agents' instructions is now `uv run --no-sync pytest tests/unit` (31 characters instead of 5,142). The word list is identical (checked with `shlex.split`, 94 words). The env reaches every place the suite runs: `gate.exec_in` (gate and validation), `Workload.repo_env` (agent containers and the harness's suites) and `verifier_overlay` -> `build_deps.py` spec env -> the checker's `env_for` (the fleet verifier). One full run on a fresh export of the pin with it, `-n 2`, network off, through `gate.exec_in`: 7,862 passed, 86 skipped, rc 0, 152 s wall, the gate's counts (`addopts-check.txt`); the full validation in `validation-transcript.txt` also ran with it (8,017 tests with all hidden tests). Run here: the gate's environment and validation. Read from the code only, not run: the agent containers (`Workload.agent_env` / `suite_env` -> `repo_env`) and the fleet verifier (`verifier_overlay` -> `build_deps.py` -> `env_for`). `gate.json` still records the old 5,142-character command string, because `gate.py report` was not rerun (the gate's ten runs were made with it). Side effect: an agent's own pytest run of any narrower path in `libs/agno` also gets the ignores and deselects (harmless for a path it names: pytest does not apply `--ignore` to paths given on the command line). The hidden tests sit at the `tests/unit` root and are unaffected.
- **`bench/harness/workloads.json`:** an `agno` entry with **pre-calibration guesses** (task timeout 2900 s, suite timeout 475 s, 60 turns), labelled as such; `workload.load("bench/workloads/agno")` succeeds.
- **The clone at `<data>/clones/agno` was unshallowed** (`git fetch --unshallow`, read-only). `build_trunk.sh` clones it with `--filter=blob:none`, which from a shallow source never finished (over 9 minutes before the timeout); unshallowed, it takes 2 s. `NOTES.md`'s line that the clone is shallow is now stale.

## Tooling notes for the coordinator

- `validate.py --quick --neighbours` passes neighbour test files explicitly, so it bypasses the selection's `--ignore`s: for a task touching `agent/_run.py` it ran `tests/unit/os/*` too. One such run sat at 99% on `tests/unit/os/test_manager.py` with its container 8 minutes old; I stopped it there (I did not see it time out). The record is the full validation in `validation-transcript.txt`, which runs the gate's selection only.
