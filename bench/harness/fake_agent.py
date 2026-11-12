#!/usr/bin/env python3
"""A stand-in for `claude -p`, mounted at /usr/local/bin/claude in fake mode. Costs zero tokens.

It takes the same arguments, runs in the same container, makes real edits and real commits, and writes
a stream in the real format, so everything around it (workspaces, rebase-and-retest, the lane, the test
slot, the scorer, the accounting) is exercised for real. Token counts are synthetic and known.

What it does on each task is set by BENCH_FAKE_PLAN (JSON: task id -> kind):
  good      first attempt: apply the task's solution.patch and a CHANGELOG entry, commit.
  conflict  also adds a comment line at line 1 of the workload's conflict file (rich/console.py, or the first
            hub file of a repo workload: Workload.fake_conflict_file), written back from a copy read before its
            delay. In a private clone that copy is current; the line-1 edit conflicts with any other
            conflict task. In a shared checkout the stale write overwrites what others just did.
  broken    first attempt also breaks an existing test; fixed when resumed with the failure.
  hopeless  breaks an existing test on every attempt, so it exhausts the retry budget.
  hang      sleeps until the harness's timeout kills it, with no result line.
  killed    like hang, killed mid-turn by the active-time budget, but first writes three messages to the stream with the
            opening usage snapshot the CLI streams (output 3, 5 and 4 tokens) and, as Claude Code does, a session transcript
            under ~/.claude/projects holding the final usage of the two that finished (output 400 and 250): the harness
            must count 400 + 250 + 4 output tokens, not 12 (protocol A7 item 8).
On a resume (any kind but hopeless) it does what a sensible engineer does: reset to origin/main and
redo the change cleanly.

In S3 the same kinds go through fleet, and it works as an agent would: over MCP with the real `fleet mcp`
named by --mcp-config, and through the real hook named by --settings, so the tools, the socket, the token
file, leases, the queue and the verifier all run. It leases what it will change, syncs after any wait, and
lands in its session; a lease denied as `queued` (exclusive mode, or a lease asked for with exclusive: true) is
waited for with lease_wait on its ticket until granted, as the denial tells a real agent to. With shared leases (the
default since 0.1.0) two agents hold the same file at once, so two `conflict` tasks really conflict: the second
finds it at its workspace_sync before submitting, or as a `rebase_conflict` rejection at landing, and resolves it in
its session as the rejection says: workspace_sync (which leaves the markers), keep both sides of the conflict file
(both changes are independent comment lines at line 1, so keeping both is the correct resolution, not a shortcut),
git add, workspace_sync again to finish the rebase, land_submit again. A conflict in any other file is a real one
the fake cannot resolve: it ends its turn and the task is left unresolved. With exclusive leases the second
`conflict` task waits for the first's lease and edits after it lands, so there is nothing to resolve. `broken`
is fixed in the session, when land_wait reports the failure, by amending its commit. Kinds only S3 has:
  recommit  like broken, but the fix is a new commit, as real agents often do: the landing is two commits.
  outlease  the Edit tool is denied outside the lease; it edits through the shell instead, is rejected at
            landing, extends the lease, and resubmits the same commit.
  parked    deletes an existing test, which parks the job for a human; redoes the change cleanly when resumed.
  nosubmit  commits and ends its turn without landing, so it has to be resumed.
  diehold   takes a lease and dies holding it, with no result line.
Scoring's flaky retry, with the suite's run label (a fake-only variable) deciding the outcome:
  flaky     also adds a test that fails in the first scoring run of its trunk commit and passes on a rerun.
  flakyhard also adds a test that fails in every scoring run of its trunk commit, so it stays a broken trunk.
  flakyland also adds a test that fails in its first landing run and passes in the lane's rerun.
The kinds that edit rich/ paths (broken, hopeless, recommit, outlease, parked) exist for the Rich workloads. Any
workload can use good, conflict, hang, flaky, flakyhard, flakyland and, in S3, nosubmit and diehold.
"""
from __future__ import annotations

import datetime
import json
import os
import random
import re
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
TRUNK_REF = "refs/remotes/trunk/main"
FLAKY_TEST = """import os


def test_injected_{name}():
    label = os.environ.get("BENCH_SUITE_LABEL", "")
    assert not ({condition})
"""
FLAKY_WHEN = {"flaky": 'label.startswith("score-commit") and "retry" not in label', "flakyhard": 'label.startswith("score-commit")',
              "flakyland": 'label.startswith("land-") and "rerun" not in label'}


def arg(name: str, default=None):
    argv = sys.argv
    return argv[argv.index(name) + 1] if name in argv else default


def emit(**event) -> None:
    # As the CLI's session log does: friendliness.py and budget.py time each fleet call from these (blocked lease calls,
    # active time). Without them a fake run's blocked-call figure reads zero calls.
    if event.get("type") in ("assistant", "user"):
        event.setdefault("timestamp", datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    print(json.dumps(event), flush=True)


def tool(session: str, name: str, **tool_input) -> str:
    use_id = uuid.uuid4().hex
    emit(type="assistant", session_id=session, parent_tool_use_id=None, message={
        "id": f"msg_{uuid.uuid4().hex[:12]}", "model": MODEL,
        "usage": {"input_tokens": 1, "output_tokens": 1},
        "content": [{"type": "tool_use", "id": use_id, "name": name, "input": tool_input}],
    })
    return use_id


def killed_usage(output: int) -> dict:
    return {"input_tokens": 2, "output_tokens": output, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 100,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 100}}


KILLED_STREAM = (("msg_killed_1", 3), ("msg_killed_2", 5), ("msg_killed_3", 4))  # (id, output at the message's start)
KILLED_TRANSCRIPT = (("msg_killed_1", 400), ("msg_killed_2", 250))               # (id, output when it ended); the third never did


def killed_session(session: str) -> None:
    for mid, output in KILLED_STREAM:
        emit(type="assistant", session_id=session, message={"id": mid, "model": MODEL, "usage": killed_usage(output),
                                                             "content": [{"type": "text", "text": "working"}]})
    project = os.path.expanduser("~/.claude/projects/-workspace")
    os.makedirs(project, exist_ok=True)
    with open(f"{project}/{session}.jsonl", "w") as f:
        for mid, output in KILLED_TRANSCRIPT:
            f.write(json.dumps({"type": "assistant", "sessionId": session, "message": {
                "id": mid, "model": MODEL, "usage": killed_usage(output), "content": [{"type": "text", "text": "working"}]}}) + "\n")
    time.sleep(3600)


def sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def apply_solution(task: str) -> None:
    sh("git", "apply", "--whitespace=nowarn", f"{TASKS}/{task}/solution.patch")


def changelog(task: str) -> None:
    """Rich's prompts ask for an entry; the repo workloads have no CHANGELOG.md and their prompts do not."""
    if not os.path.exists("CHANGELOG.md"):
        return
    text = open("CHANGELOG.md").read()
    line = f"- {task}: done\n"
    if "## Unreleased\n" in text:
        text = text.replace("## Unreleased\n\n", f"## Unreleased\n\n{line}", 1)
    else:
        at = text.index("\n## ") + 1
        text = text[:at] + f"## Unreleased\n\n{line}\n" + text[at:]
    open("CHANGELOG.md", "w").write(text)


def add_flaky_test(task: str, kind: str, test_dir: str) -> None:
    name = kind + "_" + task.replace("-", "_")
    with open(f"{test_dir}/test_injected_{name}.py", "w") as f:
        f.write(FLAKY_TEST.format(name=name, condition=FLAKY_WHEN[kind]))


def own_suite(session: str, plan: dict) -> None:
    command = plan["suite_command"]
    use_id = tool(session, "Bash", command=command)
    done = subprocess.run(["sh", "-c", command], text=True, capture_output=True, check=False)
    # What failed goes in the stream, as a real agent's tool result would carry it.
    failed = "\n".join(l for l in done.stdout.splitlines() if l.startswith(("FAILED ", "ERROR ")))
    emit(type="user", session_id=session, message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": use_id, "is_error": done.returncode != 0, "content": [{"type": "text", "text": failed}]}]})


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


class FleetTools:
    """The fleet tools, reached as Claude Code reaches them: one `fleet mcp` child, JSON-RPC over its stdio,
    started from the generated config. Each call goes in the stream as the tool call and result it would be."""

    def __init__(self, session: str) -> None:
        self.session = session
        server = json.load(open(arg("--mcp-config")))["mcpServers"]["fleet"]
        self.proc = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, env={**os.environ, **server["env"]})
        self.seq = 0
        self._rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "fake", "version": "0"}})
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()

    def _rpc(self, method: str, params: dict) -> dict:
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(f"fleet mcp went away during {method}")
            reply = json.loads(line)
            if reply.get("id") == self.seq:
                return reply["result"]

    def call(self, name: str, **args) -> tuple[dict, bool]:
        use_id = tool(self.session, f"mcp__fleet__{name}", **args)
        result = self._rpc("tools/call", {"name": name, "arguments": args})
        text = result["content"][0]["text"]
        emit(type="user", session_id=self.session, message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": use_id, "is_error": bool(result.get("isError")), "content": [{"type": "text", "text": text}]}]})
        return result.get("structuredContent") or {"text": text}, bool(result.get("isError"))

    def close(self) -> None:
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


def hook_denies(session: str, tool_name: str, path: str) -> str | None:
    """Run the real PreToolUse hook on an edit, as the CLI would. Returns the reason if it is denied."""
    entry = json.load(open(arg("--settings")))["hooks"]["PreToolUse"][0]["hooks"][0]
    emit(type="system", subtype="hook_started", hook_event="PreToolUse", session_id=session)
    payload = {"tool_name": tool_name, "cwd": os.getcwd(), "tool_input": {"file_path": f"{os.getcwd()}/{path}"}}
    p = subprocess.run([entry["command"], *entry["args"]], input=json.dumps(payload), text=True, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"the hook failed closed (exit {p.returncode}): {p.stderr.strip()}")
    if p.stdout.strip():
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    return None


def patch_files(task: str) -> tuple[list[str], list[str]]:
    """What the task's solution changes and what it creates, from the patch, as a planning agent would know."""
    paths, new = [], []
    for chunk in open(f"{TASKS}/{task}/solution.patch").read().split("diff --git ")[1:]:
        first_line, _, rest = chunk.partition("\n")
        (new if "new file mode" in rest.split("@@")[0] else paths).append(first_line.split(" b/", 1)[1])
    return [p for p in paths if p != "CHANGELOG.md"], new


def drop_a_test() -> str:
    """Delete an existing test function, the thing the verifier parks for a human."""
    path = "tests/test_markup.py"
    text = open(path).read()
    parts = re.split(r"(?m)^(?=def test_)", text)
    open(path, "w").write("".join(parts[:-1]))
    return path


CONFLICT_BLOCK = re.compile(r"^<<<<<<< [^\n]*\n(.*?)^=======\n(.*?)^>>>>>>> [^\n]*\n", re.S | re.M)


SYNTHETIC = "# fake conflict marker: "


def resolve_by_union(path: str) -> bool:
    """Keep both sides of every conflict block in the file, but only when every line on both sides is a synthetic line-1
    comment of `conflict`: keeping both is then the correct resolution. Any other block is a real conflict between two
    solutions, which this fake cannot resolve honestly, so it refuses and leaves the file as it is."""
    text = open(path).read()
    blocks = list(CONFLICT_BLOCK.finditer(text))
    if not blocks or not all(l.startswith(SYNTHETIC) for m in blocks for l in (m.group(1) + m.group(2)).splitlines()):
        return False
    merged = CONFLICT_BLOCK.sub(lambda m: m.group(1) + m.group(2), text)
    if "<<<<<<< " in merged:
        return False
    open(path, "w").write(merged)
    return True


def sync_resolving(tools: FleetTools, plan: dict, rounds: int = 5) -> bool:
    """workspace_sync, resolving the synthetic conflict as the tool's answer says: fix the marked files, git add, sync again.
    False when it stopped on a file this fake cannot honestly resolve (it then leaves the rebase as it is)."""
    for _ in range(rounds):
        got, _ = tools.call("workspace_sync")
        if got.get("status") != "conflict":
            return True
        files = list(got.get("conflicts") or [])
        if not files or any(f != plan.get("conflict_file") for f in files) or not all(resolve_by_union(f) for f in files):
            return False
        tool(tools.session, "Bash", command=f"# keep both sides of {' '.join(files)} && git add {' '.join(files)}")
        sh("git", "add", *files)
    return False


def land(tools: FleetTools, lease: str, task: str, kind: str, plan: dict | None = None) -> dict:
    """Submit and wait, and do what the result says for what this kind can fix in its session."""
    while True:
        job, bad = tools.call("land_submit", lease_id=lease, wait=False)  # the fake handles rejections itself, between submit and wait
        if bad and job.get("denied") == "out_of_lease":  # refused before any job exists
            tools.call("lease_extend", lease_id=lease, paths=job["paths"])
            continue
        if bad:
            return job
        done, _ = tools.call("land_wait", job=job["job"])
        while done.get("state") not in ("landed", "rejected", "needs_human"):  # its wait ran out; the job is still in the lane
            done, _ = tools.call("land_wait", job=job["job"])
        reason = done.get("reason")
        if done.get("state") == "rejected" and reason == "out_of_lease":
            tools.call("lease_extend", lease_id=lease, paths=done["paths"])
        elif done.get("state") == "rejected" and reason == "rebase_conflict" and kind == "conflict":
            if not sync_resolving(tools, plan or {}):
                return done
        elif done.get("state") == "rejected" and reason == "verification_failed" and kind in ("broken", "recommit"):
            sh("git", "checkout", "-q", TRUNK_REF, "--", "rich/markup.py")
            tool(tools.session, "Bash", command="git checkout trunk/main -- rich/markup.py && git commit")
            if kind == "broken":
                sh("git", "add", "-A")
                sh("git", "commit", "-q", "--amend", "--no-edit")
            else:
                commit(task)
        else:
            return done


# A ticket's place ended without a grant (fleet's lease.Granted/Lapsed/Dropped as a lease_wait denial): ask again.
TICKET_ENDED = ("granted", "expired", "dropped")


def acquire_lease(tools, goal: str, paths: list[str], new_paths: list[str], max_calls: int = 1000) -> dict:
    """Get a lease as a patient agent does. A shared lease is granted at once (the default); an exclusive one that overlaps
    another agent's lease is denied as `queued`. A `queued` denial carries a ticket: call lease_wait on it, again while the reply is
    still `queued` (each call blocks server-side up to the configured wait), until it is granted. A ticket that ended without a
    grant is asked for again with lease_acquire. Any other denial (a conflict or timeout with no ticket, too many patterns,
    not_active, deadlock) or an unknown ticket fails with what fleet said. Every call goes through tools.call, so the stream's
    tool counts stay truthful. Returns the grant (it has lease_id; behind_trunk when trunk moved during the wait)."""
    for _ in range(max_calls):
        got, bad = tools.call("lease_acquire", goal=goal, paths=paths, new_paths=new_paths)
        while bad and got.get("denied") == "queued":
            if not got.get("ticket"):
                raise RuntimeError(f"lease_acquire: queued with no ticket: {got}")
            ticket = got["ticket"]
            got, bad = tools.call("lease_wait", ticket=ticket)
            if bad and "denied" not in got:  # an error, not a denial: e.g. the ticket is unknown to fleet
                raise RuntimeError(f"lease_wait on ticket {ticket}: {got}")
        if not bad:
            return got
        if got.get("denied") not in TICKET_ENDED:
            raise RuntimeError(f"lease_acquire: denied {got.get('denied')!r}, not a queue: {got}")
    raise RuntimeError(f"lease_acquire: no grant after {max_calls} calls")


def fleet_task(task: str, kind: str, attempt: int, session: str, state_path: str, rng: random.Random, delay: tuple[float, float],
               plan: dict | None = None) -> str:
    """One invocation of an S3 task. Returns the text of its final result."""
    plan = plan or {}
    state = json.load(open(state_path)) if os.path.exists(state_path) else {}
    tools = FleetTools(session)
    tools.call("board_intents")
    tools.call("trunk_digest")
    if kind != "diehold":
        time.sleep(rng.uniform(*delay))

    paths, new_paths = patch_files(task)
    conflict_file = plan.get("conflict_file") or "rich/console.py"
    if kind == "conflict":
        paths.append(conflict_file)
    if kind in ("broken", "recommit", "hopeless"):
        paths.append("rich/markup.py")
    if kind == "parked":
        paths.append("tests/test_markup.py")
    lease = state.get("lease")
    if lease is None:
        got = acquire_lease(tools, f"{task}: fake work", sorted(set(paths)), new_paths)
        lease = got["lease_id"]
        state["lease"] = lease
        json.dump(state, open(state_path, "w"))
        if got.get("behind_trunk"):
            tools.call("workspace_sync")
    if kind == "diehold":
        time.sleep(float(os.environ.get("BENCH_FAKE_HOLD_S", "8")))
        os._exit(3)

    if attempt > 1:  # as a sensible engineer does: start again from trunk, keeping what the lease covers
        sh("git", "fetch", "-q", "--no-tags", "trunk")
        sh("git", "reset", "-q", "--hard", TRUNK_REF, check=False)
    if kind == "conflict":
        console = open(conflict_file).read()
        open(conflict_file, "w").write(f"{SYNTHETIC}{task}\n" + console)
    apply_solution(task)
    changelog(task)
    for path in [*paths, *new_paths]:  # the hook allows what the lease covers, or this fake is wrong
        denied = hook_denies(session, "Edit", path)
        if denied:
            raise RuntimeError(f"the hook denied an edit inside the lease: {denied}")
    tool(session, "Edit", file_path="/workspace/CHANGELOG.md", old_string="", new_string="")
    if (kind in ("broken", "recommit") and attempt == 1) or kind == "hopeless":
        with open("rich/markup.py", "a") as f:
            f.write(BROKEN)
    if kind == "parked" and attempt == 1:
        tool(session, "Bash", command="sed -i ... " + drop_a_test())
    if kind == "outlease" and attempt == 1:
        denied = hook_denies(session, "Edit", "rich/markup.py")
        if not denied or "lease_extend" not in denied:
            raise RuntimeError(f"the hook should have denied rich/markup.py and named lease_extend: {denied!r}")
        tool(session, "Bash", command="echo '# fake out-of-lease edit' >> rich/markup.py")
        with open("rich/markup.py", "a") as f:
            f.write("# fake out-of-lease edit\n")
    tool(session, "Bash", command=f"cat {conflict_file} CHANGELOG.md && git apply {task}.patch")
    done = commit(task)
    if kind == "nosubmit" and attempt == 1:
        tools.close()
        return "committed; ending my turn"
    if not done:
        tools.close()
        return "nothing to commit"
    if not sync_resolving(tools, plan):
        tools.close()
        return "workspace_sync stopped on a conflict I cannot resolve; ending my turn"
    outcome = land(tools, lease, task, kind, plan)
    tools.close()
    return f"landing: {outcome.get('state')} {outcome.get('reason', '')}".strip()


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
    if kind == "killed":
        killed_session(session)
    tool(session, "Read", file_path="/workspace/CHANGELOG.md")
    tool(session, "Read", file_path=f"/workspace/{task}-notes.md")
    if plan.get("kinds", {}).get(task) == "conflict" or task == plan.get("retry_event_task"):
        emit(type="system", subtype="api_retry", attempt=1, max_retries=10, retry_delay_ms=500,
             error_status=429, error="rate_limit", session_id=session)
        emit(type="rate_limit_event", session_id=session, rate_limit_info={"status": "allowed", "utilization": 0.5})

    if kind == "hang":
        time.sleep(3600)

    text = None
    if plan.get("fleet"):
        text = fleet_task(task, kind, attempt, session, f"{state_path}.fleet", rng, (lo, hi), plan)
        if task in plan.get("own_suite", []) and attempt == 1:
            own_suite(session, plan)
    else:
        conflict_file = plan.get("conflict_file") or "rich/console.py"
        stale = open(conflict_file).read() if kind == "conflict" and attempt == 1 else None
        if stale is not None:
            tool(session, "Read", file_path=f"/workspace/{conflict_file}")
        time.sleep(rng.uniform(lo, hi))

        if attempt > 1:
            sh("git", "reset", "-q", "--hard", "refs/remotes/origin/main", check=False)
        if stale is not None:
            open(conflict_file, "w").write(f"{SYNTHETIC}{task}\n" + stale)
        apply_solution(task)
        changelog(task)
        if (kind == "broken" and attempt == 1) or kind == "hopeless":
            with open("rich/markup.py", "a") as f:
                f.write(BROKEN)
        if plan.get("advisory_leases") and os.path.exists("/shared/leases.txt"):
            with open("/shared/leases.txt", "a") as f:
                f.write(f"acquire {task} CHANGELOG.md\n")
        if kind in FLAKY_WHEN:
            add_flaky_test(task, kind, plan["test_dir"])
        tool(session, "Edit", file_path="/workspace/CHANGELOG.md", old_string="", new_string="")
        tool(session, "Bash", command=f"cat {conflict_file} CHANGELOG.md && git apply {task}.patch")
        if task in plan.get("own_suite", []) and attempt == 1:
            own_suite(session, plan)
        text = "done" if commit(task) else "nothing to commit"

    # As the real CLI reports it: modelUsage and total_cost_usd are cumulative across a resume,
    # model_usage_since_last_result and num_turns are this invocation alone.
    usage = {k: v * attempt for k, v in PER_INVOCATION.items()}
    emit(type="result", subtype="success", is_error=False, session_id=session, num_turns=3,
         duration_ms=int((time.time() - t0) * 1000), duration_api_ms=int((time.time() - t0) * 500),
         result=text, stop_reason="end_turn", terminal_reason="completed",
         total_cost_usd=round(COST * attempt, 4), permission_denials=[],
         usage={"input_tokens": usage["inputTokens"], "output_tokens": usage["outputTokens"]},
         modelUsage={MODEL: {**usage, "costUSD": COST * attempt}},
         model_usage_since_last_result={MODEL: {**PER_INVOCATION, "costUSD": COST}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
