#!/usr/bin/env python3
"""Overlap graph and Amdahl ceiling for a set of reverse-PR benchmark tasks.

Reads task definitions (files touched upstream, behavioural line counts) from
pool.json, or from bench/tasks/*/task.json with --tasks-dir. Prints:

  1. pairwise Jaccard overlap on source files, and on source + test files;
  2. which pairs contend for an exclusive file lease;
  3. import-level adjacency between the tasks' source modules (parsed from a
     Rich checkout with ast; top-level imports and function-local imports);
  4. the best-case makespan of N agents vs one agent, i.e. the speedup ceiling.

Schedule model (best case, stated so it can be argued with):
  - each task i takes W_i minutes of agent work; agents never fail or retry;
  - a task holds exclusive leases on its files from start until its landing
    completes, so two tasks that share a file never overlap in time;
  - landing is one serial lane; each landing costs L seconds (one suite run);
  - serial setup S0: one agent does the tasks back to back, landing each
    (sum W_i + n*L);
  - parallel: N agents; we try every start order of the tasks (n! orders) and
    start each task as early as an agent is free and its conflicting tasks have
    landed; the lane is assigned in start order (pessimistic by at most a few
    L, negligible when L << W). The minimum over orders is the ceiling.

usage:
  amdahl.py --select id1,id2,... [--repo RICH_CHECKOUT] [--agents 4]
            [--landing-s 9.5] [--minutes 5,10,20] [--leases src|src+tests]
  amdahl.py --tasks-dir bench/tasks ...
"""
from __future__ import annotations

import argparse
import ast
import itertools
import json
import pathlib
import sys


def load_pool(path: pathlib.Path, select: list[str]) -> list[dict]:
    pool = {c["id"]: c for c in json.loads(path.read_text())["candidates"]}
    missing = [s for s in select if s not in pool]
    if missing:
        sys.exit(f"unknown task ids: {missing}")
    return [pool[s] for s in select]


def load_tasks_dir(path: pathlib.Path) -> list[dict]:
    tasks = []
    for tj in sorted(path.glob("*/task.json")):
        t = json.loads(tj.read_text())
        tasks.append(
            {
                "id": t["id"],
                "src": t["upstream_files"]["source"],
                "tests": t["upstream_files"]["tests"],
                "lines": t["size"]["behavioural_source_lines"],
            }
        )
    return tasks


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def module_imports(repo: pathlib.Path, relpath: str) -> tuple[set[str], set[str]]:
    """Rich modules imported by a file: (top-level, function-local/TYPE_CHECKING)."""
    tree = ast.parse((repo / relpath).read_text())
    top: set[str] = set()
    lazy: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        name = None
        if node.level == 1:
            name = node.module.split(".")[0] if node.module else "__init__"
        elif node.module == "rich":
            name = "__init__"
        elif node.module and node.module.startswith("rich."):
            name = node.module.split(".")[1]
        if name:
            (top if node.col_offset == 0 else lazy).add(f"rich/{name}.py")
    return top, lazy - top


def import_adjacency(repo: pathlib.Path, a: dict, b: dict) -> str:
    kinds = []
    for x, y in ((a, b), (b, a)):
        for f in x["src"]:
            top, lazy = module_imports(repo, f)
            for g in y["src"]:
                if g == f:
                    continue
                if g in top:
                    kinds.append(f"{f.split('/')[-1]}->{g.split('/')[-1]}")
                elif g in lazy:
                    kinds.append(f"{f.split('/')[-1]}~>{g.split('/')[-1]}")
    return ",".join(sorted(set(kinds)))


def best_makespan(work: list[float], conflict: list[set[int]], agents: int, landing: float) -> tuple[float, tuple[int, ...]]:
    n = len(work)
    best = (float("inf"), ())
    for order in itertools.permutations(range(n)):
        agent_free = [0.0] * agents
        lane_free = 0.0
        land_end = [0.0] * n
        scheduled: list[int] = []
        last_start = 0.0
        for i in order:
            k = min(range(agents), key=agent_free.__getitem__)
            start = max(agent_free[k], last_start)
            for j in scheduled:
                if j in conflict[i]:
                    start = max(start, land_end[j])
            done = start + work[i]
            land_start = max(done, lane_free)
            lane_free = land_end[i] = land_start + landing
            agent_free[k] = land_end[i]
            last_start = start
            scheduled.append(i)
            if lane_free >= best[0]:
                break
        else:
            span = max(land_end)
            if span < best[0]:
                best = (span, order)
    return best


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pool", default=str(pathlib.Path(__file__).with_name("pool.json")))
    ap.add_argument("--select", help="comma-separated task ids from the pool")
    ap.add_argument("--tasks-dir", help="read */task.json instead of the pool")
    ap.add_argument("--repo", help="Rich checkout for import adjacency")
    ap.add_argument("--agents", type=int, default=4)
    ap.add_argument("--landing-s", type=float, default=9.5, help="seconds per landing (one full suite run)")
    ap.add_argument("--minutes", default="5,10,20", help="per-task agent minutes (mean)")
    ap.add_argument("--leases", choices=["src", "src+tests"], default="src")
    args = ap.parse_args()

    if args.tasks_dir:
        tasks = load_tasks_dir(pathlib.Path(args.tasks_dir))
    else:
        tasks = load_pool(pathlib.Path(args.pool), args.select.split(","))
    n = len(tasks)
    ids = [t["id"] for t in tasks]
    w = max(len(i) for i in ids)

    def files(t: dict) -> set[str]:
        return set(t["src"]) | (set(t["tests"]) if args.leases == "src+tests" else set())

    print(f"# tasks ({n}): " + ", ".join(ids))
    print(f"# agents={args.agents} landing={args.landing_s}s leases cover: {args.leases}\n")

    print("## pairs with non-zero overlap or import adjacency")
    print(f"{'pair':<{2*w+3}}  J(src)  J(src+tests)  shared files            imports")
    conflict: list[set[int]] = [set() for _ in tasks]
    repo = pathlib.Path(args.repo) if args.repo else None
    for i, j in itertools.combinations(range(n), 2):
        a, b = tasks[i], tasks[j]
        js = jaccard(set(a["src"]), set(b["src"]))
        jt = jaccard(set(a["src"]) | set(a["tests"]), set(b["src"]) | set(b["tests"]))
        shared = sorted((set(a["src"]) | set(a["tests"])) & (set(b["src"]) | set(b["tests"])))
        imp = import_adjacency(repo, a, b) if repo else ""
        if files(a) & files(b):
            conflict[i].add(j)
            conflict[j].add(i)
        if js or jt or imp:
            print(f"{a['id']:<{w}} x {b['id']:<{w}}  {js:5.2f}  {jt:11.2f}  {','.join(shared) or '-':<22}  {imp or '-'}")
    pairs = sorted({tuple(sorted((ids[i], ids[j]))) for i in range(n) for j in conflict[i]})
    print(f"\nlease-contending pairs ({args.leases}): {pairs or 'none'}")
    isolated = [ids[i] for i in range(n) if not conflict[i]]
    print(f"tasks with no lease conflict: {isolated}\n")

    mean_lines = sum(t["lines"] for t in tasks) / n
    weightings = {
        "uniform": [1.0] * n,
        # half fixed cost (read, explore, run tests), half proportional to size
        "affine": [0.5 + 0.5 * t["lines"] / mean_lines for t in tasks],
        # extreme: agent time strictly proportional to behavioural lines
        "linear": [t["lines"] / mean_lines for t in tasks],
    }
    print("## Amdahl ceiling (best case; minutes)")
    print(f"{'weighting':<14} {'T/task':>6} {'serial':>8} {'parallel':>9} {'speedup':>8}  {'no-conflict bound':>17}  best start order")
    landing_min = args.landing_s / 60
    for name, rel in weightings.items():
        for m in (float(x) for x in args.minutes.split(",")):
            work = [m * r for r in rel]
            serial = sum(work) + n * landing_min
            span, order = best_makespan(work, conflict, args.agents, landing_min)
            free_span, _ = best_makespan(work, [set() for _ in tasks], args.agents, landing_min)
            print(
                f"{name:<14} {m:6.0f} {serial:8.1f} {span:9.1f} {serial/span:7.2f}x  {serial/free_span:16.2f}x  "
                + " ".join(ids[i] for i in order)
            )


if __name__ == "__main__":
    main()
