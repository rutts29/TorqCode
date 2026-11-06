"""Score the trunk a setup produced, in clean networkless containers, the way bench/tasks/validate.sh does.

Every trunk commit gets a full-suite run (broken-trunk events). The final trunk gets every selected
task's hidden tests added and a full-suite run: per task, did its hidden tests pass, and what regressed.
"""
from __future__ import annotations

from pathlib import Path

from common import TASKS_DIR, git, hidden_nodes, log
from sandbox import Sandbox
from setups import Setup


# Test configuration an agent could use to change what the scorer's run means. S0, S1, S2 and S4 have no
# verifier by design, so these are reported, not rejected; S3's gate is what rejects them.
TEST_CONFIG = ("conftest.py", "pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")


def _reset(wt: Path, sha: str) -> None:
    git(wt, "checkout", "-q", "-f", "--detach", sha)
    git(wt, "clean", "-qfdx")


def _passing(outcomes: dict) -> set[str]:
    return {n for n, (o, _) in outcomes.items() if o == "passed"}


def score(run_dir: Path, setup: Setup, sandbox: Sandbox, tasks: list[dict], records: dict, final_sha: str) -> dict:
    wt = run_dir / "score"
    git(setup.trunk, "worktree", "add", "-q", "--detach", str(wt), setup.base_sha)
    base = sandbox.run_suite(wt, "score-base")
    if not base.passed:
        raise RuntimeError(f"the base trunk's suite failed: exit {base.exit}")
    base_passing = _passing(base.outcomes)
    log(f"scoring: base trunk {base.summary()['counts']}")

    # Each trunk commit, oldest first. A broken-trunk event is any commit where the suite is not green.
    commits = []
    previous = base_passing
    for c in setup.trunk_commits:
        _reset(wt, c["sha"])
        res = sandbox.run_suite(wt, f"score-commit-{c['order']:02d}")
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
        target = wt / t["hidden_tests"]["file"]
        hidden_files.add(t["hidden_tests"]["file"])
        if target.exists():  # an agent chose the same name; the hidden test is authoritative
            target.unlink()
            overwritten.append(t["hidden_tests"]["file"])
        p = git(wt, "apply", "--whitespace=nowarn", str(TASKS_DIR / t["id"] / "hidden_tests.patch"), check=False)
        if p.returncode != 0:
            apply_errors[t["id"]] = p.stderr[-500:]
    final = sandbox.run_suite(wt, "score-final")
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
    return {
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
        "test_config_edits": sorted({f"{c['task']}: {f}" for c in commits for f in c["files"] if f.endswith(TEST_CONFIG)}),
        "hidden_apply_errors": apply_errors,
        "hidden_file_overwritten": overwritten,
        "agent_written_tests": {
            "count": len(new_nodes),
            "passed": sum(o == "passed" for o in new_nodes.values()),
            "failed": sum(o in ("failed", "error") for o in new_nodes.values()),
        },
    }
