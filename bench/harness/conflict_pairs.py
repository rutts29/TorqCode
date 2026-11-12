#!/usr/bin/env python3
"""Which two tasks of a workload truly conflict: their reference solutions, each applied to the workload's trunk, merged.

  uv run bench/harness/conflict_pairs.py bench/workloads/<set> [--json]

For every pair of tasks it commits each task's solution.patch onto the workload's base commit (the tree agents start
from) and runs `git merge-tree --write-tree` on the two commits: the files where git cannot merge them are the conflict a
second lander meets. Sharing a file is not enough; this is what a lease never sees and a landing does. Pairs are ranked by
conflicting files, then by conflicting hunks. Nothing here touches the workload's directory; the commits go into a scratch
bare repository that borrows the trunk cache's objects, removed at the end.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import workload  # noqa: E402

ENV = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_AUTHOR_NAME": "pairs", "GIT_AUTHOR_EMAIL": "pairs@localhost",
       "GIT_COMMITTER_NAME": "pairs", "GIT_COMMITTER_EMAIL": "pairs@localhost"}


def _git(repo: Path, *args: str, check: bool = True, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check, input=stdin, env=ENV)


def solution_commit(scratch: Path, base: str, patch: Path) -> str:
    """The base with one task's reference solution applied, as a commit (index only, no checkout)."""
    index = scratch / "index.tmp"
    env = {**ENV, "GIT_INDEX_FILE": str(index)}
    subprocess.run(["git", "-C", str(scratch), "read-tree", base], check=True, env=env)
    subprocess.run(["git", "-C", str(scratch), "apply", "--cached", "--whitespace=nowarn", str(patch)], check=True, env=env,
                   capture_output=True, text=True)
    tree = subprocess.run(["git", "-C", str(scratch), "write-tree"], check=True, env=env, capture_output=True, text=True).stdout.strip()
    index.unlink(missing_ok=True)
    return _git(scratch, "commit-tree", tree, "-p", base, "-m", patch.parent.name).stdout.strip()


def merge(scratch: Path, a: str, b: str) -> tuple[list[str], int]:
    """(conflicting files, conflicting hunks) of merging two solution commits; ([], 0) when they merge cleanly."""
    p = _git(scratch, "merge-tree", "--write-tree", "--name-only", "-z", a, b, check=False)
    if p.returncode == 0:
        return [], 0
    if p.returncode != 1:
        raise RuntimeError(f"merge-tree failed: {p.stderr.strip()}")
    head, _, _ = p.stdout.partition("\0\0")  # <tree> NUL <file> NUL ... NUL NUL <messages>
    files = [f for f in head.split("\0")[1:] if f]
    tree = head.split("\0")[0]
    hunks = 0
    for f in files:  # count the conflict blocks git wrote into each file of the merged tree
        blob = _git(scratch, "cat-file", "-p", f"{tree}:{f}", check=False).stdout
        hunks += sum(1 for line in blob.splitlines() if line.startswith("<<<<<<< "))
    return files, hunks


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? ")


def hunk_ranges(patch: Path) -> dict[str, list[tuple[int, int]]]:
    """Per changed file, the line ranges of trunk each hunk replaces: [start, end) in the base's numbering."""
    out: dict[str, list[tuple[int, int]]] = {}
    current = None
    for line in patch.read_text(errors="replace").splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
        m = _HUNK.match(line)
        if m and current:
            start, n = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            out.setdefault(current, []).append((start, start + max(n, 1)))
    return out


def nearest(a: dict[str, list[tuple[int, int]]], b: dict[str, list[tuple[int, int]]]) -> tuple[str, int] | None:
    """(file, lines between) the two closest hunks of two patches in one file; 0 when they touch or overlap. None: no shared file."""
    best = None
    for f in sorted(set(a) & set(b)):
        for s1, e1 in a[f]:
            for s2, e2 in b[f]:
                gap = max(0, max(s1, s2) - min(e1, e2))
                if best is None or gap < best[1]:
                    best = (f, gap)
    return best


def pairs(workload_dir: Path) -> list[dict]:
    wl = workload.load(workload_dir)
    cache, base = wl.base_commit()
    tasks = [t["id"] for t in wl.load_tasks(None)]
    with tempfile.TemporaryDirectory(prefix="conflict-pairs-") as tmp:
        scratch = Path(tmp) / "s.git"
        subprocess.run(["git", "init", "-q", "--bare", str(scratch)], check=True, env=ENV)
        (scratch / "objects" / "info" / "alternates").write_text(str((cache / ".git" / "objects").resolve()) + "\n")
        commits = {t: solution_commit(scratch, base, wl.task_dir(t) / "solution.patch") for t in tasks}
        ranges = {t: hunk_ranges(wl.task_dir(t) / "solution.patch") for t in tasks}
        out = []
        for a, b in itertools.combinations(tasks, 2):
            files, hunks = merge(scratch, commits[a], commits[b])
            near = nearest(ranges[a], ranges[b])
            out.append({"a": a, "b": b, "conflicting_files": files, "conflict_hunks": hunks,
                        "nearest_file": near[0] if near else None, "nearest_gap_lines": near[1] if near else None})
    inf = float("inf")
    return sorted(out, key=lambda r: (-len(r["conflicting_files"]), -r["conflict_hunks"],
                                      inf if r["nearest_gap_lines"] is None else r["nearest_gap_lines"], r["a"], r["b"]))


def main(argv: list[str]) -> int:
    if not argv:
        raise SystemExit(__doc__)
    found = pairs(Path(argv[0]))
    if "--json" in argv:
        print(json.dumps(found, indent=1))
        return 0
    conflicting = [r for r in found if r["conflicting_files"]]
    print(f"{argv[0]}: {len(found)} pairs, {len(conflicting)} whose reference solutions conflict when merged")
    for r in conflicting:
        print(f"  {r['a']:24s} x {r['b']:24s} {r['conflict_hunks']:3d} hunks in {', '.join(r['conflicting_files'])}")
    close = [r for r in found if not r["conflicting_files"] and r["nearest_gap_lines"] is not None][:5]
    print(f"  closest that merge cleanly (lines between their nearest hunks in one file, in trunk's numbering):")
    for r in close:
        print(f"  {r['a']:24s} x {r['b']:24s} {r['nearest_gap_lines']:5d} lines apart in {r['nearest_file']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
