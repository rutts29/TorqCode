#!/usr/bin/env python3
"""Every name a hidden test relies on must be stated in the task's prompt or exist on trunk.

A correct implementation must not fail a hidden test for guessing a name. For each hidden test
file this collects the names it uses on Rich objects: imported rich names, attribute accesses, and
keyword arguments. A name passes if the prompt mentions it, or if trunk's rich/ already defines
it (grep for the word), or if it is a name of the standard library objects these tests use.

usage: check_interface.py <tasks-dir> <trunk-checkout>
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import sys

# Attributes of the standard library's objects used in the tests (StringIO, os, tempfile, logging,
# datetime, pytest), which neither a prompt nor rich/ has to define.
STDLIB = {
    "StringIO", "BytesIO", "getvalue", "fdopen", "mkstemp", "remove", "path", "name", "write", "read",
    "closed", "mode", "date", "isoformat", "dumps", "loads", "raises", "mark", "skipif", "reason",
    "getLogger", "basicConfig", "Formatter", "LogRecord", "addHandler", "removeHandler", "setFormatter",
    "error", "exception", "INFO", "WARNING", "setattr", "msg", "handleError", "readline", "nt", "time",
    "auto", "tick", "environ", "file", "plain", "spans", "start", "end", "style",
}


def names_used(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text())
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "rich":
            used.update(a.name for a in node.names)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
        elif isinstance(node, ast.Call):
            used.update(k.arg for k in node.keywords if k.arg)
    return used


def main() -> int:
    tasks_dir = pathlib.Path(sys.argv[1])
    trunk = pathlib.Path(sys.argv[2])
    trunk_rich = "\n".join(p.read_text() for p in (trunk / "rich").glob("*.py"))
    failures = 0
    for tj in sorted(tasks_dir.glob("*/task.json")):
        t = json.loads(tj.read_text())
        prompt = (tj.parent / "prompt.md").read_text()
        test_file = trunk / t["hidden_tests"]["file"]
        applied = test_file.exists()
        if not applied:
            subprocess.run(["git", "-C", str(trunk), "apply", str(tj.parent / "hidden_tests.patch")], check=True)
        in_prompt, on_trunk, stdlib, missing = [], [], [], []
        for name in sorted(names_used(test_file)):
            word = re.compile(rf"\b{re.escape(name)}\b")
            if word.search(prompt):
                in_prompt.append(name)
            elif word.search(trunk_rich):
                on_trunk.append(name)
            elif name in STDLIB:
                stdlib.append(name)
            else:
                missing.append(name)
        if not applied:
            test_file.unlink()
        status = "ok" if not missing else "FAIL"
        print(f"  {status}  {t['id']}: {len(in_prompt)} in prompt, {len(on_trunk)} already on trunk, {len(stdlib)} stdlib")
        if missing:
            print(f"        NOT STATED: {missing}")
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
