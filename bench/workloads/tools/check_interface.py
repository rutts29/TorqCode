#!/usr/bin/env python3
"""Every name a hidden test relies on must be stated in the task's prompt or exist on trunk.

A correct implementation must not fail a hidden test for guessing a name. Collects imported names,
attribute accesses and keyword arguments from the hidden file, leaving out names the file defines
itself and the attributes of test doubles it builds. A name passes if the prompt mentions it, if it
belongs to the Python standard library or pytest, or if the pin's source has the word. In addition,
`Name.attr` on a class or module imported from the repo is checked against the real object at the pin
in the verifier environment, so a method that does not exist there fails even if the word appears
elsewhere. Attributes of instances cannot be checked this way. So a pass is necessary, not sufficient:
the recipe also requires a read of each test against the prompt.

usage: check_interface.py <repo>
"""
import ast
import importlib
import json
import pathlib
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import gate

# pytest's own surface and the fixtures tests use. Standard library names come from the file's imports.
PYTEST = {"raises", "mark", "fixture", "parametrize", "skipif", "reason", "match", "value", "monkeypatch", "setattr",
          "delattr", "setenv", "delenv", "chdir", "timeout", "readouterr", "out", "err", "caplog", "records", "text"}
DOUBLES = {"SimpleNamespace", "Mock", "MagicMock", "AsyncMock", "NonCallableMock", "PropertyMock"}
BUILTIN_TYPES = (str, bytes, list, dict, set, frozenset, tuple, int, float, BaseException, pathlib.Path)

PROBE = r"""
import importlib, json, sys
missing = []
for module, name, attr in json.loads(sys.argv[1]):
    try:
        obj = getattr(importlib.import_module(module), name) if name else importlib.import_module(module)
    except (ImportError, AttributeError):
        continue  # the task adds it; the prompt check covers it
    fields = getattr(obj, "model_fields", {}) or {}
    annotations = getattr(obj, "__annotations__", {}) or {}
    if not (hasattr(obj, attr) or attr in fields or attr in annotations):
        missing.append([module, name, attr])
print(json.dumps(missing))
"""


def names_used(source: str) -> set[str]:
    used: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            used.update(a.name for a in node.names)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
        elif isinstance(node, ast.Call):
            used.update(k.arg for k in node.keywords if k.arg)
    return used


def names_defined(source: str) -> set[str]:
    """Names the test file gives a meaning to itself: its helpers, their parameters and attributes."""
    defined: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            defined.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            defined.add(node.attr)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in DOUBLES:
            defined.update(k.arg for k in node.keywords if k.arg)
    return defined


def stdlib_names(source: str) -> set[str]:
    """Attributes of the standard library modules and classes this file imports, and of builtin types."""
    names: set[str] = set()
    for t in BUILTIN_TYPES:
        names |= set(dir(t))
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            pairs = [(a.name, None) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            pairs = [(node.module, a.name) for a in node.names]
        else:
            continue
        for module, item in pairs:
            if module.split(".")[0] not in sys.stdlib_module_names:
                continue
            try:
                obj = importlib.import_module(module)
            except ImportError:
                continue
            names |= set(dir(obj))
            for member in vars(obj).values():  # socket.socket().settimeout, threading.Thread().join
                if isinstance(member, type):
                    names |= set(dir(member))
            value = getattr(obj, item, None) if item else None
            if value is not None:
                names |= set(dir(value))
    return names


def attributes_on_imports(source: str) -> list[list]:
    """[module, imported name or "", attr] for every `Name.attr` on something imported from outside
    the standard library and pytest. Inherited and pydantic-field attributes are resolved at the probe."""
    imported: dict[str, list[str]] = {}
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            root = node.module.split(".")[0]
            if root in sys.stdlib_module_names or root in ("pytest", "_pytest"):
                continue
            for a in node.names:
                imported[a.asname or a.name] = [node.module, a.name]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in imported:
            entry = imported[node.value.id] + [node.attr]
            if entry not in found:
                found.append(entry)
    return found


def main() -> int:
    repo = sys.argv[1]
    cfg = gate.load(repo)
    clone = gate.DATA / "clones" / cfg["clone"]
    grep = lambda word: subprocess.run(  # noqa: E731
        ["git", "-C", str(clone), "grep", "-q", "-w", "-F", word, cfg["pin"], "--", "*.py"]
    ).returncode == 0
    failures = 0
    for tj in sorted((gate.WORKLOADS / repo).glob("*/task.json")):
        d = tj.parent
        prompt = (d / "prompt.md").read_text()
        in_prompt, on_pin, stdlib, missing = [], [], [], []
        source = (d / "hidden_test.py").read_text()
        known = stdlib_names(source) | PYTEST
        for name in sorted(names_used(source) - names_defined(source)):
            if re.search(rf"\b{re.escape(name)}\b", prompt):
                in_prompt.append(name)
            elif name in known:
                stdlib.append(name)
            elif grep(name):
                on_pin.append(name)
            else:
                missing.append(name)
        triples = attributes_on_imports(source)
        if triples:
            p = gate.exec_in(cfg, gate.DATA / repo / "base",
                             f"PYTHONDONTWRITEBYTECODE=1 /opt/venv/bin/python -c {shlex.quote(PROBE)} {shlex.quote(json.dumps(triples))}", timeout=120)
            if p.returncode != 0:
                missing.append(f"(could not check attributes at the pin: {p.stderr.strip()[-200:]})")
            else:
                for module, name, attr in json.loads(p.stdout.strip().splitlines()[-1]):
                    if not re.search(rf"\b{re.escape(attr)}\b", prompt):
                        missing.append(f"{name or module}.{attr} (no such attribute at the pin)")
        status = "ok" if not missing else "FAIL"
        print(f"  {status}  {d.name}: {len(in_prompt)} in prompt, {len(on_pin)} already on trunk, {len(stdlib)} stdlib or pytest")
        if missing:
            print(f"        NOT STATED: {missing}")
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
