#!/usr/bin/env python3
"""From an authoring tree and a hidden test file, generate a task's solution.patch, hidden_tests.patch
and task.json. The output is committed; the authoring tree is not. The hidden file goes inside
repo.json's `test_path` (default `tests`), the path the verifier collects.

usage: make_patches.py <repo> [task-id ...]    (default: every task with a task.in.json)
"""
import ast
import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import gate


def git(ws: pathlib.Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True).stdout
    return out.decode("utf-8", "surrogateescape")


def test_names(source: str) -> list[str]:
    out = []
    for n in ast.parse(source).body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"):
            out.append(n.name)
        elif isinstance(n, ast.ClassDef) and n.name.startswith("Test"):
            out += [f"{n.name}::{m.name}" for m in n.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name.startswith("test")]
    return out


def hidden_file(cfg: dict, tid: str) -> str:
    """Where a hidden test lives, relative to the workdir: inside the path the verifier collects,
    so the verifier's own run sees it and the suite's conftest applies to it."""
    return f"{cfg.get('test_path', 'tests')}/test_hidden_{tid.replace('-', '_')}.py"


def hidden_patch(cfg: dict, tid: str, source: str) -> str:
    """A patch creating the hidden test file. Paths in a patch are relative to the repo root."""
    in_workdir = hidden_file(cfg, tid)
    rel = in_workdir if cfg["workdir"] == "." else f"{cfg['workdir']}/{in_workdir}"
    lines = source.splitlines()
    body = "".join(f"+{l}\n" for l in lines)
    return f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{len(lines)} @@\n{body}"


def make(repo: str, order: int, tid: str) -> None:
    cfg = gate.load(repo)
    d = gate.WORKLOADS / repo / tid
    m = json.loads((d / "task.in.json").read_text())
    ws = gate.DATA / repo / "authoring" / tid
    test_root = "tests" if cfg["workdir"] == "." else f"{cfg['workdir']}/tests"
    subprocess.run(["git", "-C", str(ws), "add", "-A", "-N"], check=True)
    solution = git(ws, "diff", "--binary", "HEAD", "--", ".", f":(exclude){test_root}", ":(exclude)**/test_*.py", ":(exclude)CHANGELOG.md", ":(exclude)docs")
    (d / "solution.patch").write_bytes(solution.encode("utf-8", "surrogateescape"))

    hidden_src = (d / "hidden_test.py").read_text()
    rel_in_workdir = hidden_file(cfg, tid)
    n = len(hidden_src.splitlines())
    (d / "hidden_tests.patch").write_text(hidden_patch(cfg, tid, hidden_src))

    source = sorted(set(re.findall(r"(?m)^diff --git a/(\S+) b/", solution)))
    behavioural = sum(1 for l in solution.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---")) and l[1:].strip())
    f2p = [
        {"node": f"{rel_in_workdir}::{name}",
         "expect_on_trunk": m["expect"].get(name.split("::")[-1], m["expect_on_trunk"]),
         "source": "spec"}
        for name in test_names(hidden_src)
    ]
    task = {
        "id": tid,
        "order": order,
        "title": m["title"],
        "upstream": {"repo": cfg["url"], "pin": cfg["pin"], "approach": "novel", "issue": m["issue"], "novelty": m["novelty"]},
        "upstream_files": {"source": source, "tests": [rel_in_workdir], "docs": [], "other": ["CHANGELOG.md"]},
        "solution_files": source,
        "hidden_tests": {"patch": "hidden_tests.patch", "file": rel_in_workdir, "fail_to_pass": f2p, "pass_to_pass": []},
        "interface_stated_in_prompt": m["interface"],
        "missing_modules_allowed_on_trunk": m["modules"],
        "leak_check": [{"token": tok, "path": path} for tok, path in m["leak"]],
        "size": {"behavioural_source_lines": behavioural, "solution_patch_lines": len(solution.splitlines()),
                 "hidden_test_lines": n, "estimate": m["estimate"]},
        "probe": m["probe"],
    }
    (d / "task.json").write_text(json.dumps(task, indent=2, ensure_ascii=False) + "\n")
    print(f"{tid}: {behavioural} lines in {len(source)} files; {len(f2p)} hidden tests")


def main() -> int:
    repo = sys.argv[1]
    root = gate.WORKLOADS / repo
    ids = sorted(p.parent.name for p in root.glob("*/task.in.json"))
    order_file = root / "task_order.txt"
    ordered = order_file.read_text().split() if order_file.exists() else ids
    wanted = sys.argv[2:] or ordered
    for tid in wanted:
        make(repo, ordered.index(tid) + 1, tid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
