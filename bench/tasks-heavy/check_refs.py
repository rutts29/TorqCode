#!/usr/bin/env python3
"""References from docs/ and examples/ into rich must resolve on trunk.

Run with the venv's python. Checks `from rich.x import y` in examples/*.py, and `automodule`
directives and :class:/:func:/:meth:/:attr: roles in docs/source. A reference that does not resolve
fails only if it did resolve at the pin: a few old docs references were already broken upstream.

usage: check_refs.py <trunk-checkout> <pin-checkout>
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import sys

PROBE = r"""
import importlib, json, sys
out = {}
for ref in json.load(sys.stdin):
    parts = ref.split(".")
    obj = None
    for i in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:i]))
        except ImportError:
            continue
        rest = parts[i:]
        break
    ok = obj is not None
    if ok:
        for r in rest:
            if not hasattr(obj, r):
                ok = False
                break
            obj = getattr(obj, r)
    out[ref] = ok
json.dump(out, sys.stdout)
"""


def references(repo: pathlib.Path) -> set[str]:
    refs: set[str] = set()
    for path in sorted((repo / "examples").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "rich":
                refs.update(f"{node.module}.{a.name}" for a in node.names if a.name != "*")
            elif isinstance(node, ast.Import):
                refs.update(a.name for a in node.names if a.name.split(".")[0] == "rich")
    for path in sorted((repo / "docs" / "source").rglob("*.rst")):
        text = path.read_text()
        refs.update(re.findall(r"automodule:: (rich[\w.]*)", text))
        refs.update(re.findall(r":(?:class|func|meth|attr|mod):`~?(rich[\w.]*)`", text))
    return refs


def resolve(repo: pathlib.Path, refs: set[str]) -> dict[str, bool]:
    out = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=repo, input=json.dumps(sorted(refs)),
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)


def main() -> int:
    trunk, pin = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    refs = references(trunk)
    on_trunk = resolve(trunk, refs)
    at_pin = resolve(pin, refs)
    broken = sorted(r for r, ok in on_trunk.items() if not ok)
    new = [r for r in broken if at_pin.get(r)]
    print(f"  {len(refs)} references; {len(broken)} do not resolve on trunk; {len(new)} of those resolved at the pin")
    for r in broken:
        print(f"    {'NEW ' if r in new else 'old '}{r}")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
