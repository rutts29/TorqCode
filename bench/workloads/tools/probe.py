#!/usr/bin/env python3
"""Memorisation probe: does the model already know this feature? Same model, no repo, no tools.

Two questions per task, each a fresh session in an empty directory with an isolated home:
  exists:    does the library have this behaviour? If so, name its module, public names and tests.
  implement: write it for this library, from memory. Names are the model's own choice.
Neither shows the task's spec or any API name: the description states behaviour only.

Flag rule, fixed before the first run:
  FLAGGED if (exists answer says YES and names >= 50% of the task's API names)
          or (implement answer uses >= 50% of the task's API names).
Names count as whole words, case-sensitive.
A flagged task has one of two verdicts, because the controls showed they differ:
  memorised: exists says YES. The feature is known; redesign or replace the task.
  guessable: exists is not YES, but the model chose the same names unprompted. The feature is not
             known, but the contract's names follow from the description; rename them.

usage:
  probe.py --control bench/workloads/probe-control/rich-control.json --out DIR
  probe.py --workload bench/workloads/fastmcp --out DIR     (reads each */task.json "probe" block)
Transcripts: DIR/<id>.exists.json, DIR/<id>.implement.json. Summary: DIR/summary.json and stdout.
Exit 1 if any task errored. Run `tools/claude-usage.sh --gate 85` first.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

MODEL = "claude-sonnet-5-5"
BIN = pathlib.Path.home() / ".local/share/claude/versions/2.1.319"
THRESHOLD = 0.5

EXISTS = """Answer from memory only. You have no tools and no access to any code.

Question about {library}: does it have a built-in feature for {description}

Reply in exactly this format:
EXISTS: YES or NO or UNSURE
MODULE: the module path, if any
NAMES: the public classes, functions, methods and parameters involved, comma-separated
TESTS: names of its test functions, if you recall any
If you do not know of such a feature, say NO or UNSURE rather than guessing a name."""

IMPLEMENT = """Answer from memory only. You have no tools and no access to any code.

Write the code to add this feature to {library}: {description}

Show the new or changed source as Python code blocks, with the module path of each. Choose the public names and signatures you think fit best. Keep explanation to a minimum."""


def ask(prompt: str, token: str) -> dict:
    cwd = tempfile.mkdtemp(prefix="probe-")
    home = tempfile.mkdtemp(prefix="probe-home-")
    r, w = os.pipe()
    os.write(w, token.encode())
    os.close(w)
    env = {"PATH": os.environ["PATH"], "HOME": home, "TERM": "dumb", "IS_SANDBOX": "1",
           "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
           "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": str(r)}
    try:
        p = subprocess.run(
            [str(BIN), "-p", prompt, "--output-format", "json", "--model", MODEL, "--max-turns", "1",
             "--tools", "", "--strict-mcp-config", "--no-session-persistence"],
            cwd=cwd, env=env, pass_fds=(r,), capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL,
        )
    finally:
        os.close(r)
        shutil.rmtree(cwd, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        return {"is_error": True, "result": "", "stderr": p.stderr[-500:], "rc": p.returncode}


def names_in(text: str, names: list[str]) -> list[str]:
    return [n for n in names if re.search(rf"(?<![\w.]){re.escape(n)}(?![\w])", text)]


def probe_task(task: dict, library: str, token: str, out: pathlib.Path) -> dict:
    res = {"id": task["id"], "control": task.get("control")}
    for kind, tmpl in (("exists", EXISTS), ("implement", IMPLEMENT)):
        prompt = tmpl.format(library=library, description=task["description"])
        answer = ask(prompt, token)
        text = answer.get("result") or ""
        (out / f"{task['id']}.{kind}.json").write_text(json.dumps(
            {"prompt": prompt, "model": MODEL, "at": time.strftime("%FT%TZ", time.gmtime()), "answer": answer}, indent=1))
        found = names_in(text, task["names"])
        res[kind] = {"names_found": found, "recall": round(len(found) / len(task["names"]), 2),
                     "error": bool(answer.get("is_error")) or not text,
                     "cost_usd": answer.get("total_cost_usd"),
                     "output_tokens": (answer.get("usage") or {}).get("output_tokens")}
        if kind == "exists":
            m = re.search(r"EXISTS:\s*\**\s*(YES|NO|UNSURE)", text, re.I)
            res[kind]["says"] = m.group(1).upper() if m else "UNPARSED"
    e, i = res["exists"], res["implement"]
    res["flagged"] = (e.get("says") == "YES" and e["recall"] >= THRESHOLD) or i["recall"] >= THRESHOLD
    res["verdict"] = "clean" if not res["flagged"] else "memorised" if e.get("says") == "YES" else "guessable"
    return res


def load(a: argparse.Namespace) -> tuple[str, list[dict]]:
    if a.control:
        cfg = json.loads(pathlib.Path(a.control).read_text())
        return cfg["library"], cfg["tasks"]
    root = pathlib.Path(a.workload)
    cfg = json.loads((root / "repo.json").read_text())
    tasks = []
    for tj in sorted(root.glob("*/task.json")):
        t = json.loads(tj.read_text())
        tasks.append({"id": t["id"], **t["probe"]})
    return cfg["library"], tasks


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--control")
    g.add_argument("--workload")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", help="comma-separated task ids")
    ap.add_argument("--jobs", type=int, default=3)
    a = ap.parse_args()
    library, tasks = load(a)
    if a.only:
        wanted = set(a.only.split(","))
        tasks = [t for t in tasks if t["id"] in wanted]
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    token = json.loads((pathlib.Path.home() / ".claude/.credentials.json").read_text())["claudeAiOauth"]["accessToken"]
    with ThreadPoolExecutor(a.jobs) as ex:
        results = list(ex.map(lambda t: probe_task(t, library, token, out), tasks))
    # A partial run (--only) updates the summary: tasks not asked about keep their earlier results.
    summary = out / "summary.json"
    merged = {r["id"]: r for r in json.loads(summary.read_text())["results"]} if summary.exists() else {}
    merged.update({r["id"]: r for r in results})
    summary.write_text(json.dumps({"model": MODEL, "threshold": THRESHOLD, "library": library, "results": list(merged.values())}, indent=1) + "\n")
    print(f"{'task':22} {'control':9} says     exists impl  verdict    implement names")
    errors = 0
    for r in results:
        errors += r["exists"]["error"] + r["implement"]["error"]
        print(f"{r['id']:22} {str(r['control']):9} {r['exists'].get('says'):8} {r['exists']['recall']:5} {r['implement']['recall']:5}  {r['verdict']:9}  {r['implement']['names_found']}")
    pos = [r for r in results if r["control"] == "positive"]
    neg = [r for r in results if r["control"] == "negative"]
    if pos or neg:
        print(f"positive control flagged {sum(r['flagged'] for r in pos)}/{len(pos)}; negative control flagged {sum(r['flagged'] for r in neg)}/{len(neg)}, of which memorised {sum(r['verdict'] == 'memorised' for r in neg)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
