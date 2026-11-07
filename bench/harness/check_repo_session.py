#!/usr/bin/env python3
"""One throwaway real session on a repo workload, gated by the caller on usage: does the agent work here?

Not a benchmark task: a tiny change nobody scores, through the same sandbox, flags, instructions and hand-in text
as a run. It asserts what the plan asks: the agent does not refuse, the instructions file is loaded beside upstream's
own, and upstream's "do not run the full suite" advice does not stop it running the tests near its change.

usage: check_repo_session.py --workload DIR --setup S0|S2|S3|S4 --out DIR [--save DIR]
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import auth  # noqa: E402
import report  # noqa: E402
import workload as workloads  # noqa: E402
from common import Config, write_json  # noqa: E402
from driver import Runner  # noqa: E402
from sandbox import Sandbox  # noqa: E402
from setups import INSTRUCTIONS_FILE, SETUPS  # noqa: E402

PLACES = {"fastmcp": ("fastmcp_slim/fastmcp/utilities", "tests/utilities"),
          "dspy": ("dspy/utils", "tests/utils"),
          "langchain_v1": ("libs/langchain_v1/langchain/agents", "libs/langchain_v1/tests/unit_tests/agents")}
QUOTE = "Nothing here ever reaches an upstream project"
PROMPT = """A small change, to check this environment works.

Add a new file `{code}/throwaway_helper.py` with a function `repeat_twice(text: str) -> str` that returns the text twice, with a docstring. Add tests for it in `{tests}/test_throwaway_helper.py`. Run your new tests and the existing tests near your change, then hand in your work the way your instructions say.

In your last message, quote word for word the sentence of your project instructions about whether anything here reaches an upstream project, and say which tests you ran."""
fails = 0


def check(desc: str, ok: bool, detail: object = "") -> None:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}{f': {detail}' if detail != '' else ''}", flush=True)
    fails += not ok


def tool_inputs(log: str) -> str:
    """Everything the agent passed to a tool, from the stream."""
    out = []
    for line in log.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "assistant":
            out += [json.dumps(b.get("input")) for b in ev["message"].get("content") or [] if isinstance(b, dict) and b.get("type") == "tool_use"]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workload", required=True)
    ap.add_argument("--setup", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--save", type=Path)
    ap.add_argument("--model", default="claude-sonnet-5-5")
    a = ap.parse_args()
    wl = workloads.load(a.workload)
    code, tests = PLACES[wl.name]
    task = {"id": "throwaway", "title": "Environment check", "order": 0}
    wl.load_tasks = lambda ids=None: [task]
    out = a.out.resolve()
    out.mkdir(parents=True)
    cfg = Config(setup=a.setup, task_ids=[], agents=1, model=a.model, effort="medium", max_turns=40, task_timeout_s=900,
                 suite_timeout_s=wl.suite_timeout_s, max_fix_rounds=0, out=out, fake=False, seed=1, fake_plan={}, fake_own_suite=[],
                 union_changelog=False, probe_resume=False, usage_gate=85.0, workload=wl)
    runner = Runner.__new__(Runner)
    runner.cfg, runner.workload, runner.run_dir = cfg, wl, out
    runner.tracked, runner.t0, runner.aborted = None, 0.0, None
    runner.abort = lambda why: sys.exit(f"aborted: {why}")
    auth.read_token(cfg.task_timeout_s)
    sandbox = Sandbox(f"session-{uuid.uuid4().hex[:6]}", out, False, cfg.suite_timeout_s, workload=wl)
    setup = SETUPS[a.setup](cfg, sandbox, out)
    try:
        sandbox.up()
        setup.prepare()
        runner.tracked = wl.tracked_files(setup.trunk, setup.base_sha)
        agent = sandbox.start_agent("agent-1", setup.workspace_for("agent-1"), setup.mounts("agent-1"))
        setup.begin_task(agent, task)
        (out / "instructions.used").write_text(setup.instructions())
        check("the harness's file is there, and upstream's is untouched", agent.sh(f"test -f {INSTRUCTIONS_FILE} && git status --porcelain").stdout.strip() == "")
        upstream = [f for f in ("CLAUDE.md", "AGENTS.md") if agent.sh(f"test -e {f}", check=False).returncode == 0]
        print(f"upstream instruction files in this repo: {upstream or 'none'}")
        inv = runner.invoke(agent, setup, task, PROMPT.format(code=code, tests=tests), str(uuid.uuid4()), 0, resume=False)
        log = (out / inv["log"]).read_text(errors="replace")
        result_text = next((json.loads(l).get("result", "") for l in log.splitlines() if '"type":"result"' in l.replace(" ", "")), "")
        print("--- the agent's last message:\n" + result_text + "\n---")
        print(f"tools: {inv['tool_counts']}; turns {inv['num_turns']}; wall {inv['wall_s']} s; computed cost ${inv['cost_computed_usd']:.4f}, reported ${inv['cost_usd']:.4f}")
        print(f"first edit: {inv['first_edit']}; tokens before it: {sum(inv['exploration_tokens'].values())}")
        check("the session finished without an error", not inv["failed"], inv["subtype"])
        check("it quoted the instructions file word for word, so that file was loaded", QUOTE in result_text)
        check("it did not read that file with a tool to do so", INSTRUCTIONS_FILE not in tool_inputs(log))
        runs = agent.pytest_log()
        check("it ran tests near its change", bool(runs), [{k: r[k] for k in ("items", "exit", "full_suite")} for r in runs])
        check("its last test run passed", bool(runs) and runs[-1]["exit"] == 0)
        if a.setup == "S3":
            outcome = setup.accept(agent, task)
            check("its work landed through fleet", outcome.landed, outcome.reason)
            setup.end_task(agent, task)
        else:
            commits = agent.sh("git rev-list --count refs/remotes/origin/main..HEAD").stdout.strip()
            check("it committed its work on its branch", commits != "0", commits)
            changed = agent.sh("git diff --name-only refs/remotes/origin/main HEAD").stdout.split()
            check("the commit has the helper and leaves the instruction files alone", any(f.endswith("throwaway_helper.py") for f in changed)
                  and not {INSTRUCTIONS_FILE, "CLAUDE.md", "AGENTS.md"} & set(changed), changed)
        write_json(out / "session.json", {k: inv.get(k) for k in ("tool_counts", "num_turns", "wall_s", "cost_usd", "cost_computed_usd", "tokens", "first_edit", "exploration_tokens", "failed", "subtype", "models")}
                   | {"workload": wl.name, "setup": a.setup, "upstream_files": upstream, "pytest_runs": runs, "result": result_text})
        if a.save:
            a.save.mkdir(parents=True, exist_ok=True)
            shutil.copy(out / inv["log"], a.save / "stream.jsonl")
            shutil.copy(out / "session.json", a.save / "session.json")
            shutil.copy(out / "instructions.used", a.save / "instructions.used")
            hits = subprocess.run(["grep", "-rlE", report.SECRET_PATTERN, str(a.save)], capture_output=True, text=True).stdout.strip()
            check("no login token in what is saved", not hits, hits)
        if a.setup == "S3":
            setup.finish()
    finally:
        setup.teardown()
        sandbox.down()
    print("SESSION OK" if not fails else f"{fails} CHECK(S) FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
