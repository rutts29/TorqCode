#!/usr/bin/env python3
"""Driver for scripts/proof/mcp-turns.sh: three zero-token fake agents reach the real fleetd through the real
`fleet mcp` server, as Claude Code does, on the Rich smoke trunk.

  c (before): the old protocol, one task on its own file: board_intents, trunk_digest, lease_acquire,
              workspace_sync, land_submit (wait=false), land_wait.
  a (after):  one task on the hub file rich/console.py: lease_acquire, workspace_sync, land_submit.
  b (after):  another task on the same hub file. Its first lease_acquire is denied after the default wait,
              with a ticket; it waits on the ticket (asking for 900 s, which is capped), looks at its place
              while the holder is landing (the denial names the job), then lease_wait returns the grant.

The only simulated thing is an agent's thinking time: a holds its lease for HOLD_S while it "edits". The calls,
their timing, the daemon, the verifier and the landings are real. Every assertion fails loudly.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TASKS = ROOT / "bench" / "tasks"
OUT = Path(os.environ["PROOF_OUT"])  # docs/proof/mcp-turns
WORK = Path(os.environ["PROOF_WORK"])
HOLD_S = float(os.environ.get("MCP_TURNS_HOLD_S", "140"))
RESULT_CHARS = 6000

LOG = []
LOCK = threading.Lock()


def fail(msg: str) -> None:
    print(f"\n   FAIL: {msg}", file=sys.stderr, flush=True)
    os._exit(1)


def check(desc: str, ok: bool, detail="") -> None:
    if not ok:
        fail(f"{desc} [{str(detail)[:600]}]")
    print(f"   ok: {desc}", flush=True)


def sh(cwd, *cmd, check_rc=True) -> str:
    p = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)
    if check_rc and p.returncode != 0:
        fail(f"{' '.join(cmd)} in {cwd}: {p.stderr.strip()[:400]}")
    return p.stdout.strip()


class Agent:
    """One agent's `fleet mcp` child, spoken to over stdio JSON-RPC, one call at a time, as a session does."""

    def __init__(self, name: str):
        self.name = name
        setup = json.load(open(WORK / "out" / f"setup-{name}.safe.json"))
        self.ws = Path(setup["workspace"])
        env = {**os.environ, **setup["env"], "FLEET_TOKEN": os.environ[f"TOKEN_{name}"]}
        self.proc = subprocess.Popen([os.environ["FLEET"], "mcp"], cwd=self.ws, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)
        self.seq = 0
        self.calls = []
        self._rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "proof", "version": "0"}})
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()
        sh(self.ws, "git", "config", "user.name", name)
        sh(self.ws, "git", "config", "user.email", f"{name}@fleet.invalid")

    def _rpc(self, method, params):
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                fail(f"fleet mcp of {self.name} went away during {method}")
            reply = json.loads(line)
            if reply.get("id") == self.seq:
                return reply["result"]

    def call(self, tool: str, **args):
        t0 = time.time()
        result = self._rpc("tools/call", {"name": tool, "arguments": args})
        secs = round(time.time() - t0, 2)
        text = result["content"][0]["text"]
        data = result.get("structuredContent") or {"text": text}
        bad = bool(result.get("isError"))
        rec = {"agent": self.name, "tool": tool, "args": args, "seconds": secs, "is_error": bad, "result": text[:RESULT_CHARS]}
        self.calls.append(rec)
        with LOCK:
            LOG.append(rec)
            with open(OUT / "calls.jsonl", "a") as f:
                f.write(json.dumps(rec) + "\n")
        print(f"   [{self.name}] {tool}{' (error)' if bad else ''} {secs}s: {str(data.get('next', data))[:150]}", flush=True)
        return data, bad, secs

    def tools(self):
        return [c["tool"] for c in self.calls]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


def task_paths(task: str):
    """What the task's solution changes and creates, from its patch: what a planning agent knows before it edits."""
    paths, new = [], []
    for chunk in (TASKS / task / "solution.patch").read_text().split("diff --git ")[1:]:
        first, _, rest = chunk.partition("\n")
        (new if "new file mode" in rest.split("@@")[0] else paths).append(first.split(" b/", 1)[1])
    return [p for p in paths if p != "CHANGELOG.md"], new


def edit_and_commit(agent: Agent, task: str):
    sh(agent.ws, "git", "apply", "--whitespace=nowarn", str(TASKS / task / "solution.patch"))
    sh(agent.ws, "git", "add", "-A")
    sh(agent.ws, "git", "commit", "-qm", f"{task}: fake work")


def goal_of(task: str) -> str:
    return f"{task}: change {', '.join(task_paths(task)[0])}"


def trunk_tip() -> str:
    return sh(".", "git", "--git-dir", os.environ["TRUNK"], "rev-parse", "refs/heads/main")


def old_protocol(c: Agent, task: str):
    """What the first protocol text told an agent to do."""
    paths, new = task_paths(task)
    c.call("board_intents")
    c.call("trunk_digest")
    got, bad, _ = c.call("lease_acquire", goal=goal_of(task), paths=paths, new_paths=new)
    check("c: granted", not bad and "lease_id" in got, got)
    edit_and_commit(c, task)
    c.call("workspace_sync")
    job, bad, _ = c.call("land_submit", lease_id=got["lease_id"], wait=False)
    check("c: land_submit(wait=false) returns the job at once, not an outcome", not bad and job.get("state") not in ("landed", "rejected"), job)
    done, _, _ = c.call("land_wait", job=job["job"])
    while done.get("state") not in ("landed", "rejected", "needs_human"):
        done, _, _ = c.call("land_wait", job=job["job"])
    return done


def a_task(a: Agent, state: dict):
    task = "print-empty-end"
    paths, new = task_paths(task)
    got, bad, _ = a.call("lease_acquire", goal=goal_of(task), paths=paths, new_paths=new)
    state["a_acquire"] = got
    if bad:
        fail(f"a: lease_acquire denied: {got}")
    if got.get("behind_trunk"):
        a.call("workspace_sync")
    time.sleep(HOLD_S)  # the agent's thinking and editing time: the lease stays held
    edit_and_commit(a, task)
    state["a_submitting"] = time.time()
    state["a_submit_event"].set()
    done, bad, _ = a.call("land_submit", lease_id=got["lease_id"])
    state["a_done"] = done
    state["a_landed_event"].set()


def b_task(b: Agent, state: dict):
    task = "softwrap-style"
    paths, new = task_paths(task)
    goal = goal_of(task)
    time.sleep(2)  # a asked first
    d1, bad, secs = b.call("lease_acquire", goal=goal, paths=paths, new_paths=new)
    state["b_denial_wait"] = (d1, bad, secs)
    ticket = d1.get("ticket")
    if not ticket:
        fail(f"b: no ticket in the denial: {d1}")
    # An agent asking to wait 15 minutes on its ticket gets the configured minute, and is told so.
    state["b_denial_900"] = b.call("lease_wait", ticket=ticket, wait_seconds=900)
    state["a_submit_event"].wait()
    time.sleep(6)  # a's land_submit has queued its job and froze the lease by now
    state["b_look_frozen"] = b.call("lease_wait", ticket=ticket, wait_seconds=0)  # a look: no blocking
    state["a_landed_event"].wait()  # an agent working elsewhere would come back here, later
    got, bad3, _ = b.call("lease_wait", ticket=ticket)
    state["b_acquire"] = got
    if bad3:
        fail(f"b: lease_wait after a landed did not return the grant: {got}")
    if got.get("behind_trunk"):
        b.call("workspace_sync")
    edit_and_commit(b, task)
    done, _, _ = b.call("land_submit", lease_id=got["lease_id"])
    state["b_done"] = done


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "calls.jsonl").write_text("")
    t0_trunk = trunk_tip()
    c, a, b = Agent("c"), Agent("a"), Agent("b")  # all three workspaces start from the same trunk

    print("\n== before: the old protocol, one task alone (c)")
    done = old_protocol(c, "proxy-isatty")
    check("c: landed", done.get("state") == "landed", done)
    before = c.tools()
    check("c: six MCP calls for one task", len(before) == 6, before)
    c_sha = done["sha"]
    check("trunk's tip is c's landing", trunk_tip() == c_sha, (trunk_tip(), c_sha))

    print("\n== after: a and b want the same hub file, rich/console.py")
    state = {"a_submit_event": threading.Event(), "a_landed_event": threading.Event()}
    ta = threading.Thread(target=a_task, args=(a, state))
    tb = threading.Thread(target=b_task, args=(b, state))
    ta.start()
    tb.start()
    ta.join(timeout=1800)
    tb.join(timeout=1800)
    check("both agents finished", not ta.is_alive() and not tb.is_alive())

    print("\n== assertions")
    # a: three calls, the grant carries the board and the digest, and the digest says c landed
    check("a: lease_acquire, workspace_sync, land_submit: three calls for the whole task", a.tools() == ["lease_acquire", "workspace_sync", "land_submit"], a.tools())
    ga = state["a_acquire"]
    entries = ga["digest"]["entries"]
    check("a: the grant carries the digest, with c's landing, not in a's workspace", [e["sha"] for e in entries] == [c_sha] and entries[0]["in_workspace"] is False, entries)
    check("a: the grant carries the board, with a's own intent", any(i["agent"] == "a" for i in ga["board"]["intents"]), ga["board"])
    check("a: the grant says sync first", ga["behind_trunk"] is True and "workspace_sync" in ga["next"], ga["next"])
    check("a: landed through the one land_submit call", state["a_done"]["state"] == "landed" and "sha" in state["a_done"], state["a_done"])

    # b: the denial inside the short wait, with a ticket and what it needs to do something else
    d1, bad, secs = state["b_denial_wait"]
    check("b: the first lease_acquire was denied, queued with a ticket", bad and d1.get("denied") == "queued" and d1.get("ticket") and d1.get("position") == 1, d1)
    check(f"b: within the short wait ({secs}s, window 55-90 s)", 55 <= secs <= 90, secs)
    blk = d1["blockers"][0]
    check("b: the blocker is a, with its goal quoted as data", blk["agent"] == "a" and blk["goal"] == {"agent_written": True, "text": goal_of("print-empty-end")}, blk)
    check("b: the free time is there (TTL left and a timestamp)", isinstance(blk["ttl_left_seconds"], int) and blk["ttl_left_seconds"] > 0 and "Z" in blk["free_by"], blk)
    for want in (f"You hold ticket {d1['ticket']} at position 1 behind a", "Expected free", "call lease_wait with that ticket (it blocks, costs nothing, and returns the grant)",
                 "work on another part of your task and call lease_wait later", "call lease_drop if you no longer need these paths"):
        check(f"b: next says {want!r}", want in d1["next"], d1["next"])
    check("b: and never tells it to wait by calling lease_acquire again", "blocks until" not in d1["next"] and "call lease_acquire" not in d1["next"], d1["next"])

    d9, bad9, secs9 = state["b_denial_900"]
    check("b: lease_wait with 900 s is still queued", bad9 and d9.get("denied") == "queued" and d9.get("ticket") == d1["ticket"], d9)
    check(f"b: and returned at the configured minute, not at 900 s ({secs9}s, window 55-90 s)", 55 <= secs9 <= 90, secs9)
    check("b: the reply says the wait was capped, to 60 s", d9.get("wait_capped_to_seconds") == 60 and "capped at the configured 1m0s" in d9["next"] and "15m0s" in d9["next"], d9["next"])
    check("b: and the first denial does not say it", "wait_capped_to_seconds" not in d1 and "capped" not in d1["next"], d1["next"])

    d2, bad2, secs2 = state["b_look_frozen"]
    blk2 = d2["blockers"][0]
    check("b: a look at the ticket while a is landing returns at once", secs2 < 5, secs2)
    check("b: and shows a frozen in landing, naming a's landing job and when it frees", bad2 and d2["denied"] == "queued" and blk2["frozen_in_landing"] is True and blk2["job"] == state["a_done"]["job"] and f"when job {blk2['job']} lands" in d2["next"], (blk2, d2["next"]))

    gb = state["b_acquire"]
    check("b's task, once a landed: lease_wait (the grant), workspace_sync, land_submit: three calls", b.tools()[3:] == ["lease_wait", "workspace_sync", "land_submit"], b.tools())
    check("b's whole contention: one denial with a ticket, two waits on it (900 s capped, a look), then the three", b.tools() == ["lease_acquire", "lease_wait", "lease_wait", "lease_wait", "workspace_sync", "land_submit"], b.tools())
    check("b: the grant is a lease_acquire grant: lease, board and digest with a's landing, so no trunk_digest was needed", gb.get("lease_id") and "board" in gb and any(e["agent"] == "a" for e in gb["digest"]["entries"]) and gb["behind_trunk"] is True, gb)
    check("b: landed through the one land_submit call", state["b_done"]["state"] == "landed", state["b_done"])
    check("none of the three agents called board_intents or trunk_digest after the first protocol's c", not any(x in ("board_intents", "trunk_digest") for ag in (a, b) for x in ag.tools()))

    # trunk: three squashed landings on top of the start, in order c, a, b
    n = int(sh(".", "git", "--git-dir", os.environ["TRUNK"], "rev-list", "--count", f"{t0_trunk}..refs/heads/main"))
    check("trunk has exactly three new commits", n == 3, n)
    check("trunk's tip is b's landing", trunk_tip() == state["b_done"]["sha"], (trunk_tip(), state["b_done"]))
    console = sh(".", "git", "--git-dir", os.environ["TRUNK"], "show", "refs/heads/main:rich/console.py")
    for task in ("print-empty-end", "softwrap-style"):
        chunk = next(c_ for c_ in (TASKS / task / "solution.patch").read_text().split("diff --git ")[1:] if c_.startswith("a/rich/console.py"))
        added = [ln[1:] for ln in chunk.splitlines() if ln.startswith("+") and not ln.startswith("+++") and len(ln.strip()) > 12]
        check(f"the hub file on trunk holds {task}'s {len(added)} added lines", added and all(ln in console for ln in added), added[:3])

    summary = {
        "hold_seconds_simulated_for_a": HOLD_S,
        "before_old_protocol_calls_per_task": {"c": before},
        "after_new_protocol_calls_per_task": {"a": a.tools(), "b_after_denials": b.tools()[3:]},
        "calls_total": {n_: len(x.calls) for n_, x in (("c", c), ("a", a), ("b", b))},
        "b_denial_seconds": secs,
        "b_wait_900_denial_seconds": secs9,
        "b_wait_900_next": d9["next"],
        "b_denial_next": d1["next"],
        "b_frozen_denial_next": d2["next"],
        "mean_calls_per_landed_task": {"before": len(before), "after": (len(a.tools()) + len(b.tools()[3:])) / 2},
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print("\n" + json.dumps(summary, indent=2))
    for ag in (c, a, b):
        ag.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
