"""Build /deps: `python -m fleet_verifier.reqs SRC_TREE OUT_DIR` (runs in the networked deps image).

Reads the project's lockfile (poetry.lock) and installs runtime + test dependencies, hash-pinned,
into OUT_DIR with `uv pip install --target`. Wheels only, so no build script from the network runs.
"""
import os
import re
import subprocess
import sys
import tomllib

IMAGE_PROVIDED = {"pytest", "pluggy", "iniconfig", "packaging"}  # the image's own pytest always wins
SKIP_ROOTS = {"black", "mypy", "pre-commit", "pytest-cov", "isort", "flake8", "ruff", "pylint", "tox", "sphinx"}


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _roots(pyproject):
    poetry = pyproject.get("tool", {}).get("poetry", {})
    roots = {norm(n) for n, v in poetry.get("dependencies", {}).items()
             if n != "python" and not (isinstance(v, dict) and v.get("optional"))}
    roots |= {norm(n) for n in poetry.get("dev-dependencies", {})}
    for grp in poetry.get("group", {}).values():
        roots |= {norm(n) for n in grp.get("dependencies", {})}
    for spec in pyproject.get("project", {}).get("dependencies", []):
        roots.add(norm(re.split(r"[ <>=!~;\[(]", spec, maxsplit=1)[0]))
    return roots - SKIP_ROOTS


def _marker(pkg):
    m = pkg.get("markers", "")
    parts = list(m.values()) if isinstance(m, dict) else [m]
    parts = [p for p in parts if "extra ==" not in p]
    return " or ".join(f"({p})" for p in parts if p) if parts else None  # None: optional-extra only


def requirements(pyproject, lock):
    """Return (requirements.txt text, number of packages) for the closure of the project's roots."""
    pkgs = {norm(p["name"]): p for p in lock["package"]}
    todo, seen = list(_roots(pyproject)), set()
    while todo:
        name = todo.pop()
        if name in seen or name in IMAGE_PROVIDED or name not in pkgs:
            continue
        seen.add(name)
        todo.extend(norm(d) for d in pkgs[name].get("dependencies", {}))
    lines = []
    for name in sorted(seen):
        p, marker = pkgs[name], _marker(pkgs[name])
        if marker is None:
            continue
        hashes = " ".join(f"--hash={f['hash']}" for f in p["files"])
        lines.append(f"{name}=={p['version']}" + (f" ; {marker}" if marker else "") + f" {hashes}")
    return "\n".join(lines) + "\n", len(lines)


def main(src, out):
    with open(os.path.join(src, "pyproject.toml"), "rb") as f:
        pyproject = tomllib.load(f)
    lock_path = os.path.join(src, "poetry.lock")
    cmd = ["uv", "pip", "install", "--target", out, "--python", sys.executable, "--no-deps", "--link-mode=copy", "--only-binary", ":all:"]
    if os.path.exists(lock_path):
        with open(lock_path, "rb") as f:
            text, n = requirements(pyproject, tomllib.load(f))
        cmd.append("--require-hashes")
    else:  # no lockfile: resolve from pyproject and say so loudly
        print("fleet-deps: WARNING no poetry.lock, dependencies are NOT pinned", file=sys.stderr)
        text = "\n".join(sorted(_roots(pyproject))) + "\n"
        cmd = [c for c in cmd if c != "--no-deps"]
        n = text.count("\n")
    req = os.path.join(os.environ.get("TMPDIR", "/tmp"), "reqs.txt")
    with open(req, "w") as f:
        f.write(text)
    print(f"fleet-deps: installing {n} packages into {out}", file=sys.stderr)
    subprocess.run([*cmd, "-r", req], check=True, stdout=sys.stderr)
    subprocess.run([sys.executable, "-m", "compileall", "-q", out], check=True, stdout=sys.stderr)
    subprocess.run(["chmod", "-R", "a+rX", out], check=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
