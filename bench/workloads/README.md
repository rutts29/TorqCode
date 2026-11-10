# Building a benchmark workload

How to build one repo's 8 novel-feature tasks. A builder can follow this without asking anyone. The decisions behind it are in `docs/benchmark/plan.md`; the verifier commands are in `reviews/benchmark-repos-v3-review.md`; the reasoning on memorisation is in `reviews/benchmark-contamination.md`.

Read `bench/workloads/fastmcp/` as the worked example.

## Rules that do not bend

- **Tasks are real.** Every task comes from a real filed issue: an open feature request, or a published security advisory reproduced at a pin before its fix. Never invent one; if a repo cannot supply 8 of real size, stop and tell the coordinator before writing anything (the maintainer, 2026-11-10). The feature must not exist at the pin: grep it. A public attempt (an open or closed PR, code pasted in the issue, a published fix) no longer disqualifies a task: six repos searched on 2026-11-10 had no set of 8 never-attempted requests of real size, and both compared setups run the same model, so what it may remember helps both alike. Record every attempt you find and its date in `task.in.json` (`gh pr list -R <repo> --state all --search "<words> in:title,body"`, the issue's timeline): the write-up states them per task.
- **Tasks are substantial and recent.** Prefer requests filed or discussed in the last six months and changes of 150+ source lines over several files. A task an agent finishes in a few minutes measures nothing.
- **Skip** anything labelled needs-decision or proposal, and anything that needs an OAuth provider, Redis, docker, deno, node or an LLM API.
- **Spec first, then hidden tests from the spec, then the reference solution.** If a test fails against your solution, decide which is wrong by reading the spec; do not fit the test to the code.
- **A hidden test may only rely on what the prompt states or what already exists at the pin.** A correct implementation must never fail for guessing a name.
- **Each task is solvable alone.** No task's result depends on another task's work.
- **GitHub is read-only.** Never open an issue, PR or comment anywhere. Upstream `AGENTS.md` and `CLAUDE.md` stay verbatim.
- **Clones and venvs live on the volume** (`/mnt/bench/fleet-bench`, or `$FLEET_BENCH_DIR`), never in the repo. There, `clones/` holds the clones, and `<repo>/` holds `venv`, `uv-cache`, `base` (the pin), `gate/` (gate runs), `authoring/<id>/` (reference solutions) and `validate/` (validation's work tree and reports). Run one full suite at a time. Check `tools/claude-usage.sh --gate 85` before real-model runs.

## Layout

```
bench/workloads/
  tools/                 everything below
  <repo>/
    repo.json            pin, CI evidence, verifier command, env, hubs
    gate.json            the verifier gate's result (generated)
    quarantine.txt       tests not 5/5 in the gate (generated)
    task_order.txt       task ids in order
    overlap.txt          overlap graph and ceiling (generated)
    validation-transcript.txt
    <task-id>/
      task.in.json       written by hand: issue, novelty evidence, interface, leak tokens, probe
      prompt.md          the spec the agent gets
      hidden_test.py     written from the spec; kept outside the agent's tree
      task.json          generated
      solution.patch     generated: the reference solution, without tests
      hidden_tests.patch generated: creates test_hidden_<id>.py inside repo.json's test_path
```

The per-task files have the same names as `bench/tasks/`, so the harness reads them the same way.

## Steps

### 1. Pin and gate the repo

Fill in `repo.json`. The pin must be a commit where upstream's test jobs **ran** and passed: path filters often skip them and still show green, so read the jobs (`gh api repos/<repo>/actions/runs/<id>/jobs`), and record the run URL.

```sh
docker build -t fleet-bench-base:dev -f bench/workloads/tools/Dockerfile.base bench/workloads/tools
bench/workloads/tools/gate.py sync <repo>        # installs the lock into a venv and wheel cache on the volume
bench/workloads/tools/gate.py run <repo>         # 5 -n 2 and 5 serial full runs, no network, loopback up
bench/workloads/tools/gate.py report <repo>      # wall, CPU, peak memory, quarantine; exit 1 if the gate is not met
```

The environment matters more than it looks. Three things in it failed real tests before they were fixed, and each is now built in: `/tmp` must allow execution (`--tmpfs /tmp` alone is `noexec`, and tests run fake tools from `tmp_path`), the tree must be a git repo (tests call `git rev-parse`), and the venv must be synced with bytecode compiled (it is mounted read-only, so otherwise every process compiles from source and subprocess tests time out). So before quarantining a test that fails in every run, run it alone with a long timeout and read its stderr.

A test can also escape the gate's runs and fail later in validation. Do not waive it: run it repeatedly on the untouched pin and on the solution. If it fails the same on both, add it to `quarantine_extra` in `repo.json` with the reason and rerun `gate.py report`. If it fails only on the solution, the solution is wrong.

**Recorded departures from the review's commands** are kept in `repo.json` under `verifier_departures`, with the reason, and copied into `gate.json`. Today there is one: fastmcp uses `--timeout=30` rather than `--timeout=5`, in every setup, because on 4 shared vCPUs with agents running the 5 s limit measures the machine. A test's own `pytest.mark.timeout` is not changed by the flag. Do not depart from a command without the coordinator's decision.

The gate passes if the median `-n 2` run is at most about 5 minutes on 4 vCPU with agents idle. On a busy box a slow result is an upper bound: rerun when it is quiet before rejecting. A test that failed only under load (for example a `--timeout` hit) is still quarantined, and the report shows its outcomes so you can see why.

### 2. Choose 8 tasks and the overlap, before writing them

Aim for at least 3 pairs on a hub file and at least 2 disjoint pairs. Disjoint means no shared source files. Files listed in `universal_imports` in `repo.json` (the package root, core settings, an `__init__.py` of exports) do not count, either as import edges or as shared edits. Keep the hub to 3 or 4 tasks: with exclusive leases, `n` tasks on one file cap the speedup at 8/`n`.

Size: 60 to 400 changed source lines, usually several files. If a real request is smaller, specify the whole feature properly rather than padding it.

### 3. Build each task

```sh
bench/workloads/tools/new_task.py <repo> <task-id>
```

This makes the task directory and an authoring tree (`<data>/<repo>/authoring/<id>`, the pin as a throwaway git repo).

1. **Read the code** the feature touches. Check what the feature must undo or respect.
2. **Write `prompt.md`**: why it is wanted, what to build, then "Interface the acceptance tests rely on" with names, signatures, defaults, every error type, and exact strings where a test compares strings. Then the same "How to work" section as the examples. No diff, no test code, no hint of what the tests check beyond the behaviour. Say it is a local fork with no upstream.
3. **Write `hidden_test.py`** from the prompt: at least 5 behavioural tests through the public interface. Each must fail on the pin because the feature is missing, so a check that would pass today belongs inside a test that also exercises the feature. A constructor that rejects bad input must first accept good input, or `TypeError` for an unknown keyword passes it vacuously. Do not use `pytest.mark.parametrize`: the harness scores by node id, so loop inside the test. Beware `pytest.raises(TypeError)` around a call using a new keyword: on the pin the unknown keyword raises `TypeError` too, and the test passes vacuously. Build the object outside the `raises`. Tests that start a real server use `pytest.mark.timeout` and loopback only.
4. **Write the reference solution** in the authoring tree, as a maintainer would, using the repo's formatter and linter. If the synced venv has no ruff, run it on the host at the version in the repo's lock, for example `uvx ruff@<version from uv.lock> check <files>`. Copy `hidden_test.py` to `<test_path>/test_hidden_<id_with_underscores>.py` there (`test_path` from `repo.json`, default `tests`) and run it:
   ```sh
   bench/workloads/tools/gate.py exec <repo> --ws <authoring tree> -- sh -c 'uv run --no-sync pytest <test_path>/test_hidden_<id>.py -q -n 0 -p no:cacheprovider'
   ```
5. **Fill in `task.in.json`** (see the examples): `expect_on_trunk` is a regex each test's failure on the pin must match, `interface` lists what the prompt tells the agent to build, `leak` lists tokens that must be absent at the pin (pick distinctive ones; a common word will hit unrelated code), and `probe` holds a description that states behaviour only and names no API, plus the contract's names.
6. **Generate and check:**
   ```sh
   bench/workloads/tools/make_patches.py <repo> <task-id>
   bench/workloads/tools/validate.py <repo> --quick --neighbours --only <task-id>
   ```
   Plain `--quick` runs hidden tests only. `--neighbours` adds the existing test files that import a changed module or are named after one, which catches a reference that breaks what is around it.

Two reference solutions must apply in any order, so do not insert at the same line of a shared file as another task. Real agents will collide; the reference solutions must not.

### 4. Probe

```sh
tools/claude-usage.sh --gate 85
bench/workloads/tools/probe.py --workload bench/workloads/<repo> --out docs/proof/memorisation-<repo>
```

Same model, no repo, no tools. Each task gets two questions: does the library have this, and implement it from memory. The rule was fixed before the first run:

| verdict | meaning | action |
|---|---|---|
| `clean` | not known, names not reproduced | accept |
| `guessable` | not asserted to exist, but the model chose at least half the contract's names unprompted | accept if the names are simply the obvious ones (`stop`); record it. Rename only if the model's whole design matches the contract |
| `memorised` | the model says YES and names at least half | replace the task |

Controls are in `bench/workloads/probe-control/` and `docs/proof/memorisation-control/`: 8 of 8 famous Rich features flagged `memorised`; of 3 invented features, 2 `clean` and 1 `guessable`. Read the transcripts as well as the verdict: an answer that describes a similar existing feature is worth knowing.

### 5. Validate and publish

```sh
bench/workloads/tools/validate.py <repo> | tee bench/workloads/<repo>/validation-transcript.txt
bench/workloads/tools/overlap.py <repo> --check --landing-s <median gate wall> | tee bench/workloads/<repo>/overlap.txt
```

Runs cannot hang: each has a hard timeout enforced inside its container, a run whose report exists gets 60 seconds to exit and is then ended with its report used, and containers are removed when the tool exits. Without `--quick` this runs the full suite about 13 times, so it takes a while, and it must have the box to itself as far as suites go. What it asserts:

1. Trunk builds twice to the same SHA, equal to the pin (or `TRUNK_SHA` if the workload has patches).
2. Trunk's full suite is green, with the quarantine deselected.
3. No feature token is at the pin.
4. Every hidden test is real (the verifier's own anti-vacuity rules, at least 5 per task), and every name it relies on is in the prompt or at the pin. The name check is a word match: it is necessary, not sufficient, so also read each test against its prompt.
5. On trunk every hidden test fails for its stated reason. An import failure counts only for a name the prompt tells the agent to build.
6. Each solution alone passes its own tests, leaves every other task's failing, and keeps the full suite green.
7. All solutions in forward, reverse and shuffled order apply, give the same tree, and pass everything.
8. Each solution is 60 to 400 lines, and the overlap structure holds.

A check that fails on test failures gets one full rerun from a fresh tree, the same rule every setup's landing uses. Both runs are in the transcript, the end of the transcript lists the checks that passed on a rerun, and a second failure is a real failure. Checks that do not depend on a test run are never rerun.

A task that cannot pass is replaced, not waived. List all specs in `docs/benchmark/tasks.md` for the maintainer to spot-check.

## Tools

| tool | what it does |
|---|---|
| `gate.py` | `sync`, `run`, `report`, `exec`: the verifier environment and the gate |
| `new_task.py` | a task directory and an authoring tree |
| `make_patches.py` | `solution.patch`, `hidden_tests.patch`, `task.json` from the authoring tree |
| `build_trunk.sh` | trunk, built twice, compared; failures stop it |
| `check_tests.py` | at least 5 hidden tests per task, none vacuous |
| `check_interface.py` | nothing a hidden test uses is unstated |
| `validate.py` | all assertions above |
| `test_guards.py` | proves the limits on containers: hard timeout, a pytest that never exits, a killed parent |
| `test_validate_rerun.py` | proves the rerun rule |
| `overlap.py` | overlap graph from reference solutions, Amdahl ceiling |
| `probe.py` | the memorisation probe |
