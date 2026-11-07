#!/usr/bin/env python3
"""Start a task: a task directory in the repo, and an authoring tree for its reference solution.

usage: new_task.py <repo> <task-id>
Creates bench/workloads/<repo>/<id>/ with templates to fill in (task.in.json, prompt.md), and
<data>/<repo>/authoring/<id>/, the pin's tree as a throwaway git repo (export_pin makes it one), where the solution is written.
Write the spec first, then the hidden tests from the spec, then the solution. See ../README.md.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import gate

TEMPLATE = {
    "title": "",
    "issue": {"number": 0, "url": "", "labels": []},
    "novelty": {"grep_at_pin": [], "pr_searches": [], "findings": ""},
    "source_files_expected": [],
    "interface": [],
    "modules": [],
    "leak": [],
    "expect_on_trunk": "",
    "expect": {},
    "estimate": "M",
    "probe": {"description": "", "names": []},
}


def main() -> int:
    repo, tid = sys.argv[1], sys.argv[2]
    cfg = gate.load(repo)
    d = gate.WORKLOADS / repo / tid
    d.mkdir(parents=True, exist_ok=True)
    if not (d / "task.in.json").exists():
        (d / "task.in.json").write_text(json.dumps(TEMPLATE, indent=2) + "\n")
    ws = gate.DATA / repo / "authoring" / tid
    if ws.exists():
        print(f"{ws} already exists")
        return 0
    gate.export_pin(cfg, ws)
    print(f"task dir {d}\nauthoring tree {ws}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
