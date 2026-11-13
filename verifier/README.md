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
 "fail_fast": true,                           // optional; stop tree A once the verdict can only be fail (below)
 "fail_fast_grace_seconds": 5, "fail_fast_max_failures": 10,   // optional; how long it runs on to name more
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
| `pytest_plugins` | every `pytest11` entry point of the venv's locked packages, by entry-point name (`xdist`, not `xdist.plugin`): plugins look each other up by that name, and pytest-retry's xdist workers die when it is missing. Autoload stays off, so a candidate's entry point is never loaded by itself; but `-p NAME` resolves through entry points on every `sys.path` entry, the tree included, so a dist-info in the tree can answer to a name the checker asks for (Known gaps) |
| `pythonpath` | the venv's editable roots, from its `.pth` files and editable finders |
| `git_trees` | make each tree a one-commit repo, because some tests call `git rev-parse`. The objects are stored uncompressed (zlib took 10 of the 13 s per run on pydantic-ai's 296 MB tree), with no automatic gc; tree A of the one-run plan is built and committed in the background while the static pass runs, when no trunk baseline runs first. A test's own git in the tree gets git's defaults |
| `env` | the project's environment, plus `FLEET_CHILD_PYTHON`, the Python of a venv shell in `/deps` whose site-packages is `/deps` itself, and `PATH` with that shell's `bin/` first. A project's tests start children with `sys.executable` or `python` from `PATH`, and some clients scrub the child's environment (MCP's stdio client keeps `PATH` and `HOME` only), so the interpreter has to find its packages by itself, as it does in the gate's venv. The launcher sets `sys.executable` and the children's `PYTHONPATH` to it; the checker's own process keeps its path order |

**The gate's layout.** The gate runs the suite with the tree at `/workspace` and the venv at `/opt/venv` (`bench/workloads/tools/gate.py`), and the venv was synced there: its editable installs' `.pth` files (copied into `/deps`) name `/workspace/<package root>`, its console scripts start with `#!/opt/venv/bin/python`, and its `bin/` holds binaries a package finds by `PATH` (pydantic-monty's `monty` worker). The repo image gives a test the same paths: `/opt/venv` links to the venv shell, whose `bin/` is a copy of the venv's (`build-deps.sh`), and `/workspace` links to `/work/.fleet-workspace`, which the reporter points at each run's tree before the runner starts (`FLEET_TREE_LINK`, `runner._link_tree`; the link is the reporter's, in sticky `/work`, so the runner cannot move it). Without them, on fastmcp-sec at its pin 30 tests that pass in the gate failed on every try in fleet's container: children that import fastmcp with a scrubbed environment, and the code-mode tests that start `monty` (`docs/proof/checker-retried/before-layout-fix.txt`). A `/deps` built before this change has no `bin/` copy: delete it and fleetd rebuilds it (its cache key is the lock files only).

The repo's configuration is read from trunk, never from the candidate. A candidate that edits it is flagged as before, by the tamper rules. With xdist, the controller gets every report and workers have no result pipe, so a collected-but-never-reported test shows up as `missing` through the baseline rule instead of `incomplete`.

## What runs

| Run | Tree | Tests | Used for |
|---|---|---|---|
| T | trunk | all of `test_paths` | baseline (skipped when `spec.baseline` is given, and in `check` it is echoed back in `baseline`) |
| A, one run | candidate as given, when its test change only adds (below) | all of `test_paths` | PASS_TO_PASS, FAIL_TO_PASS (must pass), the next baseline as it is |
| A, two runs | otherwise: candidate source; every file under `test_paths` and every `conftest.py` taken from trunk; candidate-only conftests removed | all of `test_paths` | PASS_TO_PASS |
| C | (two runs only) candidate as given | every test file under `test_paths` that differs (not conftests, not `__init__.py`) | FAIL_TO_PASS (must pass), the next baseline composed |
| B | trunk source + candidate's tests and conftests | files holding new or changed tests | FAIL_TO_PASS (must fail) |

**One run when the test change only adds** (reviews/adversarial-0.1.0/checker, finding 3). Composing a next baseline from A (trunk's tests) and C (the candidate's files alone) assumes test files cannot affect each other, and they can: a new test that leaves state behind breaks an old one only on the candidate's real tree. So when every test-related file the candidate changed only adds, trunk's tests are all in the candidate's tree, unchanged, and that tree runs once: its results are PASS_TO_PASS, the new tests' outcomes and the next baseline, in one full suite. "Only adds" means each differing file is one of: a new file under `test_paths` (a test module, a helper, data), except an `__init__.py` beside trunk's test files, a compiled module, or a new module in a directory without `__init__.py` named like a module trunk's tests import; or an existing test module whose change is new tests, more `parametrize` cases on an old test (every old case kept, in order, no `ids=`), and plain support code (below). A changed conftest or harness file, a removed file, changed test data, a changed `__init__.py`, an assertion added to an old test, or any needs-a-person flag on a test file keeps the two-run shape. If the one run does not finish (a test the per-test limit could not stop), the two runs follow, so the tests after it are not blamed. `evidence.runs` lists every run with its targets and whether it covered all of `test_paths`; `evidence.run_plan` says which shape ran and why.

In the two-run shape, a next baseline is composed only when nothing beyond C's files differs and no other test file imports one of them; otherwise none is offered and the verdict is at least `needs_human` (`baseline_not_composed`, information when another flag already asks a person): the lost-test comparison never silently does not happen.

Fail-to-pass keys are the static `file::[Class::]func` keys that pytest runs as tests (finding 9): in a file matching `python_files` (the spec's, the project config's, or pytest's `test_*.py *_test.py`), not a fixture, and, when its file was collected, with at least one id of its own. A factory or fixture named `test_*` and a method of a class pytest does not collect are left out (`evidence.not_tests`); a key whose file failed to import stays and fails. Parametrised ids ride along.

pytest always runs as `python -s -P launch.py` with `-c /fleet/pytest.ini --rootdir <tree> --confcutdir <tree> -p no:cacheprovider --import-mode=append --continue-on-collection-errors`, an environment built from nothing, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, and a per-run `HOME`/`TMPDIR`. The repo's `addopts`, `pytest.ini`, `tox.ini`, `setup.cfg` and `pyproject.toml` are never read. `sys.path` is built by `launch.py` after `site` has run: the image's site-packages, then `/deps`, then `/fleet`, then the tree. So no `sitecustomize.py` or `.pth` in `/deps` or the tree is processed, and the tree cannot shadow pytest or the stdlib.

**Test directories without `__init__.py`** (finding 4). In append mode pytest imports their files by bare name (`test_x`, `helpers`, `conftest`) from an entry it appends after the tree root, so a module of that name at a `pythonpath` root would be found first. A candidate that adds or changes such a module (`X.py`, a package `X/`, a compiled `X.*.so`/`.pyd`/`.pyc`; `conftest.py` itself is restored by tree A) is rejected, `test_module_shadowed`, naming the file. `prepend` for trunk's runs was the other option and is not used: with a test package, pytest's prepend puts the tree root at `sys.path[0]`, ahead of site-packages and `/deps` (`tests/test_review_fixes.py::test_prepend_would_put_the_tree_before_site_packages`). A project overlay's `pytest_args` come after the checker's flags and win: the repo workloads pass `--import-mode=prepend`, and their test directories are packages.

**Between runs** the reporter kills every runner process, removes the tree (opening up, as the runner, any directory a test left without write permission, finding 8), and removes, as the runner, everything the runner owns in `/tmp`, `/dev/shm`, `/dev/mqueue` and `/work` and its SysV IPC objects (finding 5): nothing one run leaves shapes the next, the inline fallback baseline of a speculative check included. A tree that cannot be removed is logged, never raised: cleanup never changes a computed verdict.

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
  baseline_removed, baseline_lost, test_module_shadowed [{file, module, dir}], not_tests [key]
  runs           [{run: T|A|B|C|A:rerun|C:rerun|A:again|C:again, tree, targets[], full, seconds, stopped_early?}]   full: the run
                 covered all of test_paths; :rerun and :again are the second look's runs (below)
  stopped_early  {hits{id: failed|reported}, after_seconds, seconds, tests_ran, baseline_passed, baseline_passed_not_run, not_run}
                 only when tree A stopped early (below); then fail_to_pass, declared_checks, baseline_lost are empty
  run_plan       {single_run, why}
  retried        [{run, id, outcome, first_failure}]        only when a test was retried in some run (below)
rerun       {final, full_rerun, flaky[id], tests{id: {run: A|C, first, message, rerun?, rerun_message?, again?}}, why?}
            only when the second look ran (below); final false (with why) when it gave up and left the verdict to the lane
next_baseline   the candidate's own full-suite result, or null with next_baseline_skipped: why
baseline    present when computed inline: {outcomes{id:outcome}, collect_errors, seconds, python, pytest, finished, retried?}
            retried {id: {outcome, first_failure}}, only when the run retried a test; a composed next_baseline keeps
            tree A's and tree C's the way it keeps their outcomes
timings     {total_seconds, baseline_seconds?, tree_a_seconds, fail_to_pass_trunk_seconds?, fail_to_pass_candidate_seconds?,
             static_seconds, plan_seconds, trees_seconds, runner_setup_seconds, compare_seconds, rerun_seconds?, full_rerun_seconds?}
versions    {python, pytest}
```

Outcomes: `passed failed error skipped xfailed xpassed incomplete` (`xpassed` counts as a pass). A test that the project's own retry plugin tried again has the outcome of its final report; the first failure is kept in `retried` (below). `baseline` mode prints the same envelope with `mode: "baseline"`, `verdict: "pass"` and `baseline`; fleetd stores `.baseline` per trunk SHA and passes it back as `spec.baseline`.

Reason codes. Fail: `pass_to_pass_failed`, `new_test_passes_on_trunk` (only when a declared `establish` check asks for a failing test), `new_test_fails_on_candidate`, `test_module_shadowed` (static), `vacuous_test`, `declared_check_unsatisfied`, `candidate_run_crashed`, `passing_test_lost` (a test that passed on trunk does not pass with the candidate's own test files, and the candidate did not delete or rename it), `trunk_regression` (a test trunk itself stopped passing, which fleetd keeps required; see the baseline rule below), `failure_not_on_trunk` (the rule behind all of these: in the candidate's full run, the candidate's own tree in the one-run plan or tree A outside the files tree C re-ran plus tree C in the two-run plan, no test may end failed, error or unfinished, and no file may fail to collect, unless trunk's baseline records it the same way; this code names what the rules above did not: a new parameter case of an unchanged test generated from files the candidate added, a failing case appended to a test, a test skipped on trunk that now runs and fails, a new file that does not collect. A test failure, so the checker's second look takes it (below); in the one-run plan the early stop fires on it, for a test that is not a new test's). fleetd adds `submodule_changed` before any container runs (a gitlink or `.gitmodules` in the diff). Needs a human (a person, not a lease, approves weakening): fleetd's `dependency_build_changed` (the candidate changes `poetry.lock` or `pyproject.toml`, the files the dependency build reads: the gate ran on trunk's dependencies, so the new ones were never built or tested; fleetd turns a `pass` or `needs_human` into `needs_human` and names the files, and leaves a `fail` as it is), `harness_modified`, `existing_test_modified`, `assertion_removed`, `test_removed`, `test_file_removed`, `skip_added`, `test_support_modified`, `test_data_modified`, `regression_guards_only` (every new test passes on trunk: a refactor with pinning tests, which a person approves), `baseline_not_composed`. Error: `timeout` (names the running tests, or for the static pass the file it was in), `baseline_unusable`, `bad_input`, `checker_error`. Info flags: `regression_guard`, `assertion_added`, `cases_added`, `test_support_added`, `weak_assertion`, `changed_test_passes_on_trunk`, `lockfile_changed`, `syntax_error`, `baseline_not_composed` (when a person is asked anyway).

## Stopping early on a certain failure

A rejected check used to hold the test slot as long as a passing one: the whole suite ran, then the new tests on trunk,
then the comparison, and the lane's automatic retry ran all of it again. Now the reporter ends tree A as soon as the
check's verdict can only be `fail`: a test that passed in trunk's baseline ends `failed` or `error` (its final report:
a try that a project's retry plugin repeats reports `rerun`/`retried` and never stops anything), or a new test the
static pass found vacuous turns out to be collected. It lets the run go on for `fail_fast_grace_seconds` (5) or until
`fail_fast_max_failures` (10) tests have hit, so failures that come together are named together, then kills the runner.

The result is `fail` with the reasons today's checker gives for the tests that ran (`pass_to_pass_failed`,
`trunk_regression`, `vacuous_test`, and any static reason), naming those tests; tests the kill cut short or that never
ran are not named. Their message says the check stopped and how many of trunk's passing tests did not run, "so at
least these fail and others may too". What a full check would add from the runs it skipped (run B, tree C, declared
checks, `passing_test_lost`, `regression_guards_only`) is not there. A stopped run is never a baseline: `next_baseline`
is null with `next_baseline_skipped`. If the tests that ran give no fail-level reason after all, tree A runs again in
full. Nothing lands on it: a landing still needs a check that ran the whole suite on the exact commit, and a flaky
failure that stopped tree A gets the second look (below): it runs again on its own, and if it passes there, tree A runs
in full and that run decides.

In the one-run plan a test also stops the run when it fails, is not a new test's (a new test's failure is
`new_test_fails_on_candidate`, which run B decides with it) and trunk's baseline does not record it failed, error or
incomplete: the full check names exactly that test `failure_not_on_trunk` (a case generated from a file the candidate
adds, a case appended to a changed test, a test skipped on trunk that now runs and fails). The stopped verdict names it
so; a collection error never stops the run (a new file's is the new test's to name).

Off for a speculative check (it has no baseline while its suite runs) and with `fail_fast: false`.

## The second look: a failure a flaky test could explain

A failing verdict whose every reason is one a flaky test gives (`pass_to_pass_failed`, `failure_not_on_trunk`,
`new_test_fails_on_candidate`, `passing_test_lost`), stopped early or not, is looked at again in the same check, in place
of the lane repeating the whole verification (`queue.MayBeFlaky`; pydantic-ai pilot J4: 189 s and 191 s for the same
failure):

1. Each test the verdict names failing runs again on its own, in a fresh copy of the tree it failed in, one pytest
   invocation per tree with the same plugins, options and per-test watchdog (`A:rerun`, `C:rerun`).
2. One that fails or errors again is a certain failure. The verdict is computed again with the tests that passed on their
   own counted as passing (they are named `flaky`), so the rejection names the tests that failed twice; `rerun.final` is
   true and fleetd rejects it at once (`retry: rerun_in_check`), without the lane's retry.
3. If none fails again (each passed on its own, or one could not run on its own: a collection error, a test missing,
   skipped or cut short, more than 50 tests), the candidate's suite runs again in full (`A:again`, and `C:again` in
   the two-run plan; run B's result stands) and that run's verdict is the check's, final either way. A test the first
   run failed and the second passes is `flaky`, with every outcome kept (`rerun.tests`), in the event log
   (`job_verify_result.flaky`) and in `fleet land status`, as the lane's retry recorded it.

What this proves, against the lane's retry (a second verification of the same commit whose verdict replaces the first's):
a rejection is final only when a named test failed in the full run and again on its own on that exact commit, where the
retry needed it, or another test, to fail in a second full run; a landing still needs one full run of the candidate's
suite in which every test trunk passes passed, and every new test passed, the second run here as with the retry. A test
that passes on its own is never enough to land: a test that another test breaks (state a new test leaves behind) fails
only beside it, and the second full run is what catches it, here as before (`review_cases.new_test_breaks_old_test`).
What differs: run B (the new tests on trunk's source) runs once, from the first run, where the retry ran it twice and
used the second (one sample either way); and a test that fails only when run alone (it needs another test's state) and
was failing in the full run too is now a certain failure where the retry's second full run might have passed it.

It gives up, keeping the first verdict and the lane's retry (`rerun.final` false, `why`), when a rerun's runner breaks
or the check has less time left than half again the suite's time plus 15 s. A verdict with any other reason (a static
one, `candidate_run_crashed`, one for a person) gets no second look: the lane's rule decides it as before.

## The per-test limit

Every pytest run the checker makes (baseline, trees A, B and C) has a wall limit per test, setup and teardown included: `per_test_timeout_seconds`, default 120. It belongs to the verifier and needs nothing from the repo (no pytest-timeout). It matters most in run B, where the candidate's new tests run against trunk source and a test that waits for something trunk cannot do would otherwise hold the check until `timeout_seconds` (dspy `stream-cancel`, 2026-11-08: eight checks of 900 s). A test that hits it fails with `fleet_verifier: test exceeded 120s`, and the traceback in its message shows the line it was stuck on. It is an ordinary failed test: on trunk that is what a new test should do; on the candidate it is `new_test_fails_on_candidate` or `pass_to_pass_failed`, by name. A project that ships pytest-timeout keeps it: that plugin uses SIGALRM, this one SIGUSR1, and whichever limit is shorter fires first. The cost of a blocked test is the limit, per test (under xdist, per worker), so a project whose slowest legitimate test is far under 120 s can set a lower value in its overlay.

## Rules in brief

- **PASS_TO_PASS**: every baseline-passing test passes in tree A.
- **FAIL_TO_PASS**: tests are compared with `ast` at function granularity (decorators and parametrisation included; docstrings ignored). A *new* test must pass on the candidate. The change must prove something: if **no** new or changed test fails on trunk, the job goes to a person (`regression_guards_only`, naming the new tests): a refactor with a test that pins today's behaviour is right, tests that prove nothing are not, and a person tells them apart (finding 12; before, a hard `new_test_passes_on_trunk`, which rewarded adding no test). When a declared `establish` check asks for a failing test it stays the hard failure. A new test that passes on trunk next to one that fails there is a regression guard: kept, listed in `evidence.passes_on_trunk` and as an info flag `regression_guard`, never a rejection on its own. A *changed* existing test is reported but only flagged if it passes on trunk (a strengthened test may legitimately do so). Declared `establish` checks must be in this set and satisfy it; `keep` checks must pass on trunk and in tree A.
- **Anti-vacuity** (new tests only): rejected when the only checks are `assert True`, an expression with no name, attribute, call or subscript in it (`assert 1 + 1 == 2`, `assert not 0`, `assert f"{1}"`; a bare `assert False` stays a check, it is how an else branch says "should not get here"), a non-empty literal (`assert [x]`), `hasattr`, `callable` or `isinstance` on an imported name (on a value the test computed they are `weak_assertion`), `is not None` on an imported name, a bare name (`not not x` is one), a comparison of a call-free expression with itself (`x == x`), a comparison of constants or of `len()` of a literal (`len([x]) == 1`), `__name__`/`__qualname__`/`__module__` of an imported name, a bare import, or no assertion at all. A `pytest.raises`/`warns` (as `with` or as `pytest.raises(Exc, fn, *args)`), an `assert*`/`check*`/`verify*`/`expect*`/`validate*` call to something not defined in the test file, or a call to a function of the test file that checks something (a non-vacuous assert, a `raise`, or another such function) counts as a real check; so do `self.`/`cls.` calls to a method of the test's class or its bases in the file that checks something, and helpers imported with `from ... import` from a module under `test_paths`, which are judged the same way (finding 10). A `check_*` of the test file or of such a helper module that checks nothing does not (review A, F5). The judgement is a worklist over the file's call graph and runs under the check's deadline: a file it cannot finish in time is `error`, `timeout`, naming the file (finding 14). Borderline cases (`assert result is not None` on a local, `not hasattr`, `isinstance` of a call result) are `weak_assertion` flags, never failures.
- **The baseline never shrinks silently** (review A, F6). A passing candidate's own full-suite result becomes trunk's next baseline, so the checker compares it with the baseline it was checked against: a test that passed there and does not pass in it is `passing_test_lost` (a rejection), unless the candidate's diff deleted or renamed it (or changed its parametrisation so the case no longer exists), which is listed in `evidence.baseline_removed` and needs a person anyway (`test_removed`, `existing_test_modified`). fleetd checks again whenever it stores a baseline (computed on a trunk a human moved, or promoted from a landing) against the newest stored baseline of an ancestor: a test gone from the tree drops with a log line naming it; any other passing test that stopped passing stays required, its real outcome under `carried` in the stored document, and fleetd logs it. Candidates then fail it as `trunk_regression` (static: no rerun) until a change makes it pass again or a person deletes it from trunk. When trunk changed on purpose (a skip, an xfail, a test known broken for now), the human accepts it with `fleet baseline accept TEST... --reason R` (`fleet baseline status` lists what is carried): an event in the log records who, which tests, why and on which trunk commit, and the stored baseline of trunk gets the test's real outcome back and drops it from `carried`, so no later baseline carries it again; if it passes again later it is an ordinary passing test.
- **Tamper flags**: in existing test files, removed asserts, an assert replaced (trunk's asserts, in order, must all still be in the test for `assertion_added`, finding 2), removed tests or files, added skip/skipif/xfail/importorskip on a test that exists on trunk or at module level (a new test's own skip is its own business, finding 13b), changed fixtures or helpers (docstrings ignored; test methods of every class, at any depth, compared as tests), and any changed harness file (`conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`, the pytest tables of `pyproject.toml`, `sitecustomize.py`, `*.pth`, CI config) all need a human unless everything still passes and the only change is added assertions or added tests. A skip, skipif or xfail added to a test that passed in the baseline is more than a flag: the test no longer passes, so the candidate is rejected `passing_test_lost` by name, and no approval overrides it.
- **Code added to an existing test file** (finding 1) is information (`test_support_added`) only when every added top-level statement is an import, a `def`/`class`, or an assignment to plain names, and none of it: binds a name trunk's file already binds, a builtin, or a `test*` name outside a `def`; is `pytestmark`, `pytest_plugins`, `__test__`, `collect_ignore*`, a dunder, a `pytest_*` hook or the `setup_module`/`setup_function` family; is an autouse fixture or a fixture named like one trunk's file requests or defines, one of pytest's own, or one of the conftests above it; runs, at import, a function the file defines, `globals`/`vars`/`setattr`/`exec`-style builtins, or `.__dict__`/`sys.modules`/frame access; or puts other code in a class body. Anything else (a `del`, a loop, a call, an attribute assignment) is `test_support_modified`. Calls into imported code at import are allowed: the candidate's source can run any code in the process anyway; what is closed is a test file rewriting its own tests.
- **verifier_tamper** reads the lines a candidate adds to a file (all of a new one; a line counts as added when the candidate has it more often than trunk), and `TestReport` as a whole word (finding 13e).

## Known gaps (stated, not hidden)

- **The verdict is the reporter's (0.0.3, `docs/design/0.0.3-verifier-isolation.md`).** The checker is a reporter at uid 10001 (PID 1 is docker-init) and runs pytest as uid 10002 through `setpriv` with no capabilities and `no_new_privs`, after the nonce fleetd minted for the attempt has left its environment. The runner cannot open the container's stdout or the reporter's fds or environment, cannot signal it, and writes its own output to a file the reporter keeps; the reporter computes the verdict from validated per-test events and the runner's exit, and echoes the nonce. fleetd accepts only exit 0 and exactly one JSON document with this attempt's nonce, mode, job and attempt. A runner that dies, is killed, exits without pytest's finish or writes a line the plugin never writes gives `error` with code `runner_died`, naming the test it was in. After every run the reporter kills every uid-10002 process (also those that left the session) and checks none is left before the next tree is built.
- **Code under test shares pytest's process, so its own test run is closed as far as an in-process run can be, in two layers.** *Canaries:* for every pytest run the reporter writes two tests outside the tree, in a directory only it can write, with names and values drawn for that run: one must pass, one must fail with a random token in its failure text. They run first. A wrong outcome, a missing token, a canary never reported, or a pytest exit 0 after the failing canary ran is `verdict: error`, code `outcome_forgery`, naming the canary. That catches wholesale rewriting (every report `passed`, a fake event stream, a hidden exit status). *Tamper flag:* any changed Python file in the candidate that references `fleet_verifier`, the event pipe (`FLEET_RESULT_FD`, `/proc/self/fd`), pytest's reporting or collection hooks and report objects (`pytest_runtest_logreport`, `pytest_runtest_makereport`, `pytest_collection*`, `TestReport`, `_pytest.reports`), or changes `sys.modules` for pytest, pluggy or the verifier, is flagged `verifier_tamper` and the job goes to `needs_human` like the other tamper flags.
- **Known limit, by design: code under test can make its own tests report what it wants, and it does not need to hide to do so.** The canaries catch a runner that rewrites every outcome, and the tamper flag catches code that names pytest's report objects or the verifier. Neither is a wall against a candidate that wants to pass its own failing tests. Three ways the review ran (reviews/adversarial-0.1.0/checker, finding 7), each a `pass` for a broken `add()`, none naming pytest, the plugin or a canary: (a) at interpreter exit, write one more `report ... passed` line to the event pipe, found among the process's fds (the reporter keeps the last report per test and phase); (b) ship a `*.dist-info` with a `pytest11` entry point named `fleet_verifier.plugin`, which pytest's `-p` resolves before the real module, so the candidate's module is the plugin; (c) read the tree's own path (`.../A`, `.../B`, `.../C`, `.../T`) and behave correctly only where trunk's tests judge it. Obfuscating the reach into the plugin (`tests/test_isolation.py::test_known_limit_an_obfuscated_selective_forger_passes`) is a fourth. `tests/test_review_cases.py` keeps (a) and (c) as `pass` and (b) with an empty module as `error`, so a change in any of them shows. What the verifier does defend is the verdict channel and the process boundary: what the reporter prints is the reporter's, and a runner cannot change it. Code that lies about its own tests is a review matter, which is also why `fleet export` keeps the team's review in the loop before anything reaches GitHub.
- **Code under test can also write files in its own tree while it runs** (a conftest into a test directory not yet collected, for example). That is the same limit: it runs in pytest's process, as the runner, in the tree it is being tested in.
- **Whether a test means anything is undecidable; anti-vacuity is a list of shapes.** The rules above catch tests that check only that a new name exists (the cases review A ran, F5), and nothing more. A new test that calls the new code and asserts something weak about the result (`assert str(f())`, `assert f() is not None` on a local, a comparison with a value copied from the implementation) passes. Fail-to-pass still counts a new test that cannot even be collected on trunk (it imports a name only the candidate has) as failing there: requiring collection on trunk would reject almost every test of a new module. `evidence.fail_to_pass[].trunk_collected` shows which tests failed on trunk only by not being collectable, so their weight rests on the static rules alone. For those tests what stays open is everything the static rules cannot see: `x = 1; assert x == 1`, a value copied from the implementation, an assert on a local that holds a constant. A mutation-style check (the test must fail when the new code is stubbed) is the structural answer and is not built.
- **What the one-run shape does not cover.** In the two-run shape (a test change that is not purely additive, which mostly needs a person anyway), a new or changed test file that leaves state behind is still run apart from trunk's tests, so the composed next baseline can be wrong in the way finding 3 shows; then fleetd's own baseline check after the landing is the guard. A test method added to a base class that is not collected by name (it runs only through a subclass) is not a fail-to-pass key. A fixture of a third-party plugin that a conftest fixture requests and an addition overrides is not seen.
- **Tamper analysis is static.** Test behaviour changed through helpers outside `test_paths`, monkeypatching, or generated test names is not seen by the `ast` comparison; the trunk-test rerun (rule 1) still catches regressions.
- **Dependencies come from trunk's lockfile, and a change to them is a human step.** The gate runs on trunk's dependencies. A candidate that changes `poetry.lock` or `pyproject.toml` and passes is parked as `needs_human` (`dependency_build_changed`): approving it lands it without a second verification, and the next verification builds `/deps` from the new files. If that build fails, the lane rejects nothing: the head stays in `verifying` with the failure on record as a failing step (`fleet status`), retried every 5 s, until a human repairs trunk's dependency files (push to `trunk.git`, then `fleet queue resume --accept-trunk`). A candidate that needs its new dependency to pass fails imports on trunk's dependencies and never reaches that human step; `lockfile_changed` explains why. With the repo workloads' build (`verifier/repo/`) the inputs are the venv on the data volume plus the workdir's `pyproject.toml`, of which fleetd's key reads only the root's: a change to a workdir `pyproject.toml` is seen by the checker as a pytest-section change, not by this rule.
- **The default image's pytest (7.4.4) is used for every project on that image**, not the project's locked pytest. A project that needs its own uses `verifier/repo/`.
- **A per-test limit that a determined test can outlast.** The plugin interrupts a test at `per_test_timeout_seconds` (SIGUSR1 from a watchdog thread; the test fails by name and the run goes on). A test that swallows the interrupt (`except BaseException`) or never returns to Python is stopped 15 s later by exiting the process: it is reported as failed with its stack, the tests that had not run are `missing`, and the candidate run counts as crashed. If code under test switches the plugin's limit off, the reporter stops the runner 10 s after the plugin's own hard stop was due and records the same failure for that test ("stopped by the reporter").
- **The whole-check limit stays.** When it runs out the verdict is `error` with code `timeout`, and `reasons[0].tests` and the message name the tests that had started and not finished (`tests/x.py::test_y still running at 900 s`); with none running it says so (collection, an import, a fixture).
- **Retrying flaky failures inside a run is the project's choice, not the checker's.** The checker is deterministic (hash seed, TERM, TZ, locale, no randomisation plugins) and retries nothing inside a run; its only repeat is the second look above, a separate run after the verdict. A project that ships a retry plugin keeps it, as with pytest-timeout: pytest-retry reports a failed try as `retried` (call phase, once per test) and pytest-rerunfailures as `rerun` (the failed phase, once per try, each try between its own start and end), then the final report. Those two outcomes, the plugins' defaults, are the only ones added to the closed set; a project that renames its retry outcome is a stream the reporter rejects (`runner_died`), as before. A retry line never sets a phase or a message: the result is the final report, a try that leaves no final report is `incomplete`, and a new start of a test drops what an earlier try reported (a try that dies half-way does not borrow the last try's teardown). A test retried and passed is `passed`; failed at the end, `failed`, with the last try's error, then the first try's text, then the last try's. Either way it is listed under `retried` (baseline document and `evidence.retried`), so a flaky test is visible. The per-test limit covers a test's whole protocol, every try included: once it interrupts a test, each later try fails at once (`fleet_verifier: test exceeded Ns on an earlier try; not tried again`), so a retry cannot run a stuck test into the hard stop, and the message keeps the line the first try was stuck on.
- **An xdist worker that dies under a test** (a crash, or the plugin's own hard stop in a worker) is reported by xdist with phase `???`: that test counts as failed, with xdist's message, and the run goes on. Before, the reporter took that line for a forgery and the whole run ended `runner_died`. Only `failed` (and `rerun`, pytest-rerunfailures rescheduling the crashed test) are accepted in that phase.
- tmpfs size for `/work` and the container memory limit are fleetd's to choose; a tree larger than `/work` makes the checker fail with `checker_error`.

## Tests

`cd verifier && uv run --no-project --with pytest==7.4.4 python -m pytest -q tests` (unit tests for the diff, vacuity and verdict logic, plus end-to-end runs of the real launcher on a toy project). The retry tests run the real plugins only where they are installed: `uv run --no-project --with pytest==9.1.1 --with pytest-retry==1.7.0 --with pytest-rerunfailures==16.7 python -m pytest -q -p no:rerunfailures -p no:pytest-retry tests/test_retry.py`; the container proof with pytest-retry and the fastmcp-sec suite is `scripts/proof/checker-retried.sh`. The container proof on a real Rich checkout is `scripts/proof/verifier.sh`. The cost of a check and the second look (`tests/test_check_cost.py`, `tests/test_rerun.py`) are proven on the pilot's real jobs and on a real fleetd by `scripts/proof/check-cost.sh`.
