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


def du(path: Path) -> int:
    n = 0
    for root, _, files in os.walk(path):
        for x in files:
            try:
                n += os.lstat(os.path.join(root, x)).st_size
            except FileNotFoundError:
                pass
    return n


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
    a, b, c, d, e, f, g, h, i, j, k, l, m, n = (Agent(x) for x in "abcdefghijklmn")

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
        for le in json.loads(fleet("board", "--json").stdout)["leases"]:
            if le["agent"] == ag.name:
                ag.call("lease_release", lease_id=le["id"])

    step("5. (fresh pair g, h) the other side landing changes the message: told again, state landed, the job named, sync now")
    for ag in (g, h):
        ag.sync()
    lg = grant(g, goal="g: mul by repeated add", paths=["calc.py"])
    lh = grant(h, goal="h: mul with a docstring", paths=["calc.py"])
    g.write("calc.py", g.read("calc.py").replace("    return a * b\n", "    return sum([a] * b)\n", 1))
    h.write("calc.py", h.read("calc.py").replace("    return a * b\n", '    """Multiply."""\n    return b * a\n', 1))
    ob, _, _ = until_told(h, "g")
    check("h is told g is working on the same lines", ob["state"] == "working" and "sum([a] * b)" in ob["files"][0]["their_lines"], ob)
    until_told(g, "h")
    g.commit("mul")
    rg, bad = land(g, lg["lease_id"])
    check("g lands", not bad and rg.get("state") == "landed", rg)
    ob, _, _ = until_told(h, "g")
    check(f"h is told again: g's change landed (job {rg['job']}), the lines, and to commit and workspace_sync now",
          ob["state"] == "landed" and ob["job"] == rg["job"] and ob["goal"]["text"] == "g: mul by repeated add"
          and "sum([a] * b)" in ob["files"][0]["their_lines"] and "workspace_sync" in ob["advice"], ob)
    h.commit("mul doc")
    data, bad, _ = h.call("workspace_sync")
    check("h syncs before landing and resolves there", bad and data.get("status") == "conflict", data)
    h.write("calc.py", trunk_show("calc.py").replace("    return sum([a] * b)\n", '    """Multiply."""\n    return sum([a] * b)\n', 1))
    h.git("add", "calc.py")
    data, bad, _ = h.call("workspace_sync")
    check("h's rebase finishes", not bad and data.get("status") == "rebased", data)
    rh, bad = land(h, lh["lease_id"])
    check("h lands at the first submit: the round happened before landing, not after a rejection", not bad and rh.get("state") == "landed", rh)

    step("6. the hook path (fresh pair i, j): the real hook command hands a pending overlap to the model and decides nothing; the next MCP call still carries it once")
    for ag in (i, j):
        ag.sync()
    grant(i, goal="i: div by zero is zero", paths=["calc.py"])
    grant(j, goal="j: div rounds", paths=["calc.py"])
    i.write("calc.py", i.read("calc.py").replace("    return a / b\n", "    return a / b if b else 0\n", 1))
    j.write("calc.py", j.read("calc.py").replace("    return a / b\n", "    return round(a / b, 6)\n", 1))
    out, t0, hooks = None, time.time(), 0
    while time.time() - t0 < 45:
        p, secs = i.hook()
        hooks += 1
        check(f"hook call {hooks}: exit 0 in {secs:.2f} s", p.returncode == 0 and secs < BOUND, p.stderr)
        if p.stdout.strip():
            out = json.loads(p.stdout)
            break
        time.sleep(0.7)
    check(f"the hook carried the overlap after {hooks} Bash calls", out is not None)
    hso = out["hookSpecificOutput"]
    check("as hookSpecificOutput.additionalContext, PreToolUse, with no permissionDecision: the tool runs as it would",
          hso.get("hookEventName") == "PreToolUse" and "permissionDecision" not in hso and "round(a / b, 6)" in hso.get("additionalContext", "")
          and '"agent_written":true' in hso["additionalContext"], out)
    print("   additionalContext: " + hso["additionalContext"][:600], flush=True)
    data, _, _ = i.call("board_intents")
    via_call = [o for o in data.get("overlaps", []) if o["other"] == "j"]
    check("i's next MCP call carries it too (the hook telling does not spend the once: Claude Code may drop additionalContext)",
          len(via_call) == 1 and "round(a / b, 6)" in via_call[0]["files"][0]["their_lines"], data)
    got = quiet(i, 12.0)
    check("after that, i's MCP calls do not repeat it", [o for o in got if o["other"] == "j"] == [], got)
    p, _ = i.hook()
    check("the hook is silent once there is nothing new", p.returncode == 0 and p.stdout.strip() == "", p.stdout)
    told_i = sorted(t["payload"]["overlap"]["via"] for t in events("overlap_warned") if t["actor"] == "i")
    check(f"the events record both routes, one each: {told_i}", told_i == ["call", "hook"], told_i)

    step("7. a restart replays what was told: no repeat")
    until_told(j, "i")
    before = events("overlap_warned")
    stop_fleetd()
    start_fleetd()
    got = quiet(i, 12.0) + quiet(j, 12.0)
    check("after the restart i and j, still overlapping, are told nothing again", got == [], got)
    check(f"the told events are the same {len(before)} after the restart", events("overlap_warned") == before)

    step("8. the snapshot store stays bounded: a 1.5 GB file is not stored, a file rewritten every half second is held one pass at most, and too many bytes back the workspace off")
    slow = Path(json.load(open(W / "setup-slow.json"))["workspace"])
    store = D / "scratch" / "overlap-objects"
    with open(slow / "big.bin", "wb") as fh:
        fh.truncate(int(os.environ.get("SLOW_MB", "1500")) << 20)
    (slow / "calc.py").write_text((slow / "calc.py").read_text() + "\n# slow was here\n")
    worst, most, t0, rewrites = 0.0, 0, time.time(), 0
    while time.time() - t0 < 30:
        (slow / "churn.txt").write_bytes(os.urandom(1_800_000))  # under the 2 MiB per-file bound: stored, then emptied
        rewrites += 1
        for ag in (a, b, c):
            _, _, secs = ag.call("board_intents")
            worst = max(worst, secs)
        most = max(most, du(store))
        time.sleep(0.5)
    check(f"{rewrites} rewrites of a 1.8 MB file over 30 s (about six passes), and a 1.5 GB file beside it: the store peaked at {most} bytes (bound: one pass's objects, under 4 MiB here)", most < 4 << 20, most)
    check(f"the slowest call meanwhile took {worst:.2f} s, under the {BOUND} s bound", worst < BOUND)
    (slow / "big.bin").unlink()
    (slow / "churn.txt").unlink()
    mark = (W / "fleetd.log").stat().st_size
    for x in range(20):
        (slow / f"bulk{x}.txt").write_bytes(os.urandom(1_900_000))  # 38 MB: over the 32 MiB one snapshot may stage
    t0 = time.time()
    backoff = []
    while time.time() - t0 < 30 and not backoff:
        a.call("board_intents")
        backoff = [x for x in (W / "fleetd.log").read_text()[mark:].splitlines() if "the workspace is left out for a while" in x and "bound=bytes" in x]
        time.sleep(1.0)
    check("38 MB of changed files: the workspace is left out for a while, said in the log", len(backoff) == 1 and "agent=slow" in backoff[0], backoff)
    print("   " + backoff[0][:300], flush=True)
    check(f"and nothing of it stayed in the store: {du(store)} bytes", du(store) < 4 << 20, du(store))
    for x in range(20):
        (slow / f"bulk{x}.txt").unlink()

    step("8b. one agent lands twice, each landing colliding in another file with the same unsynced agent: told once")
    for ag in (k, l):
        ag.sync()
    T = "tests/test_calc.py"
    lk = grant(k, goal="k: add", paths=["calc.py"])
    grant(l, goal="l: add and its test", paths=["calc.py", T])
    l.write("calc.py", l.read("calc.py").replace("    return a + b\n", "    return b + a  # l\n", 1))
    l.write(T, l.read(T).replace("calc.add(2, 3), 5", "calc.add(1, 4), 5"))
    k.write("calc.py", k.read("calc.py").replace("    return a + b\n", "    return a + b  # k\n", 1))
    k.commit("add")
    r1, bad = land(k, lk["lease_id"])
    check("k lands its first change (calc.py)", not bad and r1.get("state") == "landed", r1)
    k.sync()
    lk = grant(k, goal="k: add's test", paths=[T])
    k.write(T, k.read(T).replace("calc.add(2, 3), 5", "calc.add(3, 2), 5"))
    k.commit("test")
    r2, bad = land(k, lk["lease_id"])
    check("k lands its second change (the test)", not bad and r2.get("state") == "landed", r2)
    ol, _, _ = until_told(l, "k")
    by = {f["path"]: f.get("landed_by") for f in ol["files"]}
    check(f"l is told one overlap with k, each file naming its landing: {by}",
          ol["state"] == "landed" and by == {"calc.py": f"k (job {r1['job']})", T: f"k (job {r2['job']})"}, ol)
    again = quiet(l, 30.0)
    told_l = [t for t in events("overlap_warned") if t["actor"] == "l"]
    check(f"30 s more of calls (six passes): nothing again; overlap_warned events for l: {len(told_l)}", again == [] and len(told_l) == 1, (again, told_l))

    step("8c. a flood held back: n rewrites its colliding line every 3 s; m is told once, then the newest after the interval with the count held back")
    for ag in (m, n):
        ag.sync()
    grant(m, goal="m: sub", paths=["calc.py"])
    grant(n, goal="n: sub", paths=["calc.py"])
    m.write("calc.py", m.read("calc.py").replace("    return a - b\n", "    return -(b - a)  # m\n", 1))
    base_n = n.read("calc.py")
    n.write("calc.py", base_n.replace("    return a - b\n", "    return a - b  # n v0\n", 1))
    check("m and n each changed sub's line", "# m" in m.read("calc.py") and "# n v0" in n.read("calc.py"))
    first, _, _ = until_told(m, "n")
    t_first = time.time()
    flood, v = [], 0
    while time.time() - t_first < 45:
        v += 1
        n.write("calc.py", base_n.replace("    return a - b\n", f"    return a - b  # n v{v}\n", 1))
        data, _, _ = m.call("board_intents")
        flood += data.get("overlaps", [])
        time.sleep(3.0)
    check(f"{v} changes to n's colliding line in 45 s: none told meanwhile", flood == [], flood)
    later = []
    while time.time() - t_first < 150 and not later:
        data, _, _ = m.call("board_intents")
        later = [o for o in data.get("overlaps", []) if o["other"] == "n"]
        when = time.time() - t_first
        time.sleep(2.0)
    check(f"told again {when:.0f} s after the first telling (the interval is 120 s)", len(later) == 1 and when >= 119, (when, later))
    ok_ = later[0]
    check(f"the newest version, with held_back {ok_.get('held_back')} (versions seen by passes and not told)",
          f"# n v{v}" in ok_["files"][0]["their_lines"] and ok_.get("held_back", 0) >= 5, ok_)
    told_m = [t for t in events("overlap_warned") if t["actor"] == "m"]
    check(f"m's overlap_warned: {len(told_m)} for {v + 1} versions", len(told_m) == 2, told_m)

    step("9. timings over the whole run")
    calls = [json.loads(l) for l in open(OUT / "calls.jsonl")]
    timed = [x for x in calls if x["tool"] not in ("land_submit", "land_wait")]
    top = max(timed, key=lambda x: x["seconds"])
    check(f"{len(timed)} fleet calls and hook runs other than land_submit: slowest {top['seconds']} s ({top['agent']} {top['tool']}), under the {BOUND} s bound", top["seconds"] < BOUND, top)
    told = events("overlap_warned")
    print(f"   overlap_warned events: {len(told)}; carried by calls: {sum(len(x.get('overlaps', [])) for x in calls)}", flush=True)
    for ag in (a, b, c, d, e, f, g, h, i, j, k, l, m, n):
        ag.close()
    stop_fleetd()
    print(f"\n   driver: {N} assertions passed", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        stop_fleetd()
