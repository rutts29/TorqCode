#!/usr/bin/env python3
"""Driver for scripts/proof/shared-leases.sh: zero-token agents a, b, c, d reach the real fleetd through real `fleet mcp`
stdio servers, as Claude Code does, and edit, commit and land in their own workspaces with plain git. The verifier is a
local command running the repo's unittest suite on the exact commit under verification. Steps 1-7: see the .sh header.
"""
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

W = Path(os.environ["PROOF_WORK"])
D = Path(os.environ["FLEET_DIR"])
FLEET, FLEETD, OLD_FLEETD = os.environ["FLEET"], os.environ["FLEETD"], os.environ["OLD_FLEETD"]
OUT = Path(os.environ["PROOF_OUT"])
N = 0
DAEMON = {"proc": None}
GIT_ID = ["-c", "user.name=agent", "-c", "user.email=agent@fleet.invalid"]


def fail(msg: str) -> None:
    print(f"\n   FAIL: {msg}", file=sys.stderr, flush=True)
    stop_fleetd()
    os._exit(1)


def check(desc: str, ok: bool, detail="") -> None:
    global N
    if not ok:
        fail(f"{desc} [{str(detail)[:1500]}]")
    N += 1
    print(f"   ok: {desc}", flush=True)


def step(s: str) -> None:
    print(f"\n== {s}", flush=True)


def run(args, cwd=None, env=None, rc=0) -> subprocess.CompletedProcess:
    p = subprocess.run(args, cwd=cwd, text=True, capture_output=True, env={**os.environ, **(env or {})})
    if rc is not None and p.returncode != rc:
        fail(f"{' '.join(map(str, args))}: exit {p.returncode}: {p.stderr.strip()[:600]} {p.stdout.strip()[:300]}")
    return p


def fleet(*args, rc=0, d=D, env=None) -> subprocess.CompletedProcess:
    return run([FLEET, *args], env={"FLEET_DIR": str(d), **(env or {})}, rc=rc)


def start_fleetd(binary=None, d=D, log="fleetd.log") -> None:
    f = open(W / log, "a")
    DAEMON["proc"] = subprocess.Popen([binary or FLEETD, "--dir", str(d)], stdout=f, stderr=f)
    for _ in range(100):
        if fleet("status", "--json", rc=None, d=d).returncode == 0:
            print(f"   fleetd up (pid {DAEMON['proc'].pid}, {binary or FLEETD})", flush=True)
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


def set_config(d=D, **kv) -> None:
    p = d / "config.json"
    c = json.loads(p.read_text())
    c.update(kv)
    p.write_text(json.dumps(c, indent=1))


def trunk_show(path: str) -> str:
    return run(["git", "--git-dir", str(D / "trunk.git"), "show", f"main:{path}"]).stdout


class Agent:
    """One agent: its `fleet mcp` child over stdio JSON-RPC, and its workspace for git."""

    def __init__(self, name: str):
        self.name = name
        setup = json.load(open(W / f"setup-{name}.json"))
        self.ws = Path(setup["workspace"])
        env = {**os.environ, **setup["env"], "FLEET_TOKEN": setup["token"]}
        for k in ("GIT_EDITOR", "EDITOR", "VISUAL"):  # an agent's shell has no editor
            env.pop(k, None)
        self.proc = subprocess.Popen([FLEET, "mcp"], cwd=self.ws, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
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
        with open(OUT / "calls.jsonl", "a") as f:
            f.write(json.dumps({"agent": self.name, "tool": tool, "args": args, "seconds": round(secs, 2), "is_error": bad, "result": text[:6000]}) + "\n")
        print(f"   [{self.name}] {tool} {json.dumps(args)} -> {secs:.2f}s{' (error)' if bad else ''}: {str(data.get('next', data))[:400]}", flush=True)
        return data, bad, secs

    def git(self, *args, rc=0) -> str:
        return run(["git", *GIT_ID, *args], cwd=self.ws, rc=rc).stdout.strip()

    def write(self, rel: str, text: str) -> None:
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def append(self, rel: str, text: str) -> None:
        self.write(rel, (self.ws / rel).read_text() + text)

    def commit(self, msg: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", msg)

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


def test_file(name: str, fn: str, call: str, want) -> str:
    return f"import unittest\n\nimport calc\n\n\nclass Test{name}(unittest.TestCase):\n    def test_{fn}(self):\n        self.assertEqual({call}, {want!r})\n"


def grant(agent: Agent, **args):
    data, bad, secs = agent.call("lease_acquire", **args)
    if bad or not data.get("lease_id"):
        fail(f"{agent.name}: lease_acquire {args} was not granted: {data}")
    return data, secs


def land(agent: Agent, lease_id: str):
    data, bad, _ = agent.call("land_submit", lease_id=lease_id)
    return data, bad


def main() -> None:
    (OUT / "calls.jsonl").write_text("")
    start_fleetd()
    a, b, c, d = Agent("a"), Agent("b"), Agent("c"), Agent("d")

    step("1. a and b lease calc.py at once (shared): each grant names the other, each has its own fencing epoch")
    ga, _ = grant(a, goal="a: add pow next to add", paths=["calc.py"], new_paths=["tests/test_pow.py"])
    check("a's grant is shared and names nobody else yet", ga.get("shared") is True and not ga.get("others"), ga)
    gb, secs = grant(b, goal="b: add mod at the end", paths=["calc.py"], new_paths=["tests/test_mod.py"])
    check(f"b's grant on the same file comes at once ({secs:.2f} s, under 1.5 s; lease_wait is 3 s): no wait, no ticket", secs < 1.5 and gb.get("shared") is True and "ticket" not in gb, gb)
    o = (gb.get("others") or [{}])[0]
    check("b's grant names a in others: agent, lease, goal as a's quoted words (agent_written)",
          len(gb["others"]) == 1 and o.get("agent") == "a" and o.get("lease_id") == ga["lease_id"] and o.get("agent_written") is True
          and o["goal"] == {"agent_written": True, "text": "a: add pow next to add"}, gb)
    check("b's next sentence names a and says the conflict, if any, is found at landing", "a" in gb["next"] and "lands second" in gb["next"], gb["next"])
    ga2, _ = a.call("lease_extend", lease_id=ga["lease_id"], paths=["calc.py"])[0:2]
    check("a's next answer (lease_extend) names b in others", any(x.get("agent") == "b" and x["goal"]["text"] == "b: add mod at the end" for x in ga2.get("others", [])), ga2)
    board = json.loads(fleet("board", "--json").stdout)
    live = {l["id"]: l for l in board["leases"]}
    la, lb = live[ga["lease_id"]], live[gb["lease_id"]]
    check(f"the board holds both leases on calc.py, shared, with different epochs ({la['epoch']} and {lb['epoch']})",
          la.get("shared") and lb.get("shared") and la["epoch"] != lb["epoch"] and "calc.py" in la["paths"] and "calc.py" in lb["paths"], board)

    step("2. two edits to calc.py that do not overlap both land; the second is rebased onto the first")
    src = (a.ws / "calc.py").read_text()
    a.write("calc.py", src.replace("    return a + b\n", "    return a + b\n\n\ndef pow(a, b):\n    return a ** b\n", 1))
    a.write("tests/test_pow.py", test_file("Pow", "pow", "calc.pow(2, 5)", 32))
    a.commit("pow")
    b.append("calc.py", "\n\ndef mod(a, b):\n    return a % b\n")
    b.write("tests/test_mod.py", test_file("Mod", "mod", "calc.mod(7, 4)", 3))
    b.commit("mod")
    ra, bad = land(a, ga["lease_id"])
    check("a lands", not bad and ra.get("state") == "landed", ra)
    rb, bad = land(b, gb["lease_id"])
    check("b's change to the same file, made on the old base, lands too: git merged the two regions", not bad and rb.get("state") == "landed", rb)
    t = trunk_show("calc.py")
    check("trunk's calc.py has both pow and mod", "def pow(" in t and "def mod(" in t, t)

    step("3. two overlapping edits: the second is rejected with the file and the landing named; sync, resolve, land")
    for ag in (a, b):
        data, bad, _ = ag.call("workspace_sync")
        check(f"{ag.name} syncs to trunk", not bad, data)
    ga, _ = grant(a, goal="a: add neg at the end", paths=["calc.py"], new_paths=["tests/test_neg.py"])
    gb, _ = grant(b, goal="b: add sq at the end", paths=["calc.py"], new_paths=["tests/test_sq.py"])
    check("both hold calc.py again, shared, and b's grant names a", any(x["agent"] == "a" for x in gb.get("others", [])), gb)
    a.append("calc.py", "\n\ndef neg(a):\n    return -a\n")
    a.write("tests/test_neg.py", test_file("Neg", "neg", "calc.neg(4)", -4))
    a.commit("neg")
    sq = "\n\ndef sq(a):\n    return a * a\n"
    b.append("calc.py", sq)
    b.write("tests/test_sq.py", test_file("Sq", "sq", "calc.sq(5)", 25))
    b.commit("sq")
    ra, bad = land(a, ga["lease_id"])
    check("a lands first", not bad and ra.get("state") == "landed", ra)
    a_job = ra["job"]
    rb, bad = land(b, gb["lease_id"])
    check("b is rejected rebase_conflict on calc.py", bad and rb.get("reason") == "rebase_conflict" and rb.get("paths") == ["calc.py"], rb)
    cs = rb.get("conflicts") or []
    check(f"the rejection names the landing on calc.py: job {a_job}, agent a, a's goal as quoted words, its SHA",
          len(cs) >= 1 and cs[0]["path"] == "calc.py" and cs[0]["job"] == a_job and cs[0]["agent"] == "a" and cs[0]["agent_written"] is True
          and cs[0]["goal"] == {"agent_written": True, "text": "a: add neg at the end"} and ra.get("sha", "").startswith(cs[0]["sha"]), rb)
    nxt = rb["next"]
    check("its next step is the round: workspace_sync, conflict markers, git add, workspace_sync again, land_submit with the same lease",
          all(w in nxt for w in ("workspace_sync", "conflict markers", "git add", "land_submit", gb["lease_id"])) and "rebase --continue" not in nxt, nxt)
    data, bad, _ = b.call("workspace_sync")
    check("b's workspace_sync stops on the conflict and names calc.py", bad and data.get("status") == "conflict" and data.get("conflicts") == ["calc.py"], data)
    ln = data.get("landed") or []
    check("and names what landed on it: a's job, agent and goal", any(x.get("job") == a_job and x.get("agent") == "a" and x["goal"]["text"] == "a: add neg at the end" for x in ln), data)
    check("and tells b not to run git rebase --continue (no editor) but to call workspace_sync again", "workspace_sync again" in data["next"] and "Do not run git rebase --continue" in data["next"], data["next"])
    body = (b.ws / "calc.py").read_text()
    check("calc.py in b's workspace holds conflict markers around both functions", "<<<<<<<" in body and ">>>>>>>" in body and "def neg(" in body and "def sq(" in body, body)
    data, bad, _ = b.call("land_submit", lease_id=gb["lease_id"])
    check("land_submit in the middle of the rebase is refused, saying to finish it through workspace_sync", bad and "rebase is in progress" in data.get("text", "") and "workspace_sync" in data.get("text", ""), data)
    resolved = trunk_show("calc.py") + sq
    b.write("calc.py", resolved)
    b.git("add", "calc.py")
    data, bad, _ = b.call("workspace_sync")
    check("after git add, workspace_sync finishes the rebase itself (no editor needed) and says rebased: rerun the tests", not bad and data.get("status") == "rebased" and "Rerun your tests" in data["next"], data)
    check("b's workspace is out of the rebase and clean", b.git("status", "--porcelain") == "" and not Path(b.git("rev-parse", "--path-format=absolute", "--git-path", "rebase-merge")).exists(), b.git("status"))
    rb, bad = land(b, gb["lease_id"])
    check("b resubmits with the same lease and lands", not bad and rb.get("state") == "landed", rb)
    t = trunk_show("calc.py")
    check("trunk has a's neg and b's sq, and no conflict markers", "def neg(" in t and "def sq(" in t and "<<<<<<<" not in t, t)
    tip = W / "tip"
    run(["rm", "-rf", str(tip)])
    tip.mkdir()
    run(["sh", "-c", f"git --git-dir='{D}/trunk.git' archive main | tar -x -C '{tip}'"])
    suite = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"], cwd=tip)
    ran = re.search(r"Ran (\d+) tests", suite.stderr)
    check(f"trunk's suite passes on the tip ({ran.group(0) if ran else '?'}: add, div, pow, mod, neg, sq)", ran and int(ran.group(1)) == 6 and suite.stderr.rstrip().endswith("OK"), suite.stderr)
    vlog = (W / "verifier.log").read_text().strip().splitlines()
    check(f"every landing passed the verifier's run of the suite on its exact commit ({len(vlog)} runs, each 'OK')", len(vlog) == 4 and all(l.endswith("OK") for l in vlog), vlog)

    step("3b. the review's sequence: two conflicting hunks in a shared Markdown file, one fixed, git add -A, sync: refused")
    guide = "# Guide\n\none\n\ntwo\n\nthree\n\nfour\n"
    for ag in (a, b):
        ag.call("workspace_sync")
    g, _ = grant(a, goal="a: start the guide", new_paths=["docs/guide.md"])
    a.write("docs/guide.md", guide)
    a.commit("guide")
    r, bad = land(a, g["lease_id"])
    check("a lands docs/guide.md", not bad and r.get("state") == "landed", r)
    for ag in (a, b):
        ag.call("workspace_sync")
    ga, _ = grant(a, goal="a: first and last items", paths=["docs/guide.md"])
    gb, _ = grant(b, goal="b: first and last items too", paths=["docs/guide.md"])
    a.write("docs/guide.md", guide.replace("one", "ONE-A").replace("four", "FOUR-A"))
    a.commit("a's items")
    b.write("docs/guide.md", guide.replace("one", "ONE-B").replace("four", "FOUR-B"))
    b.commit("b's items")
    r, bad = land(a, ga["lease_id"])
    check("a lands its two hunks", not bad and r.get("state") == "landed", r)
    r, bad = land(b, gb["lease_id"])
    check("b is rejected rebase_conflict on docs/guide.md", bad and r.get("reason") == "rebase_conflict" and r.get("paths") == ["docs/guide.md"], r)
    data, bad, _ = b.call("workspace_sync")
    body = (b.ws / "docs/guide.md").read_text()
    check("b's workspace_sync stops with two conflict blocks in docs/guide.md", bad and data.get("status") == "conflict" and body.count("<<<<<<< ") == 2, body)
    half = re.sub(r"<<<<<<< [^\n]*\n.*?=======\n.*?>>>>>>> [^\n]*\n", "ONE-A ONE-B\n", body, count=1, flags=re.S)
    b.write("docs/guide.md", half)
    lines = half.splitlines()
    want = f"docs/guide.md:{1 + next(i for i, l in enumerate(lines) if l.startswith('<<<<<<<'))}-{1 + next(i for i, l in enumerate(lines) if l.startswith('>>>>>>>'))}"
    b.git("add", "-A")
    data, bad, _ = b.call("workspace_sync")
    check(f"with one block left and everything staged, workspace_sync does not continue the rebase and names the block ({want})",
          bad and data.get("status") == "conflict" and data.get("conflicts") == ["docs/guide.md"] and data.get("markers") == [want] and "Not continued" in data["next"], data)
    check("b's rebase is still in progress", Path(b.git("rev-parse", "--path-format=absolute", "--git-path", "rebase-merge")).exists(), b.git("status"))
    data, bad, _ = b.call("land_submit", lease_id=gb["lease_id"])
    check("land_submit is refused while the rebase is in progress", bad and "rebase is in progress" in data.get("text", ""), data)
    b.write("docs/guide.md", half.replace(re.search(r"<<<<<<< .*?>>>>>>> [^\n]*\n", half, re.S).group(0), "FOUR-A FOUR-B\n"))
    b.git("add", "-A")
    data, bad, _ = b.call("workspace_sync")
    check("resolved and staged: workspace_sync finishes the rebase", not bad and data.get("status") == "rebased", data)
    r, bad = land(b, gb["lease_id"])
    check("b lands", not bad and r.get("state") == "landed", r)
    t = trunk_show("docs/guide.md")
    check("trunk's guide has both changes and no marker", "ONE-A ONE-B" in t and "FOUR-A FOUR-B" in t and "<<<<<<<" not in t and ">>>>>>>" not in t, t)

    step("3c. markers committed by hand in a Markdown file inside the lease: refused at landing; a heading underline lands")
    c.call("workspace_sync")
    gc_, _ = grant(c, goal="c: notes", new_paths=["docs/notes.md"])
    c.write("docs/notes.md", "# Notes\n\n<<<<<<< HEAD\nkeep this\n=======\nor this\n>>>>>>> 1a2b3c4 (theirs)\n")
    c.commit("notes, unresolved")
    before = run(["git", "--git-dir", str(D / "trunk.git"), "rev-parse", "main"]).stdout.strip()
    data, bad = land(c, gc_["lease_id"])
    check("c's change is rejected conflict_markers naming docs/notes.md lines 3-7",
          bad and data.get("reason") == "conflict_markers" and data.get("paths") == ["docs/notes.md"] and "docs/notes.md:3-7" in data.get("message", ""), data)
    check("the rejection tells c what to do: edit each block, commit, land_submit again with its lease",
          "conflict markers" in data["next"] and "land_submit again" in data["next"] and gc_["lease_id"] in data["next"], data["next"])
    after = run(["git", "--git-dir", str(D / "trunk.git"), "rev-parse", "main"]).stdout.strip()
    grep = run(["git", "--git-dir", str(D / "trunk.git"), "grep", "-l", "-e", "<<<<<<<", "main"], rc=None).stdout
    check("trunk did not move, and holds no <<<<<<< line anywhere", before == after and grep == "", (before, after, grep))
    c.write("docs/notes.md", "Notes\n=======\n\nkeep this and that\n")
    c.commit("notes, resolved, with a heading underline")
    data, bad = land(c, gc_["lease_id"])
    check("the same lease lands a file whose only ======= is a heading underline", not bad and data.get("state") == "landed", data)
    check("trunk has it", trunk_show("docs/notes.md").startswith("Notes\n=======\n"), trunk_show("docs/notes.md"))

    step("4. a change outside its lease is still refused")
    data, bad, _ = c.call("workspace_sync")
    gc_, _ = grant(c, goal="c: tests only", paths=["tests/test_calc.py"])
    c.append("calc.py", "\n\ndef half(a):\n    return a / 2\n")
    c.append("tests/test_calc.py", "")
    c.commit("half, outside the lease")
    data, bad, _ = c.call("land_submit", lease_id=gc_["lease_id"])
    check("c's land_submit is refused out_of_lease naming calc.py; nothing was queued", bad and data.get("denied") == "out_of_lease" and data.get("paths") == ["calc.py"], data)
    c.git("reset", "-q", "--hard", "HEAD~1")
    c.call("lease_release", lease_id=gc_["lease_id"])

    step("5. exclusive waits for the sharers, and a later shared request waits behind its ticket")
    ga, _ = grant(a, goal="a: docs for add", paths=["calc.py"])
    gb, _ = grant(b, goal="b: docs for sub", paths=["calc.py"])
    data, bad, _ = c.call("lease_acquire", goal="c: rename calc.py functions", paths=["calc.py"], exclusive=True, wait_seconds=0)
    check("c's exclusive request is denied conflict, naming both sharers", bad and data.get("denied") == "conflict" and sorted(x["agent"] for x in data["blockers"]) == ["a", "b"], data)
    data, bad, secs = c.call("lease_acquire", goal="c: rename calc.py functions", paths=["calc.py"], exclusive=True)
    check(f"with the configured wait (3 s) it takes a ticket at position 1 behind a and b ({secs:.1f} s)", bad and data.get("denied") == "queued" and data.get("position") == 1 and sorted(x["agent"] for x in data["blockers"]) == ["a", "b"], data)
    c_ticket = data["ticket"]
    data, bad, _ = d.call("lease_acquire", goal="d: add a constant", paths=["calc.py"], wait_seconds=0)
    check("d's later shared request is not granted past c's ticket: denied, c queued ahead, no lease holds it back",
          bad and data.get("denied") == "conflict" and data.get("queued_ahead") == ["c"] and not data.get("blockers") and "queued first" in data["next"], data)
    data, bad, _ = d.call("lease_acquire", goal="d: add a constant", paths=["calc.py"])
    check("with a wait, d is queued at position 2, behind c", bad and data.get("denied") == "queued" and data.get("position") == 2 and data.get("queued_ahead") == ["c"], data)
    d_ticket = data["ticket"]
    a.call("lease_release", lease_id=ga["lease_id"])
    data, bad, _ = c.call("lease_wait", ticket=c_ticket, wait_seconds=0)
    check("with b still sharing, c's ticket stays queued (exclusive needs every sharer gone)", bad and data.get("denied") == "queued" and [x["agent"] for x in data["blockers"]] == ["b"], data)
    b.call("lease_release", lease_id=gb["lease_id"])
    data, bad, _ = c.call("lease_wait", ticket=c_ticket)
    check("when the sharers leave, c's exclusive ticket is granted first", not bad and data.get("lease_id") and data.get("shared") is False, data)
    lc = data["lease_id"]
    data, bad, _ = d.call("lease_wait", ticket=d_ticket, wait_seconds=0)
    check("d's shared ticket now waits on c's exclusive lease", bad and data.get("denied") == "queued" and [x["agent"] for x in data["blockers"]] == ["c"], data)
    c.call("lease_release", lease_id=lc)
    data, bad, _ = d.call("lease_wait", ticket=d_ticket)
    check("c releases: d's shared ticket is granted", not bad and data.get("shared") is True, data)
    d.call("lease_release", lease_id=data["lease_id"])

    step("6. lease_mode exclusive (live reload) reproduces today's denial; held leases keep their mode")
    ga, _ = grant(a, goal="a: held across the reload", paths=["calc.py"])
    gb, _ = grant(b, goal="b: held across the reload", paths=["calc.py"])
    check("a and b share calc.py before the reload", ga.get("shared") is True and gb.get("shared") is True, (ga, gb))
    set_config(lease_mode="exclusive")
    rep = json.loads(fleet("reload", "--json").stdout)
    check("fleet reload reports lease_mode shared -> exclusive, applied live", any(x.startswith("lease_mode") and x.endswith("shared -> exclusive") for x in rep["changed"]), rep)
    data, bad, _ = a.call("lease_extend", lease_id=ga["lease_id"], new_paths=["tests/test_extra.py"], wait_seconds=0)
    check("after the reload, a's extend of its held shared lease adding one free file is granted at once and stays shared (b still shares calc.py)",
          not bad and data.get("lease_id") == ga["lease_id"] and data.get("shared") is True and "tests/test_extra.py" in data.get("paths", []), data)
    for ag, g in ((a, ga), (b, gb)):
        ag.call("lease_release", lease_id=g["lease_id"])
    ga, _ = grant(a, goal="a: under exclusive mode", paths=["calc.py"])
    check("a's lease is exclusive although it did not ask", ga.get("shared") is False, ga)
    data, bad, _ = b.call("lease_acquire", goal="b: under exclusive mode", paths=["calc.py"], wait_seconds=0)
    check("b's request on the same file is denied conflict naming a, as before shared leases", bad and data.get("denied") == "conflict" and data["blockers"][0]["agent"] == "a", data)
    a.call("lease_release", lease_id=ga["lease_id"])
    for ag in (a, b, c, d):
        ag.close()
    stop_fleetd()

    step("7. a log written by the fleetd before this change is served by this fleetd: its lease replays exclusive")
    old = W / "oldrepo"
    old.mkdir()
    (old / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    run(["git", "init", "-q", "-b", "main", "."], cwd=old)
    run(["git", *GIT_ID, "add", "-A"], cwd=old)
    run(["git", *GIT_ID, "commit", "-qm", "seed"], cwd=old)
    od = old / ".fleet"
    fleet("init", "--repo", str(old), d=od)
    set_config(d=od, socket_path=f"/tmp/fleet-shared-leases-old-{os.getuid()}.sock")
    c2 = json.loads((od / "config.json").read_text())
    c2.pop("lease_mode", None)  # as the old fleet init wrote it: no lease_mode
    (od / "config.json").write_text(json.dumps(c2, indent=1))
    start_fleetd(OLD_FLEETD, d=od, log="fleetd-old.log")
    tok = {n: json.loads(fleet("agent", "register", n, "--json", d=od).stdout)["token"] for n in ("x", "y")}
    held = json.loads(fleet("lease", "acquire", "--goal", "x: before the change", "--path", "calc.py", "--json", d=od, env={"FLEET_TOKEN": tok["x"]}).stdout)
    check("the old fleetd grants x calc.py", held.get("lease", {}).get("id"), held)
    stop_fleetd()
    con = sqlite3.connect(f"file:{od / 'events.db'}?mode=ro", uri=True)
    rows = [r[0] for r in con.execute("select payload from events where type = 'lease_granted'")]
    con.close()
    check("the old log's lease_granted carries no shared field", len(rows) == 1 and '"shared"' not in rows[0], rows)
    set_config(d=od, lease_mode="shared")
    start_fleetd(d=od, log="fleetd-old.log")
    board = json.loads(fleet("board", "--json", d=od).stdout)
    l = [l for l in board["leases"] if l["agent"] == "x"]
    check("this fleetd replays the old log: x's lease is live and exclusive (no shared field)", len(l) == 1 and not l[0].get("shared") and l[0]["paths"] == ["calc.py"], board)
    p = fleet("lease", "acquire", "--goal", "y: shared now", "--path", "calc.py", "--json", d=od, env={"FLEET_TOKEN": tok["y"]}, rc=None)
    res = json.loads(p.stdout or "{}")
    check("under lease_mode shared, y's request on that file is denied: the old lease is exclusive", (res.get("denial") or {}).get("reason") == "conflict" and res["denial"]["blockers"][0]["agent"] == "x", p.stdout + p.stderr)
    stop_fleetd()
    print(f"\ndriver: all {N} assertions passed", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        stop_fleetd()
