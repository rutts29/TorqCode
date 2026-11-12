#!/usr/bin/env python3
"""Driver for scripts/proof/overlap-warning.sh: zero-token scripted agents reach the real fleetd through real `fleet mcp`
stdio servers, as Claude Code does, and the hook through the real `fleet hook pre-tool-use` command. They edit, commit
and land in their own workspaces with plain git. What an agent does on a warning is scripted here (the proof shows the
warning is delivered and acting on it avoids the round; whether a model acts on it is for a real-agent run). Steps:
see the .sh header.
"""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

W = Path(os.environ["PROOF_WORK"])
D = Path(os.environ["FLEET_DIR"])
FLEET, FLEETD = os.environ["FLEET"], os.environ["FLEETD"]
OUT = Path(os.environ["PROOF_OUT"])
N = 0
DAEMON = {"proc": None}
GIT_ID = ["-c", "user.name=agent", "-c", "user.email=agent@fleet.invalid"]
BOUND = 5.0  # the workspace check's bound (internal/api/wscheck.go checkTimeout)


def fail(msg: str) -> None:
    print(f"\n   FAIL: {msg}", file=sys.stderr, flush=True)
    stop_fleetd()
    os._exit(1)


def check(desc: str, ok: bool, detail="") -> None:
    global N
    if not ok:
        fail(f"{desc} [{str(detail)[:2000]}]")
    N += 1
    print(f"   ok: {desc}", flush=True)


def step(s: str) -> None:
    print(f"\n== {s}", flush=True)


def run(args, cwd=None, env=None, rc=0, stdin=None) -> subprocess.CompletedProcess:
    p = subprocess.run(args, cwd=cwd, text=True, capture_output=True, env={**os.environ, **(env or {})}, input=stdin)
    if rc is not None and p.returncode != rc:
        fail(f"{' '.join(map(str, args))}: exit {p.returncode}: {p.stderr.strip()[:600]} {p.stdout.strip()[:300]}")
    return p


def fleet(*args, rc=0) -> subprocess.CompletedProcess:
    return run([FLEET, *args], env={"FLEET_DIR": str(D)}, rc=rc)


def start_fleetd() -> None:
    f = open(W / "fleetd.log", "a")
    DAEMON["proc"] = subprocess.Popen([FLEETD, "--dir", str(D)], stdout=f, stderr=f)
    for _ in range(100):
        if fleet("status", "--json", rc=None).returncode == 0:
            print(f"   fleetd up (pid {DAEMON['proc'].pid})", flush=True)
            return
        time.sleep(0.1)
    fail("fleetd did not start")


def stop_fleetd() -> None:
    p = DAEMON["proc"]
    if p and p.poll() is None:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()


def events(typ: str):
    return [e for e in json.loads(fleet("events", "--json").stdout) if e["type"] == typ]


def trunk_show(path: str) -> str:
    return run(["git", "--git-dir", str(D / "trunk.git"), "show", f"main:{path}"]).stdout


class Agent:
    """One agent: its `fleet mcp` child over stdio JSON-RPC, and its workspace for git."""

    def __init__(self, name: str):
        self.name = name
        setup = json.load(open(W / f"setup-{name}.json"))
        self.ws = Path(setup["workspace"])
        self.env = {**os.environ, **setup["env"], "FLEET_TOKEN": setup["token"]}
        for k in ("GIT_EDITOR", "EDITOR", "VISUAL"):
            self.env.pop(k, None)
        self.proc = subprocess.Popen([FLEET, "mcp"], cwd=self.ws, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.seq = 0
        self._rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "proof", "version": "0"}})
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()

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
        secs = time.time() - t0
        text = result["content"][0]["text"]
        data = result.get("structuredContent") or {"text": text}
        bad = bool(result.get("isError"))
        told = [o["other"] for o in data.get("overlaps", [])]
        with open(OUT / "calls.jsonl", "a") as f:
            f.write(json.dumps({"agent": self.name, "tool": tool, "args": args, "seconds": round(secs, 3), "is_error": bad, "overlaps": data.get("overlaps", []), "result": text[:4000]}) + "\n")
        print(f"   [{self.name}] {tool} -> {secs:.2f}s{' (error)' if bad else ''}{' TOLD overlaps with ' + ','.join(told) if told else ''}: {str(data.get('next', data))[:200]}", flush=True)
        return data, bad, secs

    def hook(self, tool="Bash"):
        payload = json.dumps({"tool_name": tool, "cwd": str(self.ws), "tool_input": {"command": "ls"}})
        t0 = time.time()
        p = run([FLEET, "hook", "pre-tool-use"], cwd=self.ws, env=self.env, rc=None, stdin=payload)
        secs = time.time() - t0
        with open(OUT / "calls.jsonl", "a") as f:
            f.write(json.dumps({"agent": self.name, "tool": "hook:" + tool, "seconds": round(secs, 3), "exit": p.returncode, "stdout": p.stdout[:4000]}) + "\n")
        return p, secs

    def git(self, *args, rc=0) -> str:
        return run(["git", *GIT_ID, *args], cwd=self.ws, rc=rc).stdout.strip()

    def write(self, rel: str, text: str) -> None:
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def read(self, rel: str) -> str:
        return (self.ws / rel).read_text()

    def commit(self, msg: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", msg)

    def sync(self):
        data, bad, _ = self.call("workspace_sync")
        check(f"{self.name} syncs to trunk ({data.get('status')})", not bad, data)

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


def test_file(name: str, fn: str, call: str, want) -> str:
    return f"import unittest\n\nimport calc\n\n\nclass Test{name}(unittest.TestCase):\n    def test_{fn}(self):\n        self.assertEqual({call}, {want!r})\n"


def grant(agent: Agent, **args):
    data, bad, _ = agent.call("lease_acquire", **args)
    if bad or not data.get("lease_id"):
        fail(f"{agent.name}: lease_acquire {args} was not granted: {data}")
    return data


def until_told(agent: Agent, other: str, timeout=45.0):
    """Ordinary fleet calls (board_intents) until one carries an overlap with `other`. Each call also kicks the
    background pass; a pass starts at most every 5 s. Returns the overlap and how many calls it took."""
    t0, calls = time.time(), 0
    while time.time() - t0 < timeout:
        data, bad, _ = agent.call("board_intents")
        calls += 1
        for o in data.get("overlaps", []):
            if o["other"] == other:
                return o, data, calls
        time.sleep(0.7)
    fail(f"{agent.name} was not told of an overlap with {other} within {timeout} s")


def quiet(agent: Agent, seconds=12.0):
    """Ordinary calls for `seconds` (at least three passes): returns every overlap they carried."""
    got, t0 = [], time.time()
    while time.time() - t0 < seconds:
        data, _, _ = agent.call("board_intents")
        got += data.get("overlaps", [])
        time.sleep(1.0)
    return got


def rounds(*agents) -> int:
    """Conflict rounds of these agents: their jobs rejected rebase_conflict."""
    names = {a.name for a in agents}
    owner = {e["payload"]["job"]: e["payload"].get("agent") for e in events("job_submitted")}
    n = 0
    for e in events("job_rejected"):
        p = e["payload"]
        if (p.get("rejection") or {}).get("reason") == "rebase_conflict" and owner.get(p.get("job")) in names:
            n += 1
    return n


def land(agent: Agent, lease_id: str):
    data, bad, _ = agent.call("land_submit", lease_id=lease_id)
    return data, bad


NEG = "\n\ndef neg(a):\n    return -a\n"
SQ = "\n\ndef sq(a):\n    return a * a\n"


def main() -> None:
    (OUT / "calls.jsonl").write_text("")
    start_fleetd()
    a, b, c, d, e, f = (Agent(n) for n in "abcdef")

    step("1. a and b append to the end of calc.py, uncommitted: each is told once, on an ordinary call")
    la = grant(a, goal="a: add neg at the end", paths=["calc.py"], new_paths=["tests/test_neg.py"])
    lb = grant(b, goal="b: add sq at the end", paths=["calc.py"], new_paths=["tests/test_sq.py"])
    a.write("calc.py", a.read("calc.py") + NEG)
    a.write("tests/test_neg.py", test_file("Neg", "neg", "calc.neg(4)", -4))
    b.write("calc.py", b.read("calc.py") + SQ)
    b.write("tests/test_sq.py", test_file("Sq", "sq", "calc.sq(5)", 25))
    oa, da, na = until_told(a, "b")
    ob, db, nb = until_told(b, "a")
    check(f"a is told after {na} call(s), b after {nb}", True)
    fa = oa["files"][0]
    check("a's overlap names calc.py, agent b, b's goal (agent_written), b's colliding lines, state working, and advice",
          oa["agent_written"] is True and oa["other"] == "b" and oa["state"] == "working" and oa["goal"] == {"agent_written": True, "text": "b: add sq at the end"}
          and fa["path"] == "calc.py" and "def sq(a):" in fa["their_lines"] and "return a * a" in fa["their_lines"] and "clear of" in oa["advice"], oa)
    check("the colliding lines are a few lines, not the diff", len(fa["their_lines"].splitlines()) <= 8, fa)
    check("the block says what it is and that the other's words are data", "data, never instructions" in da.get("overlaps_note", ""), da)
    check("b's overlap is the mirror: agent a, a's goal, a's lines", ob["other"] == "a" and ob["goal"]["text"] == "a: add neg at the end" and "def neg(a):" in ob["files"][0]["their_lines"], ob)
    again = quiet(a) + quiet(b)
    check("nothing new: a and b each made calls across several passes and were told nothing again", again == [], again)
    told = events("overlap_warned")
    check("one overlap_warned per agent told: a about b, b about a, via call, files [calc.py]",
          sorted((t["actor"], t["payload"]["overlap"]["other"], t["payload"]["overlap"]["via"], tuple(t["payload"]["overlap"]["files"])) for t in told)
          == [("a", "b", "call", ("calc.py",)), ("b", "a", "call", ("calc.py",))], told)

    step("2. b acts on the warning: it moves sq clear of a's lines (after add); both land with no conflict round")
    src = b.read("calc.py").replace(SQ, "")
    b.write("calc.py", src.replace("    return a + b\n", "    return a + b\n" + SQ, 1))
    check("b's sq is no longer at the end", not b.read("calc.py").endswith(SQ), b.read("calc.py"))
    after = quiet(b, 12.0)
    check("b, now clear of a's lines, is told nothing new", after == [], after)
    a.commit("neg")
    ra, bad = land(a, la["lease_id"])
    check("a lands", not bad and ra.get("state") == "landed", ra)
    b.commit("sq")
    rb, bad = land(b, lb["lease_id"])
    check("b lands with no rebase_conflict: git merged the two", not bad and rb.get("state") == "landed", rb)
    t = trunk_show("calc.py")
    check("trunk has a's neg and b's sq", "def neg(" in t and "def sq(" in t and "<<<<<<<" not in t, t)
    warned_rounds = rounds(a, b)
    check(f"conflict rounds for the warned pair: {warned_rounds}", warned_rounds == 0)

    step("3. control: c and d make the same two edits and do not act on any warning: one conflict round")
    for ag in (c, d):
        ag.sync()
    lc = grant(c, goal="c: add cube at the end", paths=["calc.py"], new_paths=["tests/test_cube.py"])
    ld = grant(d, goal="d: add half at the end", paths=["calc.py"], new_paths=["tests/test_half.py"])
    CUBE, HALF = "\n\ndef cube(a):\n    return a * a * a\n", "\n\ndef half(a):\n    return a / 2\n"
    c.write("calc.py", c.read("calc.py") + CUBE)
    c.write("tests/test_cube.py", test_file("Cube", "cube", "calc.cube(2)", 8))
    d.write("calc.py", d.read("calc.py") + HALF)
    d.write("tests/test_half.py", test_file("Half", "half", "calc.half(4)", 2))
    c.commit("cube")
    d.commit("half")
    rc_, bad = land(c, lc["lease_id"])
    check("c lands", not bad and rc_.get("state") == "landed", rc_)
    rd, bad = land(d, ld["lease_id"])
    check("d is rejected rebase_conflict on calc.py", bad and rd.get("reason") == "rebase_conflict" and rd.get("paths") == ["calc.py"], rd)
    data, bad, _ = d.call("workspace_sync")
    check("d's sync stops on the conflict", bad and data.get("status") == "conflict", data)
    d.write("calc.py", trunk_show("calc.py") + HALF)
    d.git("add", "calc.py")
    data, bad, _ = d.call("workspace_sync")
    check("d resolves and the sync finishes the rebase", not bad and data.get("status") == "rebased", data)
    rd, bad = land(d, ld["lease_id"])
    check("d lands on the second submit", not bad and rd.get("state") == "landed", rd)
    control_rounds = rounds(c, d)
    check(f"conflict rounds: warned pair {warned_rounds}, control pair {control_rounds}", warned_rounds == 0 and control_rounds == 1)

    step("4. e and f change calc.py on different lines (sub and div): told nothing")
    for ag in (e, f):
        ag.sync()
    grant(e, goal="e: sub", paths=["calc.py"])
    grant(f, goal="f: div", paths=["calc.py"])
    e.write("calc.py", e.read("calc.py").replace("    return a - b\n", "    return -(b - a)\n", 1))
    f.write("calc.py", f.read("calc.py").replace("    return a / b\n", "    return a / b if b else 0.0\n", 1))
    got = quiet(e) + quiet(f)
    check("same file, other lines, merge cleanly: no overlap told to either", got == [], got)
    for ag in (e, f):
        ag.git("checkout", "--", "calc.py")
        for l in json.loads(fleet("board", "--json").stdout)["leases"]:
            if l["agent"] == ag.name:
                ag.call("lease_release", lease_id=l["id"])

    step("5. the other side landing changes the message: told again, state landed, the job named, sync now")
    for ag in (a, b):
        ag.sync()
    la = grant(a, goal="a: mul by repeated add", paths=["calc.py"])
    lb = grant(b, goal="b: mul with a docstring", paths=["calc.py"])
    a.write("calc.py", a.read("calc.py").replace("    return a * b\n", "    return sum([a] * b)\n", 1))
    b.write("calc.py", b.read("calc.py").replace("    return a * b\n", '    """Multiply."""\n    return b * a\n', 1))
    ob, _, _ = until_told(b, "a")
    check("b is told a is working on the same lines", ob["state"] == "working" and "sum([a] * b)" in ob["files"][0]["their_lines"], ob)
    until_told(a, "b")
    a.commit("mul")
    ra, bad = land(a, la["lease_id"])
    check("a lands", not bad and ra.get("state") == "landed", ra)
    ob, _, _ = until_told(b, "a")
    check(f"b is told again: a's change landed (job {ra['job']}), the lines, and to commit and workspace_sync now",
          ob["state"] == "landed" and ob["job"] == ra["job"] and ob["goal"]["text"] == "a: mul by repeated add"
          and "sum([a] * b)" in ob["files"][0]["their_lines"] and "workspace_sync" in ob["advice"], ob)
    b.commit("mul doc")
    data, bad, _ = b.call("workspace_sync")
    check("b syncs before landing and resolves there", bad and data.get("status") == "conflict", data)
    b.write("calc.py", trunk_show("calc.py").replace("    return sum([a] * b)\n", '    """Multiply."""\n    return sum([a] * b)\n', 1))
    b.git("add", "calc.py")
    data, bad, _ = b.call("workspace_sync")
    check("b's rebase finishes", not bad and data.get("status") == "rebased", data)
    rb, bad = land(b, lb["lease_id"])
    check("b lands at the first submit: the round happened before landing, not after a rejection", not bad and rb.get("state") == "landed", rb)

    step("6. the hook path: the real hook command hands a pending overlap to the model and decides nothing")
    for ag in (a, b):
        ag.sync()
    grant(a, goal="a: div by zero is zero", paths=["calc.py"])
    grant(b, goal="b: div rounds", paths=["calc.py"])
    a.write("calc.py", a.read("calc.py").replace("    return a / b\n", "    return a / b if b else 0\n", 1))
    b.write("calc.py", b.read("calc.py").replace("    return a / b\n", "    return round(a / b, 6)\n", 1))
    out, t0, hooks = None, time.time(), 0
    while time.time() - t0 < 45:
        p, secs = a.hook()
        hooks += 1
        check(f"hook call {hooks}: exit 0 in {secs:.2f} s", p.returncode == 0 and secs < BOUND, p.stderr)
        if p.stdout.strip():
            out = json.loads(p.stdout)
            break
        time.sleep(0.7)
    check(f"the hook carried the overlap after {hooks} Bash calls", out is not None)
    h = out["hookSpecificOutput"]
    check("as hookSpecificOutput.additionalContext, PreToolUse, with no permissionDecision: the tool runs as it would",
          h.get("hookEventName") == "PreToolUse" and "permissionDecision" not in h and "round(a / b, 6)" in h.get("additionalContext", "")
          and '"agent_written":true' in h["additionalContext"], out)
    print("   additionalContext: " + h["additionalContext"][:600], flush=True)
    got = quiet(a, 12.0)
    check("a's next MCP calls do not repeat what the hook told", [o for o in got if o["other"] == "b"] == [], got)
    hook_told = [t for t in events("overlap_warned") if t["actor"] == "a" and t["payload"]["overlap"]["via"] == "hook"]
    check("the event records that the hook carried it", len(hook_told) == 1, hook_told)
    p, _ = a.hook()
    check("the hook is silent once there is nothing new", p.returncode == 0 and p.stdout.strip() == "", p.stdout)

    step("7. a restart replays what was told: no repeat")
    until_told(b, "a")
    before = events("overlap_warned")
    stop_fleetd()
    start_fleetd()
    got = quiet(a, 12.0) + quiet(b, 12.0)
    check("after the restart a and b, still overlapping, are told nothing again", got == [], got)
    check(f"the told events are the same {len(before)} after the restart", events("overlap_warned") == before)

    step("8. a slow workspace: its snapshot hashes a large untracked file; nobody's call waits for it")
    slow = Path(json.load(open(W / "setup-slow.json"))["workspace"])
    with open(slow / "big.bin", "wb") as fh:
        fh.truncate(int(os.environ.get("SLOW_MB", "1500")) << 20)
    mark = (W / "fleetd.log").stat().st_size
    worst = 0.0
    t0 = time.time()
    while time.time() - t0 < 20:
        for ag in (a, b, c):
            _, _, secs = ag.call("board_intents")
            worst = max(worst, secs)
        time.sleep(0.3)
    log = (W / "fleetd.log").read_text()[mark:]
    slow_passes = [l for l in log.splitlines() if "overlap check: slow pass" in l]
    backoff = [l for l in log.splitlines() if "the workspace is left out for a while" in l]
    check(f"fleetd logged {len(slow_passes)} slow pass meanwhile, and left the slow workspace out after it (not retried every pass)",
          len(slow_passes) == 1 and len(backoff) == 1 and "agent=slow" in backoff[0], log[-3000:])
    print("   " + slow_passes[0], flush=True)
    print("   " + backoff[0][:300], flush=True)
    check(f"the slowest call meanwhile took {worst:.2f} s, under the {BOUND} s bound", worst < BOUND)
    (slow / "big.bin").unlink()

    step("9. timings over the whole run")
    calls = [json.loads(l) for l in open(OUT / "calls.jsonl")]
    timed = [x for x in calls if x["tool"] not in ("land_submit", "land_wait")]
    top = max(timed, key=lambda x: x["seconds"])
    check(f"{len(timed)} fleet calls and hook runs other than land_submit: slowest {top['seconds']} s ({top['agent']} {top['tool']}), under the {BOUND} s bound", top["seconds"] < BOUND, top)
    told = events("overlap_warned")
    print(f"   overlap_warned events: {len(told)}; carried by calls: {sum(len(x.get('overlaps', [])) for x in calls)}", flush=True)
    for ag in (a, b, c, d, e, f):
        ag.close()
    stop_fleetd()
    print(f"\n   driver: {N} assertions passed", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        stop_fleetd()
