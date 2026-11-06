#!/usr/bin/env python3
"""Assertions over a pytest --junitxml report, for bench/tasks-heavy/validate.sh.

Adapted from bench/tasks/check_junit.py. One rule differs: these tasks remove whole names and
modules, so a hidden test may fail on trunk because a name is missing, but only if the task's
task.json lists that name as stated in its prompt. A missing helper or fixture is still rejected.

usage:
  check_junit.py clean      <junit.xml>                 every test passed or skipped
  check_junit.py trunk-f2p  <junit.xml> <tasks-dir>     each task's FAIL_TO_PASS fails for
                                                        the stated reason; PASS_TO_PASS passes
  check_junit.py only-own   <junit.xml> <tasks-dir> <id>
        with only <id>'s solution applied (and every task's hidden tests present):
        <id>'s hidden tests pass, every other task's FAIL_TO_PASS still fails,
        and nothing else fails
Exit status 0 = assertion holds. Prints one summary line, plus details on failure.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

# A hidden test that fails for one of these reasons is failing for the wrong
# reason (missing helper, fixture or import), not because the feature is missing.
WRONG_REASON = re.compile(
    r"ImportError|ModuleNotFoundError|NameError|fixture '.*' not found|SyntaxError|IndentationError"
)


def missing_feature_ok(task: dict, detail: str) -> bool:
    """True if every import failure in this detail names something the prompt tells the agent to build."""
    interface = set(task["interface_stated_in_prompt"]) | set(task["missing_modules_allowed_on_trunk"])
    names = re.findall(r"No module named '([\w.]+)'", detail)
    names += re.findall(r"cannot import name '(\w+)' from 'rich", detail)
    if not names:
        return False
    if any(n not in interface for n in names):
        return False
    remainder = re.sub(r"(ModuleNotFoundError|ImportError)", "", detail)
    return not re.search(r"NameError|fixture '.*' not found|SyntaxError|IndentationError", remainder)


def load(junit: str) -> dict[str, tuple[str, str]]:
    """node id -> (outcome, message+text). outcome in passed/failed/error/skipped."""
    out: dict[str, tuple[str, str]] = {}
    for tc in ET.parse(junit).getroot().iter("testcase"):
        cls, name = tc.get("classname", ""), tc.get("name", "")
        parts = cls.split(".")
        # tests.test_mod[.Class] -> tests/test_mod.py[::Class]
        mod_end = next((i for i, p in enumerate(parts) if p.startswith("test_")), len(parts) - 1)
        node = "/".join(parts[: mod_end + 1]) + ".py"
        if not node.startswith("tests/"):  # junit classname is relative to the test package
            node = "tests/" + node
        if parts[mod_end + 1 :]:
            node += "::" + "::".join(parts[mod_end + 1 :])
        node += "::" + name
        outcome, detail = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                outcome = {"failure": "failed"}.get(tag, tag)
                detail = (el.get("message") or "") + "\n" + (el.text or "")
                break
        out[node] = (outcome, detail)
    return out


def tasks(tasks_dir: str) -> dict[str, dict]:
    return {
        json.loads(p.read_text())["id"]: json.loads(p.read_text())
        for p in sorted(pathlib.Path(tasks_dir).glob("*/task.json"))
    }


def summary(res: dict[str, tuple[str, str]]) -> str:
    counts: dict[str, int] = {}
    for o, _ in res.values():
        counts[o] = counts.get(o, 0) + 1
    return " ".join(f"{k}={counts[k]}" for k in sorted(counts))


def first_line(detail: str) -> str:
    for line in detail.splitlines():
        if line.strip():
            return line.strip()[:160]
    return ""


def main() -> int:
    mode, junit = sys.argv[1], sys.argv[2]
    res = load(junit)
    bad = []
    if mode in ("clean", "only-own") and len(res) < 900:
        bad.append(f"only {len(res)} tests in the report; a full Rich suite has more than 900")
    if mode == "clean":
        bad = [f"{n}: {o}: {first_line(d)}" for n, (o, d) in res.items() if o in ("failed", "error")]
    elif mode == "trunk-f2p":
        expected = sum(
            len(t["hidden_tests"]["fail_to_pass"]) + len(t["hidden_tests"]["pass_to_pass"])
            for t in tasks(sys.argv[3]).values()
        )
        if len(res) != expected:
            bad.append(f"{len(res)} hidden tests ran, task.json files declare {expected}")
        for tid, t in tasks(sys.argv[3]).items():
            for f in t["hidden_tests"]["fail_to_pass"]:
                o, d = res.get(f["node"], ("missing", ""))
                if o not in ("failed", "error"):
                    bad.append(f"{tid}: {f['node']} should fail on trunk but is {o}")
                elif WRONG_REASON.search(d) and not missing_feature_ok(t, d):
                    bad.append(f"{tid}: {f['node']} fails for the WRONG reason: {first_line(d)}")
                elif not re.search(f["expect_on_trunk"], d, re.S):
                    bad.append(f"{tid}: {f['node']} failure does not match {f['expect_on_trunk']!r}: {first_line(d)}")
                else:
                    print(f"  ok  {tid:<18} F2P fails on trunk: {f['node'].split('::')[-1]}: {first_line(d)}")
            for n in t["hidden_tests"]["pass_to_pass"]:
                o, d = res.get(n, ("missing", ""))
                if o != "passed":
                    bad.append(f"{tid}: P2P {n} is {o} on trunk: {first_line(d)}")
                else:
                    print(f"  ok  {tid:<18} P2P passes on trunk: {n.split('::')[-1]}")
    elif mode == "only-own":
        all_tasks = tasks(sys.argv[3])
        own = sys.argv[4]
        expected_fail = {
            f["node"] for tid, t in all_tasks.items() if tid != own for f in t["hidden_tests"]["fail_to_pass"]
        }
        own_nodes = [f["node"] for f in all_tasks[own]["hidden_tests"]["fail_to_pass"]] + all_tasks[own][
            "hidden_tests"
        ]["pass_to_pass"]
        for n in own_nodes:
            if res.get(n, ("missing", ""))[0] != "passed":
                bad.append(f"own hidden test {n} is {res.get(n, ('missing',))[0]}: {first_line(res.get(n, ('', ''))[1])}")
        for n, (o, d) in res.items():
            if o in ("failed", "error") and n not in expected_fail:
                bad.append(f"unexpected failure {n}: {first_line(d)}")
        for n in expected_fail:
            if res.get(n, ("missing", ""))[0] not in ("failed", "error"):
                bad.append(f"other task's F2P {n} passes with only {own}'s solution (tasks not independent)")
    else:
        sys.exit(f"unknown mode {mode}")
    print(f"  {summary(res)}")
    for b in bad:
        print(f"  FAIL {b}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
