#!/usr/bin/env python3
"""Hidden tests must be real: at least 5 per task, each behavioural, none vacuous, none parametrized.

Parametrized node ids are not the ones task.json declares, and the harness scores by node id, so a
parametrized test would be scored as missing. Loop inside the test instead.

Applies the verifier's own anti-vacuity rules (verifier/fleet_verifier/testdiff.py) to the hidden
file, so there is one definition of a vacuous test. `weak` is reported and fails too: a hidden test
is written once and read by nobody at run time, so it can afford a real assertion.

usage: check_tests.py <repo>
"""
import ast
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import gate

sys.path.insert(0, str(gate.WORKLOADS.parent.parent / "verifier"))
from fleet_verifier import testdiff  # noqa: E402

MIN_TESTS = 5


def main() -> int:
    bad = 0
    for tj in sorted((gate.WORKLOADS / sys.argv[1]).glob("*/task.json")):
        d = tj.parent
        source = (d / "hidden_test.py").read_text()
        tree = ast.parse(source)
        imported = testdiff.imported_names(tree)
        helpers = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and not n.name.startswith("test") and testdiff.count_checks(n)}
        tests = testdiff.find_tests(tree.body)
        problems = []
        if "parametrize" in source:
            problems.append("uses pytest.mark.parametrize; loop inside the test instead")
        for name, fn in tests.items():
            verdict, rule, line = testdiff.judge_test(fn, imported, helpers)
            if verdict != "ok":
                problems.append(f"{name}: {verdict} ({rule}, line {line})")
        status = "ok" if len(tests) >= MIN_TESTS and not problems else "FAIL"
        print(f"  {status}  {d.name}: {len(tests)} tests")
        for p in problems:
            print(f"        {p}")
        if status != "ok":
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
