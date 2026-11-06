#!/usr/bin/env python3
"""A stand-in for `claude -p`, mounted at /usr/local/bin/claude in fake mode. Costs zero tokens.

It takes the same arguments, runs in the same container, makes real edits and real commits, and writes
a stream in the real format, so everything around it (workspaces, rebase-and-retest, the lane, the test
slot, the scorer, the accounting) is exercised for real. Token counts are synthetic and known.

What it does on each task is set by BENCH_FAKE_PLAN (JSON: task id -> kind):
  good      first attempt: apply the task's solution.patch and a CHANGELOG entry, commit.
  conflict  also edits line 1 of rich/console.py, and writes console.py back from a copy read before its
            delay. In a private clone that copy is current; the line-1 edit conflicts with any other
            conflict task. In a shared checkout the stale write overwrites what others just did.
  broken    first attempt also breaks an existing test; fixed when resumed with the failure.
  hopeless  breaks an existing test on every attempt, so it exhausts the retry budget.
  hang      sleeps until the harness's timeout kills it, with no result line.
On a resume (any kind but hopeless) it does what a sensible engineer does: reset to origin/main and
redo the change cleanly.
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import time
import uuid

TASKS = "/fake-tasks"
MODEL = "claude-fake"
# Synthetic usage per invocation, by class. Totals are checkable by hand.
PER_INVOCATION = {"inputTokens": 100, "outputTokens": 50, "cacheReadInputTokens": 1000, "cacheCreationInputTokens": 200}
COST = 0.01
BROKEN = '\n\ndef escape(markup, _escape=None):  # fake-broken\n    return "BROKEN" + markup\n'


def arg(name: str, default=None):
    argv = sys.argv
    return argv[argv.index(name) + 1] if name in argv else default


def emit(**event) -> None:
    print(json.dumps(event), flush=True)


def tool(session: str, name: str, **tool_input) -> None:
    emit(type="assistant", session_id=session, parent_tool_use_id=None, message={
        "id": f"msg_{uuid.uuid4().hex[:12]}", "model": MODEL,
        "usage": {"input_tokens": 1, "output_tokens": 1},
        "content": [{"type": "tool_use", "id": uuid.uuid4().hex, "name": name, "input": tool_input}],
    })


def sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def apply_solution(task: str) -> None:
    sh("git", "apply", "--whitespace=nowarn", f"{TASKS}/{task}/solution.patch")


def changelog(task: str) -> None:
    text = open("CHANGELOG.md").read()
    line = f"- {task}: done\n"
    if "## Unreleased\n" in text:
        text = text.replace("## Unreleased\n\n", f"## Unreleased\n\n{line}", 1)
    else:
        at = text.index("\n## ") + 1
        text = text[:at] + f"## Unreleased\n\n{line}\n" + text[at:]
    open("CHANGELOG.md", "w").write(text)


def commit(task: str) -> bool:
    """Commit everything, retrying while another agent in a shared checkout holds index.lock."""
    for _ in range(40):
        sh("git", "add", "-A", check=False)
        p = sh("git", "commit", "-q", "-m", f"{task}: fake work", check=False)
        if p.returncode == 0:
            return True
        if "index.lock" not in p.stderr + p.stdout:
            return False  # nothing to commit: another agent's `git add -A` swept this work up
        time.sleep(0.25)
    return False


def main() -> int:
    task, plan = os.environ["TASK_ID"], json.loads(os.environ.get("BENCH_FAKE_PLAN", "{}"))
    kind = plan.get("kinds", {}).get(task, "good")
    resume = arg("--resume")
    session = resume or arg("--session-id") or str(uuid.uuid4())
    state_path = os.path.expanduser(f"~/.fake-session-{session}")
    attempt = (int(open(state_path).read()) if os.path.exists(state_path) else 0) + 1
    open(state_path, "w").write(str(attempt))
    rng = random.Random(f"{plan.get('seed', 0)}:{task}:{attempt}")
    lo, hi = plan.get("delay", [2.0, 6.0])

    emit(type="system", subtype="init", session_id=session, model=arg("--model", MODEL), cwd=os.getcwd(),
         permissionMode=arg("--permission-mode"), claude_code_version="fake", apiKeySource="none",
         tools=["Read", "Edit", "Bash"], mcp_servers=[])
    t0 = time.time()
    tool(session, "Read", file_path="/workspace/CHANGELOG.md")
    tool(session, "Read", file_path=f"/workspace/{task}-notes.md")
    if plan.get("kinds", {}).get(task) == "conflict" or task == plan.get("retry_event_task"):
        emit(type="system", subtype="api_retry", attempt=1, max_retries=10, retry_delay_ms=500,
             error_status=429, error="rate_limit", session_id=session)
        emit(type="rate_limit_event", session_id=session, rate_limit_info={"status": "allowed", "utilization": 0.5})

    if kind == "hang":
        time.sleep(3600)

    stale = open("rich/console.py").read() if kind == "conflict" and attempt == 1 else None
    if stale is not None:
        tool(session, "Read", file_path="/workspace/rich/console.py")
    time.sleep(rng.uniform(lo, hi))

    if attempt > 1:
        sh("git", "reset", "-q", "--hard", "refs/remotes/origin/main", check=False)
    if stale is not None:
        open("rich/console.py", "w").write(f"# fake conflict marker: {task}\n" + stale)
    apply_solution(task)
    changelog(task)
    if (kind == "broken" and attempt == 1) or kind == "hopeless":
        with open("rich/markup.py", "a") as f:
            f.write(BROKEN)
    if plan.get("advisory_leases") and os.path.exists("/shared/leases.txt"):
        with open("/shared/leases.txt", "a") as f:
            f.write(f"acquire {task} CHANGELOG.md\n")
    tool(session, "Edit", file_path="/workspace/CHANGELOG.md", old_string="", new_string="")
    tool(session, "Bash", command=f"cat rich/console.py CHANGELOG.md && git apply {task}.patch")
    if task in plan.get("own_suite", []) and attempt == 1:
        tool(session, "Bash", command="python -m pytest tests")
        sh("python", "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider", check=False)
    done = commit(task)

    # As the real CLI reports it: modelUsage and total_cost_usd are cumulative across a resume,
    # model_usage_since_last_result and num_turns are this invocation alone.
    usage = {k: v * attempt for k, v in PER_INVOCATION.items()}
    emit(type="result", subtype="success", is_error=False, session_id=session, num_turns=3,
         duration_ms=int((time.time() - t0) * 1000), duration_api_ms=int((time.time() - t0) * 500),
         result="done" if done else "nothing to commit", stop_reason="end_turn", terminal_reason="completed",
         total_cost_usd=round(COST * attempt, 4), permission_denials=[],
         usage={"input_tokens": usage["inputTokens"], "output_tokens": usage["outputTokens"]},
         modelUsage={MODEL: {**usage, "costUSD": COST * attempt}},
         model_usage_since_last_result={MODEL: {**PER_INVOCATION, "costUSD": COST}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
