#!/usr/bin/env python3
"""Overlap graph and Amdahl ceiling for a workload, from its reference solutions.

The files come from each task's solution.patch, not from a plan. Imports are read from the pin with
ast, resolving relative and absolute imports of the repo's own package. The schedule model is the one
in bench/tasks/amdahl.py, reused unchanged: 4 agents, exclusive source-file leases held until landing,
one serial landing lane, the best of all start orders.

"Disjoint" (docs/benchmark/plan.md): no shared source files. Files in repo.json's `universal_imports`
(the package root, core settings, an `__init__.py` of exports) do not count. Both import edges to them
and shared edits of them are listed but make no conflict: such a file is expected to merge by rule, so
a real run that serializes on one will show up as lower speedup than this ceiling.

usage: overlap.py <workload> [--landing-s S] [--agents 4] [--minutes 5,10,20] [--check]
--check exits 1 unless there are at least 3 pairs on a hub file and at least 2 disjoint pairs.
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import itertools
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
WORKLOADS = HERE.parent
spec = importlib.util.spec_from_file_location("amdahl", WORKLOADS.parent / "tasks" / "amdahl.py")
amdahl = importlib.util.module_from_spec(spec)
sys.modules["amdahl"] = amdahl
spec.loader.exec_module(amdahl)
DATA = pathlib.Path(__import__("os").environ.get("FLEET_BENCH_DIR", "/mnt/bench/fleet-bench"))


def load_tasks(workload: pathlib.Path) -> list[dict]:
    tasks = []
    for tj in sorted(workload.glob("*/task.json")):
        t = json.loads(tj.read_text())
        patch = (tj.parent / "solution.patch").read_text()
        src = sorted(set(re.findall(r"(?m)^diff --git a/(\S+) b/", patch)))
        lines = sum(1 for l in patch.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---")) and l[1:].strip())
        tasks.append({"id": t["id"], "src": src, "lines": lines})
    return tasks


def show(clone: pathlib.Path, pin: str, path: str) -> str | None:
    p = subprocess.run(["git", "-C", str(clone), "show", f"{pin}:{path}"], capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else None


def module_of(path: str, roots: list[str]) -> str | None:
    for root in roots:
        prefix = root.rstrip("/") + "/" if root not in ("", ".") else ""
        if path.startswith(prefix) and path.endswith(".py"):
            mod = path[len(prefix) : -3].replace("/", ".")
            return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod
    return None


def imports_of(source: str, module: str, is_package: bool) -> tuple[set[str], set[str]]:
    """Dotted names this file imports: (top-level, function-local or TYPE_CHECKING)."""
    top: set[str] = set()
    lazy: set[str] = set()
    pkg = module.split(".") if is_package else module.split(".")[:-1]
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        names: list[str] = []
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = pkg[: len(pkg) - (node.level - 1)]
                base = ".".join(anchor + ([node.module] if node.module else []))
            names = [base] + [f"{base}.{a.name}" for a in node.names]
        else:
            names = [a.name for a in node.names]
        (top if node.col_offset == 0 else lazy).update(names)
    return top, lazy - top


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workload")
    ap.add_argument("--landing-s", type=float)
    ap.add_argument("--agents", type=int, default=4)
    ap.add_argument("--minutes", default="5,10,20")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    root = WORKLOADS / a.workload
    cfg = json.loads((root / "repo.json").read_text())
    tasks = load_tasks(root)
    clone = DATA / "clones" / cfg["clone"]
    roots = cfg.get("package_roots", ["."])
    universal = set(cfg.get("universal_imports", []))
    n = len(tasks)
    w = max(len(t["id"]) for t in tasks)
    landing = a.landing_s if a.landing_s is not None else cfg.get("landing_s_estimate", 300.0)
    print(f"# {cfg['slug']} at {cfg['pin'][:10]}; tasks ({n}): {', '.join(t['id'] for t in tasks)}")
    print(f"# agents={a.agents} landing={landing}s; leases cover source files in solution.patch\n")
    print("## source files and size")
    for t in tasks:
        print(f"{t['id']:<{w}} {t['lines']:>4} lines  {' '.join(t['src'])}")

    mods: dict[str, str] = {}
    for t in tasks:
        for f in t["src"]:
            m = module_of(f, roots)
            if m:
                mods[f] = m

    def edges(x: dict, y: dict) -> list[str]:
        out = []
        for f in x["src"]:
            source = show(clone, cfg["pin"], f)
            if source is None or f not in mods:
                continue
            top, lazy = imports_of(source, mods[f], f.endswith("__init__.py"))
            for g in y["src"]:
                if g == f or g not in mods:
                    continue
                arrow = "->" if mods[g] in top else "~>" if mods[g] in lazy else None
                if arrow:
                    out.append(f"{f.split('/')[-1]}{arrow}{g.split('/')[-1]}" + ("(universal)" if g in universal else ""))
        return out

    conflict: list[set[int]] = [set() for _ in tasks]
    hub_pairs: dict[str, list[tuple[str, str]]] = {}
    disjoint, adjacent = [], []
    print("\n## pairs")
    for i, j in itertools.combinations(range(n), 2):
        x, y = tasks[i], tasks[j]
        common = sorted(set(x["src"]) & set(y["src"]))
        shared = [f for f in common if f not in universal]
        benign = [f.split("/")[-1] for f in common if f in universal]
        imp = edges(x, y) + edges(y, x)
        real_imp = [e for e in imp if "(universal)" not in e]
        if shared:
            conflict[i].add(j)
            conflict[j].add(i)
            for f in shared:
                hub_pairs.setdefault(f, []).append((x["id"], y["id"]))
        else:
            disjoint.append((x["id"], y["id"]))
            if real_imp:
                adjacent.append((x["id"], y["id"]))
        if shared or benign or imp:
            print(f"{x['id']:<{w}} x {y['id']:<{w}}  shared={','.join(s.split('/')[-1] for s in shared) or '-'}  universal={','.join(benign) or '-'}  imports={','.join(sorted(set(imp))) or '-'}")
    strict = [p for p in disjoint if p not in adjacent]
    print(f"\nlease-contending pairs: {sum(len(v) for v in hub_pairs.values())} on {len(hub_pairs)} files")
    for f, pairs in sorted(hub_pairs.items(), key=lambda kv: -len(kv[1])):
        print(f"  {f}: {len(pairs)} pairs: {pairs}")
    print(f"disjoint pairs (no shared source): {len(disjoint)}, of which no import edge either: {len(strict)}")

    mean = sum(t["lines"] for t in tasks) / n
    print("\n## Amdahl ceiling (best case; per-task minutes are ESTIMATES until a calibration run)")
    print(f"{'weighting':<10} {'T':>4} {'serial':>8} {'parallel':>9} {'speedup':>8} {'no-conflict':>12}")
    landing_min = landing / 60
    for name, rel in {
        "uniform": [1.0] * n,
        "affine": [0.5 + 0.5 * t["lines"] / mean for t in tasks],
        "linear": [t["lines"] / mean for t in tasks],
    }.items():
        for m in (float(x) for x in a.minutes.split(",")):
            work = [m * r for r in rel]
            serial = sum(work) + n * landing_min
            span, _ = amdahl.best_makespan(work, conflict, a.agents, landing_min)
            free, _ = amdahl.best_makespan(work, [set() for _ in tasks], a.agents, landing_min)
            print(f"{name:<10} {m:4.0f} {serial:8.1f} {span:9.1f} {serial / span:7.2f}x {serial / free:11.2f}x")
    if a.check:
        hub = max((len(v) for v in hub_pairs.values()), default=0)
        ok = hub >= 3 and len(disjoint) >= 2
        print(f"\nstructure check: {hub} pairs on the busiest hub (need 3), {len(disjoint)} disjoint pairs (need 2): {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
