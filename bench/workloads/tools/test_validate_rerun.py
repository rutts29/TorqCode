#!/usr/bin/env python3
"""Prove validate.py's rerun rule. Exits 1 on any failed check. No containers, no tests are run."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import validate as v

fails = 0


def check(desc: str, ok: bool, detail="") -> None:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}{'' if ok else ' :: ' + str(detail)}")
    fails += not ok


def scenario(*results, static=None):
    """Run the rule against scripted suite results. A result is a list of test failures."""
    log = {"prepare": 0, "labels": []}
    seq = iter(results)

    def prepare():
        log["prepare"] += 1

    def run(label):
        log["labels"].append(label)
        return next(seq)

    passes: list[str] = []
    _, problems = v.run_with_rerun("x", prepare, run, lambda r: (list(r), list(static or [])), passes)
    return log, problems, passes


log, problems, passes = scenario([])
check("a clean run is not rerun", log["labels"] == ["x"] and not problems and not passes, log)

log, problems, passes = scenario(["t failed"], [])
check("a flake passes on the rerun, from a fresh tree, and is recorded",
      log["labels"] == ["x", "x-rerun"] and log["prepare"] == 2 and not problems and passes == ["x"], (log, problems, passes))

log, problems, passes = scenario(["t failed"], ["t failed"])
check("a second failure is a real failure, and is not recorded as passed",
      problems == ["t failed"] and not passes, (problems, passes))

log, problems, passes = scenario(["a"], ["b"], ["c"])
check("there is only one rerun", log["labels"] == ["x", "x-rerun"] and problems == ["b"], log)

log, problems, passes = scenario([], static=["tasks are not independent"])
check("a static problem alone is never rerun", log["labels"] == ["x"] and problems == ["tasks are not independent"], log)

log, problems, passes = scenario(["t failed"], [], static=["tasks are not independent"])
check("a rerun does not clear a static problem", problems == ["tasks are not independent"] and not passes, (problems, passes))

print("ALL RERUN CHECKS PASSED" if not fails else f"{fails} CHECK(S) FAILED")
sys.exit(1 if fails else 0)
