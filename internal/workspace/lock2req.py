"""poetry.lock -> pinned, hash-checked requirements on stdout. Run as: python3 -I -c SCRIPT TREE.

Embedded in fleet and run by the workspace provider: uv cannot read poetry.lock, and Go's
standard library has no TOML parser. Same closure rule as verifier/fleet_verifier/reqs.py:
start from the project's runtime and dev roots, follow lockfile dependencies, drop packages
that exist only behind an optional extra, and skip developer tooling an agent does not need.
"""
import re
import sys
import tomllib

SKIP_ROOTS = {"black", "mypy", "pre-commit", "pytest-cov", "isort", "flake8", "ruff", "pylint", "tox", "sphinx"}


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def roots(pyproject):
    poetry = pyproject.get("tool", {}).get("poetry", {})
    out = {norm(n) for n, v in poetry.get("dependencies", {}).items()
           if n != "python" and not (isinstance(v, dict) and v.get("optional"))}
    out |= {norm(n) for n in poetry.get("dev-dependencies", {})}
    for grp in poetry.get("group", {}).values():
        out |= {norm(n) for n in grp.get("dependencies", {})}
    for spec in pyproject.get("project", {}).get("dependencies", []):
        out.add(norm(re.split(r"[ <>=!~;\[(]", spec, maxsplit=1)[0]))
    return out - SKIP_ROOTS


def marker(pkg):
    m = pkg.get("markers", "")
    parts = [p for p in (list(m.values()) if isinstance(m, dict) else [m]) if "extra ==" not in p]
    return " or ".join(f"({p})" for p in parts if p) if parts else None  # None: extra-only


tree = sys.argv[1]
with open(tree + "/pyproject.toml", "rb") as f:
    pyproject = tomllib.load(f)
with open(tree + "/poetry.lock", "rb") as f:
    lock = tomllib.load(f)
pkgs = {norm(p["name"]): p for p in lock["package"]}
todo, seen = list(roots(pyproject)), set()
while todo:
    name = todo.pop()
    if name in seen or name not in pkgs:
        continue
    seen.add(name)
    todo.extend(norm(d) for d in pkgs[name].get("dependencies", {}))
for name in sorted(seen):
    p, m = pkgs[name], marker(pkgs[name])
    if m is None:
        continue
    hashes = " ".join(f"--hash={f['hash']}" for f in p["files"])
    print(f"{name}=={p['version']}" + (f" ; {m}" if m else "") + f" {hashes}")
