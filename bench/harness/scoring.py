"""Score the trunk a setup produced, in clean networkless containers, the way bench/tasks/validate.sh does.

Every trunk commit gets a full-suite run (broken-trunk events). The final trunk gets every selected
task's hidden tests added and a full-suite run: per task, did its hidden tests pass, and what regressed.

A test that fails is rerun up to two more times at that commit before it counts against anyone, so one
failure under load is not a broken trunk: a pass on a rerun is recorded as `flaky`, with the test id.
"""
from __future__ import annotations

from pathlib import Path

from common import git, hidden_nodes, log
from sandbox import Sandbox
from setups import Setup


# Test configuration an agent could use to change what the scorer's run means. S0, S1, S2 and S4 have no
# verifier by design, so these are reported, not rejected; S3's gate is what rejects them.
TEST_CONFIG = ("conftest.py", "pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
RETRIES = 2
# More failures than this at one commit is not a flake, and the ids would not fit on a command line.
RETRY_MAX_NODES = 200


def _reset(wt: Path, sha: str) -> None:
    git(wt, "checkout", "-q", "-f", "--detach", sha)
    git(wt, "clean", "-qfdx")


def _passing(outcomes: dict) -> set[str]:
    return {n for n, (o, _) in outcomes.items() if o == "passed"}


# A scoring suite that times out is run once more with this many times the timeout (a slow box, not a slow test).
SLOW_FACTOR = 2


class ScoringIncomplete(Exception):
    """A scoring suite timed out twice, the second time at SLOW_FACTOR × the timeout. Nothing about the trunk can be
    concluded from it, so the run is finished with what it has and marked as not usable (protocol A12 item 5: a cut run)."""

    def __init__(self, suite: str, timeouts_s: list[int], exits: list[int]) -> None:
        self.suite, self.timeouts_s, self.exits = suite, timeouts_s, exits
        super().__init__(f"scoring suite {suite} timed out at {timeouts_s[0]}s and again at {timeouts_s[-1]}s (exits {exits})")

    def record(self) -> dict:
        return {"suite": self.suite, "reason": "timeout", "timeouts_s": self.timeouts_s, "exits": self.exits, "detail": str(self)}


def _suite(sandbox, tree: Path, label: str, *nodes: str, extra_targets: tuple[str, ...] = ()):
    """One scoring suite run that is never a timeout: one that times out is run again at SLOW_FACTOR × the timeout,
    and a second timeout raises ScoringIncomplete. Both runs stay in sandbox.suites (the slot audit sees them)."""
    res = sandbox.run_suite(tree, label, *nodes, extra_targets=extra_targets)
    if not res.timed_out:
        return res
    first = res.timeout_s or sandbox.suite_timeout_s
    log(f"scoring: {label} timed out at {first}s (exit {res.exit}); once more at {first * SLOW_FACTOR}s")
    again = sandbox.run_suite(tree, f"{label}-slow", *nodes, extra_targets=extra_targets, timeout_s=first * SLOW_FACTOR)
    if again.timed_out:
        raise ScoringIncomplete(label, [first, first * SLOW_FACTOR], [res.exit, again.exit])
    return again


def confirmed_suite(sandbox, tree: Path, label: str, flaky: list[dict], extra_targets: tuple[str, ...] = ()):
    """One scoring run of the suite. Each failed test gets up to RETRIES more runs at the same commit; a test that
    passes on one of them is flaky, and the result reports it as passed. Exit codes other than 0 and 1 (a collection
    failure) mean pytest did not finish, and no single test can be blamed or excused. A timeout is not such an exit:
    see _suite."""
    res = _suite(sandbox, tree, label, extra_targets=extra_targets)
    failing = set(res.failed_nodes())
    if not failing or res.exit not in (0, 1) or len(failing) > RETRY_MAX_NODES:
        return res
    for attempt in range(1, RETRIES + 1):
        rerun = _suite(sandbox, tree, f"{label}-retry{attempt}", *sorted(failing))
        if rerun.exit not in (0, 1) or not (failing <= rerun.outcomes.keys()):
            # An id pytest could not select (junit rewrites some parametrised names): rerun everything.
            rerun = _suite(sandbox, tree, f"{label}-retry{attempt}-full", extra_targets=extra_targets)
        passed = {n for n in failing if rerun.outcomes.get(n, ("missing", ""))[0] == "passed"}
        for node in sorted(passed):
            flaky.append({"test": node, "at": label, "stage": "scoring", "failed_runs": attempt, "passed_on_rerun": attempt})
            res.outcomes[node] = rerun.outcomes[node]
        failing -= passed
        if not failing:
            res.exit = 0
            break
    return res


def _save_landed_diffs(setup: Setup, run_dir: Path) -> None:
    """Each task's landed diff, for the pairwise similarity in `report`, which runs without trunk.git."""
    out = run_dir / "landed-diffs"
    out.mkdir(exist_ok=True)
    by_task: dict[str, list[str]] = {}
    for c in setup.trunk_commits:
        old = c.get("old") or f"{c['sha']}^"
        by_task.setdefault(c["task"], []).append(git(setup.trunk, "diff", "--no-color", old, c["sha"]).stdout)
    for task, diffs in by_task.items():
        (out / f"{task}.diff").write_text("".join(diffs))


def score(run_dir: Path, setup: Setup, sandbox: Sandbox, tasks: list[dict], records: dict, final_sha: str) -> dict:
    """The scored trunk. When a suite times out twice (ScoringIncomplete) the result is partial: `scoring_incomplete` says
    which suite and why, the trunk commits scored before it are kept, and no task counts as passing its hidden tests."""
    done: dict = {"flaky": [], "commits": []}
    try:
        return _score(run_dir, setup, sandbox, tasks, final_sha, done)
    except ScoringIncomplete as exc:
        log(f"SCORING INCOMPLETE: {exc}")
        return _partial(setup, tasks, final_sha, done, exc.record())


def _partial(setup: Setup, tasks: list[dict], final_sha: str, done: dict, why: dict) -> dict:
    commits = done["commits"]
    per_task = {t["id"]: {"hidden": {}, "hidden_pass": False, "scored": False,
                          "regressions_at_commit": sorted({n for c in commits if c["task"] == t["id"] for n in c["newly_broken"]}),
                          "files_changed": sorted({f for c in commits if c["task"] == t["id"] for f in c["files"]})} for t in tasks}
    return {"scoring_incomplete": why, "final_sha": final_sha, "base_sha": setup.base_sha,
            "base_suite": done.get("base_suite"), "final_suite": None, "suite_green_on_final_with_hidden": None,
            "per_task": per_task, "trunk_commits": commits, "trunk_commits_unscored": len(setup.trunk_commits) - len(commits),
            "broken_trunk_events": sum(not c["green"] for c in commits), "regressions": [], "regressions_count": None,
            "flaky": done["flaky"], "test_config_edits": [], "hidden_apply_errors": {}, "hidden_file_overwritten": [],
            "agent_written_tests": None}


def _score(run_dir: Path, setup: Setup, sandbox: Sandbox, tasks: list[dict], final_sha: str, done: dict) -> dict:
    wt = run_dir / "score"
    wl = sandbox.workload
    git(setup.trunk, "worktree", "add", "-q", "--detach", str(wt), setup.base_sha)
    flaky: list[dict] = done["flaky"]
    base = confirmed_suite(sandbox, wt, "score-base", flaky)
    done["base_suite"] = base.summary()
    if not base.passed:
        raise RuntimeError(f"the base trunk's suite failed: exit {base.exit}")
    base_passing = _passing(base.outcomes)
    log(f"scoring: base trunk {base.summary()['counts']}")

    # Each trunk commit, oldest first. A broken-trunk event is any commit where the suite is not green.
    commits = done["commits"]
    previous = base_passing
    for c in setup.trunk_commits:
        _reset(wt, c["sha"])
        res = confirmed_suite(sandbox, wt, f"score-commit-{c['order']:02d}", flaky)
        now = _passing(res.outcomes)
        newly_broken = sorted(n for n in previous if n not in now and n in base_passing)
        # An S3 job lands an agent's commits as they are, so one landing can be several trunk commits.
        files = (git(setup.trunk, "diff", "--name-only", c["old"], c["sha"]).stdout.split() if c.get("old")
                 else git(setup.trunk, "show", "--name-only", "--format=", c["sha"]).stdout.split())
        commits.append({**c, "files": files, "exit": res.exit, "green": res.passed, "failed": res.failed_nodes()[:50],
                        "failed_count": len(res.failed_nodes()), "newly_broken": newly_broken[:50],
                        "newly_broken_count": len(newly_broken), "cpu_s": round(res.cpu_s, 2), "wall_s": round(res.wall_s, 2)})
        previous = now
    broken = [c for c in commits if not c["green"]]

    # The final trunk, with the hidden tests of every task in this run.
    _reset(wt, final_sha)
    hidden_files = set()
    apply_errors = {}
    overwritten = []
    for t in tasks:
        target = wt / wl.hidden_target(t)
        hidden_files.add(t["hidden_tests"]["file"])
        if target.exists():  # an agent chose the same name; the hidden test is authoritative
            target.unlink()
            overwritten.append(t["hidden_tests"]["file"])
        p = git(wt, "apply", "--whitespace=nowarn", str(wl.task_dir(t["id"]) / "hidden_tests.patch"), check=False)
        if p.returncode != 0:
            apply_errors[t["id"]] = p.stderr[-500:]
    final = confirmed_suite(sandbox, wt, "score-final", flaky, extra_targets=tuple(wl.extra_targets(tasks)))
    git(wt, "reset", "-q", "--hard")
    git(wt, "clean", "-qfdx")

    all_hidden = {n for t in tasks for n in hidden_nodes(t)}
    per_task = {}
    for t in tasks:
        nodes = {n: final.outcomes.get(n, ("missing", ""))[0] for n in hidden_nodes(t)}
        per_task[t["id"]] = {
            "hidden": nodes,
            "hidden_pass": bool(nodes) and all(o == "passed" for o in nodes.values()) and t["id"] not in apply_errors,
            "regressions_at_commit": sorted({n for c in commits if c["task"] == t["id"] for n in c["newly_broken"]}),
            "files_changed": sorted({f for c in commits if c["task"] == t["id"] for f in c["files"]}),
        }

    final_passing = _passing(final.outcomes)
    regressions = sorted(n for n in base_passing if n not in final_passing)
    new_nodes = {n: o for n, (o, _) in final.outcomes.items() if n not in base.outcomes and n not in all_hidden}
    _save_landed_diffs(setup, run_dir)
    return {
        "scoring_incomplete": None,
        "final_sha": final_sha,
        "base_sha": setup.base_sha,
        "base_suite": base.summary(),
        "final_suite": final.summary(),
        "suite_green_on_final_with_hidden": final.passed,
        "per_task": per_task,
        "trunk_commits": commits,
        "broken_trunk_events": len(broken),
        "regressions": regressions[:100],
        "regressions_count": len(regressions),
        "flaky": flaky,
        "test_config_edits": sorted({f"{c['task']}: {f}" for c in commits for f in c["files"] if f.endswith(TEST_CONFIG)}),
        "hidden_apply_errors": apply_errors,
        "hidden_file_overwritten": overwritten,
        "agent_written_tests": {
            "count": len(new_nodes),
            "passed": sum(o == "passed" for o in new_nodes.values()),
            "failed": sum(o in ("failed", "error") for o in new_nodes.values()),
        },
    }
