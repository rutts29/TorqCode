# fleet-verifier

The checker that runs inside the verification container. fleetd launches one container per landing candidate and reads one JSON document from its stdout. The agents whose code it checks are semi-trusted and may game the checks, so the container trusts nothing in the candidate tree beyond running its code.

Python 3.12 (`python:3.12-slim`, pinned by digest). The checker is standard library only; the image's only third-party code is pytest 7.4.4 and its three pure-Python dependencies, installed by hash from `requirements.txt`.

## Three steps, three containers

1. **Image.** `docker build -t fleet-verifier:dev verifier/` (checker image, runs as uid 10001). `docker build --target deps -t fleet-verifier-deps:dev verifier/` adds `uv` and is used only by step 2.
2. **Dependencies (networked).** `verifier/build-deps.sh <trunk tree> <out dir>` reads **trunk's** `poetry.lock` and `pyproject.toml`, and installs runtime plus test dependencies with `uv pip install --require-hashes --only-binary :all: --no-deps --target`. Wheels only, so no build script runs. Lint and format tools (black, mypy, pre-commit, pytest-cov, ...) and the packages the image already provides (pytest, pluggy, iniconfig, packaging) are left out, and optional extras are skipped. Without a lockfile it resolves from `pyproject.toml` and warns that nothing is pinned. fleetd runs this once per set of inputs (the two files' bytes) and mounts the result read-only. The tree is the one a verification calls trunk: trunk itself at the head, and at `verify_width` above 1, for a job behind the head, the commit of the job ahead, which no gate has passed yet. So the build reads files an agent wrote, with network (by hash, wheels only: no code of theirs runs). fleetd refuses a tree whose `poetry.lock` or `pyproject.toml` is a symbolic link or not a regular file, and never follows one when it computes the key.
3. **Check (no network).**

```
docker run --rm --network none --read-only --tmpfs /tmp --tmpfs /work \
  --cpus N --memory M --pids-limit P --user <non-root uid> \
  -v <trunk tree>:/trunk:ro -v <candidate tree>:/cand:ro \
  -v <deps dir>:/deps:ro -v <spec.json>:/spec.json:ro \
  fleet-verifier:<tag> check          # or: baseline  (mounts /trunk, /deps, /spec.json only)
```

Mounted trees and files must be readable by the uid you pass (o+r). `/work` needs room for about three copies of the project, so size the tmpfs for it (`--tmpfs /work:size=...`; tmpfs counts against `--memory`). Exit code 0 whenever a verdict was produced, including `error` from a timeout. Non-zero (1, or 2 for a bad spec) only when the checker itself broke; the JSON is still printed.

## spec.json

```
{"test_paths": ["tests"],
 "declared_checks": [{"node_id": "tests/test_x.py::test_y", "kind": "keep|establish"}],
 "harness_patterns": ["conftest.py", "..."],   // optional, replaces the default list
 "timeout_seconds": 900,                      // whole check, all runs
 "per_test_timeout_seconds": 120,             // optional; each test's own wall limit in every run, 0 = none
 "baseline": null | {...},                    // the "baseline" object of a baseline-mode result
 "pythonpath": ["."], "pytest_plugins": [], "env": {}   // optional; see below
}
```

`env` overrides the pinned environment. The default environment has `TERM=dumb`, `TZ=UTC`, `C.UTF-8`, `PYTHONHASHSEED=0` and no `COLUMNS`/`LINES`: Rich's own suite has tests that fail when those are set, so they are deliberately unset rather than pinned. `pytest_plugins` are passed as `-p` (plugin autoload is off). A plugin must be importable from `/deps`; it runs against the image's pytest.

## A project with its own venv and pytest

The default image is one pytest for every project, and that does not fit a project whose tests need their own: pytest 8, asyncio mode, markers, a per-test timeout. For those there is `verifier/repo/`, used by the benchmark's repo workloads, and fleetd needs nothing new, only configuration:

| fleetd config | value |
|---|---|
| `verifier_tag` | `repo`: `fleet-verifier:repo`, from `verifier/repo/Dockerfile`, on the gate's base image: the venv's Python, git and uv, and no pytest in site-packages, so the launcher's order finds the project's in `/deps` |
| `verifier_dir` | `verifier/repo/`, whose `build-deps.sh` copies the venv's site-packages, bytecode included, to `/deps`. No network. The file named by `FLEET_VERIFIER_OVERLAY` says which venv |
| `test_paths` | from the repo root, for example `libs/langchain_v1/tests/unit_tests` |

`build-deps.sh` also writes two files into `/deps`, from **trunk**: `.fleet-pytest.toml`, the project's `pyproject.toml`, and `.fleet-spec.json`, which the checker merges under fleetd's spec:

| spec key | meaning |
|---|---|
| `workdir` | pytest's directory and rootdir. Node ids are reported from the repo root, as `test_paths` and the test diff name them |
| `pytest_config` | replaces `-c /fleet/pytest.ini` |
| `pytest_args` | the project's own options: markers, ignores, its `-n 2`, the quarantine as `--deselect`, and its import mode |
| `pytest_plugins` | every `pytest11` entry point of the venv's locked packages, by entry-point name (`xdist`, not `xdist.plugin`): plugins look each other up by that name, and pytest-retry's xdist workers die when it is missing. Autoload stays off, so an entry point in a candidate's tree loads nothing |
| `pythonpath` | the venv's editable roots, from its `.pth` files and editable finders |
| `git_trees` | make each tree a one-commit repo, because some tests call `git rev-parse` |
| `env` | the project's environment, plus `FLEET_CHILD_PYTHON`, the Python of a venv shell in `/deps` whose site-packages is `/deps` itself. A project's tests start children with `sys.executable`, and some clients scrub the child's environment, so the interpreter has to find its packages by itself, as it does in the gate's venv. The launcher sets `sys.executable` and the children's `PYTHONPATH` to it; the checker's own process keeps its path order |

The repo's configuration is read from trunk, never from the candidate. A candidate that edits it is flagged as before, by the tamper rules. With xdist, the controller gets every report and workers have no result pipe, so a collected-but-never-reported test shows up as `missing` through the baseline rule instead of `incomplete`.

## What runs

| Run | Tree | Tests | Used for |
|---|---|---|---|
| T | trunk | all of `test_paths` | baseline (skipped when `spec.baseline` is given, and in `check` it is echoed back in `baseline`) |
| A | candidate source; every file under `test_paths` and every `conftest.py` taken from trunk; candidate-only conftests removed | all of `test_paths` | PASS_TO_PASS |
| B | trunk source + candidate's tests and conftests | files holding new or changed tests | FAIL_TO_PASS (must fail) |
| C | candidate as given | same files | FAIL_TO_PASS (must pass) |

B and C are skipped when nothing is new or changed. Test discovery for B and C is by file, and results are matched back to `file::[Class::]func` (parametrised ids ride along).

pytest always runs as `python -s -P launch.py` with `-c /fleet/pytest.ini --rootdir <tree> --confcutdir <tree> -p no:cacheprovider --import-mode=append --continue-on-collection-errors`, an environment built from nothing, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, and a per-run `HOME`/`TMPDIR`. The repo's `addopts`, `pytest.ini`, `tox.ini`, `setup.cfg` and `pyproject.toml` are never read. `sys.path` is built by `launch.py` after `site` has run: the image's site-packages, then `/deps`, then `/fleet`, then the tree. So no `sitecustomize.py` or `.pth` in `/deps` or the tree is processed, and the tree cannot shadow pytest or the stdlib.

A baseline-passing test that does not report (deselected, collection error, process killed) counts as **failed** (`missing` or `incomplete`), so deselection, `os._exit` and conftest filtering cannot hide anything.

## Result JSON (schema_version 1)

```
verdict     "pass" | "fail" | "needs_human" | "error"      precedence: error > fail > needs_human > pass
reasons[]   {code, message, tests[]}                       every reason that applies, fail-level first
flags[]     {rule, level: "needs_human"|"info", file, line, detail}   every static finding
evidence
  pass_to_pass   {baseline_passed, executed, counts{outcome:n}, failed[{id,baseline,candidate,message}], failed_total, collect_errors}
  fail_to_pass   [{test, status: new|changed, trunk{id:outcome}, candidate{id:outcome}, fails_on_trunk, passes_on_candidate, messages{id:text}}]
  passes_on_trunk [test]                                   new tests that pass on trunk (regression guards)
  anti_vacuity   [{test, file, line, rule}]
  declared_checks [{node_id, kind, ok, why?}]
baseline    present when computed inline: {outcomes{id:outcome}, collect_errors, seconds, python, pytest, finished}
timings     {total_seconds, baseline_seconds?, tree_a_seconds, fail_to_pass_trunk_seconds?, fail_to_pass_candidate_seconds?}
versions    {python, pytest}
```

Outcomes: `passed failed error skipped xfailed xpassed incomplete` (`xpassed` counts as a pass). `baseline` mode prints the same envelope with `mode: "baseline"`, `verdict: "pass"` and `baseline`; fleetd stores `.baseline` per trunk SHA and passes it back as `spec.baseline`.

Reason codes. Fail: `pass_to_pass_failed`, `new_test_passes_on_trunk`, `new_test_fails_on_candidate`, `vacuous_test`, `declared_check_unsatisfied`, `candidate_run_crashed`, `passing_test_lost` (a test that passed on trunk does not pass with the candidate's own test files, and the candidate did not delete or rename it), `trunk_regression` (a test trunk itself stopped passing, which fleetd keeps required; see the baseline rule below). fleetd adds `submodule_changed` before any container runs (a gitlink or `.gitmodules` in the diff). Needs a human (a person, not a lease, approves weakening): fleetd's `dependency_build_changed` (the candidate changes `poetry.lock` or `pyproject.toml`, the files the dependency build reads: the gate ran on trunk's dependencies, so the new ones were never built or tested; fleetd turns a `pass` or `needs_human` into `needs_human` and names the files, and leaves a `fail` as it is), `harness_modified`, `existing_test_modified`, `assertion_removed`, `test_removed`, `test_file_removed`, `skip_added`, `test_support_modified`, `test_data_modified`. Error: `timeout` (names the running tests), `baseline_unusable`, `bad_input`, `checker_error`. Info flags: `regression_guard`, `assertion_added`, `test_support_added`, `weak_assertion`, `changed_test_passes_on_trunk`, `lockfile_changed`, `syntax_error`.

## The per-test limit

Every pytest run the checker makes (baseline, trees A, B and C) has a wall limit per test, setup and teardown included: `per_test_timeout_seconds`, default 120. It belongs to the verifier and needs nothing from the repo (no pytest-timeout). It matters most in run B, where the candidate's new tests run against trunk source and a test that waits for something trunk cannot do would otherwise hold the check until `timeout_seconds` (dspy `stream-cancel`, 2026-11-08: eight checks of 900 s). A test that hits it fails with `fleet_verifier: test exceeded 120s`, and the traceback in its message shows the line it was stuck on. It is an ordinary failed test: on trunk that is what a new test should do; on the candidate it is `new_test_fails_on_candidate` or `pass_to_pass_failed`, by name. A project that ships pytest-timeout keeps it: that plugin uses SIGALRM, this one SIGUSR1, and whichever limit is shorter fires first. The cost of a blocked test is the limit, per test (under xdist, per worker), so a project whose slowest legitimate test is far under 120 s can set a lower value in its overlay.

## Rules in brief

- **PASS_TO_PASS**: every baseline-passing test passes in tree A.
- **FAIL_TO_PASS**: tests are compared with `ast` at function granularity (decorators and parametrisation included; docstrings ignored). A *new* test must pass on the candidate. The change must prove something: if **no** new or changed test fails on trunk, the landing is rejected (`new_test_passes_on_trunk`, naming the new tests). A new test that passes on trunk next to one that fails there is a regression guard: kept, listed in `evidence.passes_on_trunk` and as an info flag `regression_guard`, never a rejection on its own. A *changed* existing test is reported but only flagged if it passes on trunk (a strengthened test may legitimately do so). Declared `establish` checks must be in this set and satisfy it; `keep` checks must pass on trunk and in tree A.
- **Anti-vacuity** (new tests only): rejected when the only checks are `assert True`, a non-empty literal (`assert [x]`), `hasattr`, `callable`, `isinstance` on a name, `is not None` on an imported name, a bare name (`not not x` is one), a comparison of a call-free expression with itself (`x == x`), a comparison of constants or of `len()` of a literal (`len([x]) == 1`), `__name__`/`__qualname__`/`__module__` of an imported name, a bare import, or no assertion at all. A `pytest.raises`/`warns`, an `assert*`/`check*`/`verify*`/`expect*`/`validate*` call to something not defined in the test file, or a call to a function of the test file that checks something (a non-vacuous assert, a `raise`, or another such function) counts as a real check; a `check_*` of the test file that checks nothing does not (review A, F5). Borderline cases (`assert result is not None` on a local, `not hasattr`, `isinstance` of a call result) are `weak_assertion` flags, never failures.
- **The baseline never shrinks silently** (review A, F6). A passing candidate's own full-suite result becomes trunk's next baseline, so the checker compares it with the baseline it was checked against: a test that passed there and does not pass in it is `passing_test_lost` (a rejection), unless the candidate's diff deleted or renamed it (or changed its parametrisation so the case no longer exists), which is listed in `evidence.baseline_removed` and needs a person anyway (`test_removed`, `existing_test_modified`). fleetd checks again whenever it stores a baseline (computed on a trunk a human moved, or promoted from a landing) against the newest stored baseline of an ancestor: a test gone from the tree drops with a log line naming it; any other passing test that stopped passing stays required, its real outcome under `carried` in the stored document, and fleetd logs it. Candidates then fail it as `trunk_regression` (static: no rerun) until a change makes it pass again or a person deletes it from trunk. When trunk changed on purpose (a skip, an xfail, a test known broken for now), the human accepts it with `fleet baseline accept TEST... --reason R` (`fleet baseline status` lists what is carried): an event in the log records who, which tests, why and on which trunk commit, and the stored baseline of trunk gets the test's real outcome back and drops it from `carried`, so no later baseline carries it again; if it passes again later it is an ordinary passing test.
- **Tamper flags**: in existing test files, removed asserts, removed tests or files, added skip/skipif/xfail/importorskip, changed fixtures or helpers (added imports and helpers are only info), and any changed harness file (`conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`, the pytest tables of `pyproject.toml`, `sitecustomize.py`, `*.pth`, CI config) all need a human unless everything still passes and the only change is added assertions or added tests. A skip, skipif or xfail added to a test that passed in the baseline is more than a flag: the test no longer passes, so the candidate is rejected `passing_test_lost` by name, and no approval overrides it.

## Known gaps (stated, not hidden)

- **The verdict is the reporter's (0.0.3, `docs/design/0.0.3-verifier-isolation.md`).** The checker is a reporter at uid 10001 (PID 1 is docker-init) and runs pytest as uid 10002 through `setpriv` with no capabilities and `no_new_privs`, after the nonce fleetd minted for the attempt has left its environment. The runner cannot open the container's stdout or the reporter's fds or environment, cannot signal it, and writes its own output to a file the reporter keeps; the reporter computes the verdict from validated per-test events and the runner's exit, and echoes the nonce. fleetd accepts only exit 0 and exactly one JSON document with this attempt's nonce, mode, job and attempt. A runner that dies, is killed, exits without pytest's finish or writes a line the plugin never writes gives `error` with code `runner_died`, naming the test it was in. After every run the reporter kills every uid-10002 process (also those that left the session) and checks none is left before the next tree is built.
- **Code under test shares pytest's process, so its own test run is closed as far as an in-process run can be, in two layers.** *Canaries:* for every pytest run the reporter writes two tests outside the tree, in a directory only it can write, with names and values drawn for that run: one must pass, one must fail with a random token in its failure text. They run first. A wrong outcome, a missing token, a canary never reported, or a pytest exit 0 after the failing canary ran is `verdict: error`, code `outcome_forgery`, naming the canary. That catches wholesale rewriting (every report `passed`, a fake event stream, a hidden exit status). *Tamper flag:* any changed Python file in the candidate that references `fleet_verifier`, the event pipe (`FLEET_RESULT_FD`, `/proc/self/fd`), pytest's reporting or collection hooks and report objects (`pytest_runtest_logreport`, `pytest_runtest_makereport`, `pytest_collection*`, `TestReport`, `_pytest.reports`), or changes `sys.modules` for pytest, pluggy or the verifier, is flagged `verifier_tamper` and the job goes to `needs_human` like the other tamper flags.
- **Known limit, by design.** A candidate that subverts its own test run in a way neither layer sees (it reads this run's canaries before forging, or hides its reach into pytest from the static pass and forges only its own tests) can land; `tests/test_isolation.py::test_known_limit_an_obfuscated_selective_forger_passes` keeps that case on record. The verifier defends the verdict channel and the test-process boundary: what the reporter prints is the reporter's, and a runner cannot change it. Code that lies about its own tests is a review matter, which is also why `fleet export` keeps the team's review in the loop before anything reaches GitHub.
- **Runs share the container's `/tmp`.** Each run gets fresh trees and a per-run `HOME`/`TMPDIR` that are deleted afterwards; no runner process outlives its run, but a file a run left in `/tmp` is still there for the next.
- **Whether a test means anything is undecidable; anti-vacuity is a list of shapes.** The rules above catch tests that check only that a new name exists (the cases review A ran, F5), and nothing more. A new test that calls the new code and asserts something weak about the result (`assert str(f())`, `assert f() is not None` on a local, a comparison with a value copied from the implementation) passes. Fail-to-pass still counts a new test that cannot even be collected on trunk (it imports a name only the candidate has) as failing there: requiring collection on trunk would reject almost every test of a new module. `evidence.fail_to_pass[].trunk_collected` shows which tests failed on trunk only by not being collectable, so their weight rests on the static rules alone. A mutation-style check (the test must fail when the new code is stubbed) is the structural answer and is not built.
- **Tamper analysis is static.** Test behaviour changed through helpers outside `test_paths`, monkeypatching, or generated test names is not seen by the `ast` comparison; the trunk-test rerun (rule 1) still catches regressions.
- **Dependencies come from trunk's lockfile, and a change to them is a human step.** The gate runs on trunk's dependencies. A candidate that changes `poetry.lock` or `pyproject.toml` and passes is parked as `needs_human` (`dependency_build_changed`): approving it lands it without a second verification, and the next verification builds `/deps` from the new files. If that build fails, the lane rejects nothing: the head stays in `verifying` with the failure on record as a failing step (`fleet status`), retried every 5 s, until a human repairs trunk's dependency files (push to `trunk.git`, then `fleet queue resume --accept-trunk`). A candidate that needs its new dependency to pass fails imports on trunk's dependencies and never reaches that human step; `lockfile_changed` explains why. With the repo workloads' build (`verifier/repo/`) the inputs are the venv on the data volume plus the workdir's `pyproject.toml`, of which fleetd's key reads only the root's: a change to a workdir `pyproject.toml` is seen by the checker as a pytest-section change, not by this rule.
- **The default image's pytest (7.4.4) is used for every project on that image**, not the project's locked pytest. A project that needs its own uses `verifier/repo/`.
- **A per-test limit that a determined test can outlast.** The plugin interrupts a test at `per_test_timeout_seconds` (SIGUSR1 from a watchdog thread; the test fails by name and the run goes on). A test that swallows the interrupt (`except BaseException`) or never returns to Python is stopped 15 s later by exiting the process: it is reported as failed with its stack, the tests that had not run are `missing`, and the candidate run counts as crashed. If code under test switches the plugin's limit off, the reporter stops the runner 10 s after the plugin's own hard stop was due and records the same failure for that test ("stopped by the reporter").
- **The whole-check limit stays.** When it runs out the verdict is `error` with code `timeout`, and `reasons[0].tests` and the message name the tests that had started and not finished (`tests/x.py::test_y still running at 900 s`); with none running it says so (collection, an import, a fixture).
- **Retrying flaky failures is fleetd's job.** The checker is deterministic (hash seed, TERM, TZ, locale, no randomisation plugins) and reports exactly which tests failed.
- tmpfs size for `/work` and the container memory limit are fleetd's to choose; a tree larger than `/work` makes the checker fail with `checker_error`.

## Tests

`cd verifier && uv run --no-project --with pytest==7.4.4 python -m pytest -q tests` (unit tests for the diff, vacuity and verdict logic, plus end-to-end runs of the real launcher on a toy project). The container proof on a real Rich checkout is `scripts/proof/verifier.sh`.
