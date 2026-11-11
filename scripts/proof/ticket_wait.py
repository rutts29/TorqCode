#!/usr/bin/env python3
"""Driver for scripts/proof/ticket-wait.sh: two zero-token agents, a and b, reach the real fleetd through real `fleet mcp`
stdio servers, as Claude Code does. fleetd runs with lease_ttl 20s, lease_wait 5s and ticket_wait 40s, so a run takes
minutes. This driver starts and restarts fleetd itself (step g), and reads fleetd's own log at the end.

  a  first lease_acquire on a path a holds answers queued with a ticket after about lease_wait (5 s), not more
  b  one lease_wait on the ticket returns the grant within a second of a's release, 12 s later, in ONE call
  c  with a holding, one lease_wait returns "still queued" at ticket_wait (40 s), not lease_wait (5 s), and says how
     long the next call blocks
  e  that 40 s wait is two lease TTLs: the ticket did not lapse, fleetd renewed it during the call
  f  `fleet reload` changes ticket_wait live (40s -> 15s); a ticket_wait below lease_wait is refused and the running one stays
  d  a lease_wait asking for 900 s is capped at the reloaded 15 s and told so
  g  fleetd stopped and started while b waits: b's call ends at once with a clear, retryable answer; a second lease_wait
     on the same ticket works and returns the grant
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

W = Path(os.environ["PROOF_WORK"])
D = Path(os.environ["FLEET_DIR"])
FLEET, FLEETD = os.environ["FLEET"], os.environ["FLEETD"]
OUT = Path(os.environ["PROOF_OUT"])
N = 0
DAEMON = {"proc": None}


def fail(msg: str) -> None:
    print(f"\n   FAIL: {msg}", file=sys.stderr, flush=True)
    stop_fleetd()
    os._exit(1)


def check(desc: str, ok: bool, detail="") -> None:
    global N
    if not ok:
        fail(f"{desc} [{str(detail)[:700]}]")
    N += 1
    print(f"   ok: {desc}", flush=True)


def step(s: str) -> None:
    print(f"\n== {s}", flush=True)


def fleet(*args, rc=0) -> subprocess.CompletedProcess:
    p = subprocess.run([FLEET, *args], text=True, capture_output=True, env={**os.environ, "FLEET_DIR": str(D)})
    if rc is not None and p.returncode != rc:
        fail(f"fleet {' '.join(args)}: exit {p.returncode}: {p.stderr.strip()[:400]}")
    return p


def start_fleetd() -> None:
    log = open(W / "fleetd.log", "a")
    DAEMON["proc"] = subprocess.Popen([FLEETD, "--dir", str(D)], stdout=log, stderr=log)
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


def set_config(**kv) -> None:
    p = D / "config.json"
    c = json.loads(p.read_text())
    c.update(kv)
    p.write_text(json.dumps(c, indent=1))


def status() -> dict:
    return json.loads(fleet("status", "--json").stdout)


class Agent:
    """One agent's `fleet mcp` child over stdio JSON-RPC, one call at a time, as a session does."""

    def __init__(self, name: str):
        self.name = name
        setup = json.load(open(W / f"setup-{name}.json"))
        env = {**os.environ, **setup["env"], "FLEET_TOKEN": setup["token"]}
        self.proc = subprocess.Popen([FLEET, "mcp"], cwd=setup["workspace"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.seq, self.calls, self.lock = 0, [], threading.Lock()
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

    def call(self, tool: str, quiet=False, **args):
        with self.lock:
            t0 = time.time()
            result = self._rpc("tools/call", {"name": tool, "arguments": args})
            t1 = time.time()
        text = result["content"][0]["text"]
        data = result.get("structuredContent") or {"text": text}
        bad = bool(result.get("isError"))
        rec = {"agent": self.name, "tool": tool, "args": args, "t0": round(t0, 3), "t1": round(t1, 3), "seconds": round(t1 - t0, 2), "is_error": bad, "result": text[:4000]}
        if not quiet:
            self.calls.append(rec)
            with open(OUT / "calls.jsonl", "a") as f:
                f.write(json.dumps(rec) + "\n")
            print(f"   [{self.name}] {tool} {json.dumps(args)} -> {rec['seconds']}s{' (error)' if bad else ''}: {str(data.get('next', data))[:260]}", flush=True)
        return data, bad, t0, t1

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


def keep_alive(agent: Agent, stop: threading.Event) -> None:
    """a keeps working while it holds the path (with a 20 s TTL it must make a call now and then)."""
    while not stop.wait(3):
        agent.call("board_intents", quiet=True)


def main() -> None:
    (OUT / "calls.jsonl").write_text("")
    set_config(lease_ttl="20s", lease_wait="5s", ticket_wait="40s")
    start_fleetd()
    st = status()
    check("status shows lease_wait 5s and ticket_wait 40s (lease TTL 20s)", (st["lease_wait"], st["ticket_wait"], st["lease_ttl"]) == ("5s", "40s", "20s"), st)
    a, b = Agent("a"), Agent("b")
    hub = ["rich/console.py"]

    step("a. b's first lease_acquire on a path a holds: queued with a ticket after the short wait, not more")
    g, bad, _, _ = a.call("lease_acquire", goal="a holds the hub", paths=hub)
    check("a holds rich/console.py", not bad and g.get("lease_id"), g)
    la = g["lease_id"]
    stop = threading.Event()  # a keeps working (a call every 3 s) for the whole run: a 20 s TTL needs it
    ka = threading.Thread(target=keep_alive, args=(a, stop), daemon=True)
    ka.start()
    d, bad, t0, t1 = b.call("lease_acquire", goal="b wants the hub", paths=hub)
    check("b is queued with a ticket at position 1, the holder named", bad and d.get("denied") == "queued" and d.get("ticket") and d.get("position") == 1 and d["blockers"][0]["agent"] == "a", d)
    check(f"after about lease_wait: {t1 - t0:.2f} s, window 4.5-8 s", 4.5 <= t1 - t0 <= 8, t1 - t0)
    check("the denial says one lease_wait call waits up to 40s (taken from fleetd)", "One lease_wait call waits up to 40s" in d["next"] and d.get("lease_wait_blocks_seconds") == 40, d["next"])
    t1st = d["ticket"]

    step("b. one lease_wait returns the grant within a second of a's release, 12 s later")
    box = {}
    th = threading.Thread(target=lambda: box.update(r=b.call("lease_wait", ticket=t1st)))
    th.start()
    time.sleep(12)
    _, bad, _, rel = a.call("lease_release", lease_id=la)
    check("a released after 12 s", not bad)
    th.join(60)
    g, bad, w0, w1 = box["r"]
    check("b's lease_wait returned the grant", not bad and g.get("lease_id"), g)
    check(f"the grant came {w1 - rel:+.2f} s after the release (within 1 s), and the call lasted {w1 - w0:.1f} s", -0.5 <= w1 - rel <= 1.0 and w1 - w0 >= 11.5, (w0, rel, w1))
    check("in ONE call: b's calls were lease_acquire, lease_wait", [c["tool"] for c in b.calls] == ["lease_acquire", "lease_wait"], [c["tool"] for c in b.calls])
    _, bad, _, _ = b.call("lease_release", lease_id=g["lease_id"])
    check("b released its grant", not bad)

    step("c+e. a holds and keeps working; one lease_wait blocks until ticket_wait (40 s), two lease TTLs, and the ticket stays live")
    g, bad, _, _ = a.call("lease_acquire", goal="a holds the hub again", paths=hub)
    check("a holds rich/console.py again", not bad and g.get("lease_id"), g)
    la = g["lease_id"]
    d, bad, _, _ = b.call("lease_acquire", goal="b wants the hub", paths=hub)
    check("b queued again with a new ticket", bad and d.get("denied") == "queued" and d.get("ticket") and d["ticket"] != t1st, d)
    tk = d["ticket"]
    q, bad, w0, w1 = b.call("lease_wait", ticket=tk)
    check(f"still queued at ticket_wait: {w1 - w0:.2f} s, window 38-46 s (lease_wait is 5 s)", 38 <= w1 - w0 <= 46, w1 - w0)
    check("same ticket, still position 1, still queued (not lapsed)", bad and q.get("denied") == "queued" and q.get("ticket") == tk and q.get("position") == 1, q)
    check("and it says how long the next call blocks: 40s", "One lease_wait call waits up to 40s" in q["next"] and q.get("lease_wait_blocks_seconds") == 40 and "wait_capped_to_seconds" not in q, q["next"])
    board = json.loads(fleet("board", "--json").stdout)
    mine = [x for x in board.get("waits", []) if x["agent"] == "b"]
    check("the board shows b's ticket live after a wait of two TTLs", len(mine) == 1 and mine[0]["ticket"] == tk, board.get("waits"))

    step("f. fleet reload changes ticket_wait live; a ticket_wait below lease_wait is refused and the running one stays")
    set_config(ticket_wait="15s")
    out = fleet("reload").stdout
    print("   | " + out.strip().replace("\n", "\n   | "))
    check("fleet reload reports ticket_wait: 40s -> 15s", "ticket_wait: 40s -> 15s" in out, out)
    check("status serves ticket_wait 15s", status()["ticket_wait"] == "15s")
    set_config(ticket_wait="2s")
    p = fleet("reload", rc=None)
    check("a ticket_wait of 2s under lease_wait 5s is refused", p.returncode != 0 and "ticket_wait" in (p.stderr + p.stdout), (p.returncode, p.stderr))
    print("   | " + (p.stderr + p.stdout).strip()[:300])
    check("and the running 15s stays", status()["ticket_wait"] == "15s")
    set_config(ticket_wait="15s")

    step("d. lease_wait asking for 900 s is capped at the reloaded ticket_wait (15 s) and told so")
    q, bad, w0, w1 = b.call("lease_wait", ticket=tk, wait_seconds=900)
    check(f"returned at the cap: {w1 - w0:.2f} s, window 14-20 s", 14 <= w1 - w0 <= 20, w1 - w0)
    check("still queued, the cap named: wait_capped_to_seconds 15, asked 15m0s", bad and q.get("denied") == "queued" and q.get("wait_capped_to_seconds") == 15 and "capped at the configured 15s" in q["next"] and "15m0s" in q["next"], q)
    check("and the next call's length is the reloaded one", "One lease_wait call waits up to 15s" in q["next"], q["next"])

    step("g. fleetd stopped and started while b waits: a clear, retryable answer at once; the same ticket then works")
    box = {}
    th = threading.Thread(target=lambda: box.update(r=b.call("lease_wait", ticket=tk)))
    th.start()
    time.sleep(3)
    t_stop = time.time()
    stop_fleetd()
    print(f"   fleetd stopped (SIGTERM) after {time.time() - t_stop:.2f} s", flush=True)
    th.join(60)
    q, bad, w0, w1 = box["r"]
    check(f"b's call ended {w1 - t_stop:.2f} s after the stop, not at the 15 s cap", w1 - t_stop <= 3, w1 - t_stop)
    check("it says the wait was cut, the ticket keeps its place, call lease_wait again", bad and q.get("interrupted") is True and q.get("ticket") == tk
          and f"Ticket {tk} keeps its place" in q["next"] and "call lease_wait with it again" in q["next"] and "fleetd stopped while you waited" in q["next"], q)
    start_fleetd()
    board = json.loads(fleet("board", "--json").stdout)
    check("after the restart the board still holds b's ticket", [x["ticket"] for x in board.get("waits", []) if x["agent"] == "b"] == [tk], board.get("waits"))
    box = {}
    th = threading.Thread(target=lambda: box.update(r=b.call("lease_wait", ticket=tk)))
    th.start()
    time.sleep(3)
    stop.set()
    ka.join(10)
    _, bad, _, rel = a.call("lease_release", lease_id=la)
    check("a released", not bad)
    th.join(60)
    g, bad, w0, w1 = box["r"]
    check(f"the second lease_wait on ticket {tk} returned the grant {w1 - rel:+.2f} s after the release", not bad and g.get("lease_id") and -0.5 <= w1 - rel <= 1.0, g)

    step("fleetd's own log")
    ev = json.loads(fleet("events", "--json").stdout)
    bev = [e for e in ev if e["actor"] == "b" or e["payload"].get("agent") == "b"]
    started = [e for e in ev if e["type"] == "wait_started" and e["payload"].get("ticket") == tk]
    renewed = [e for e in ev if e["type"] == "lease_renewed" and e["payload"].get("ticket") == tk]
    ended = [e for e in ev if e["type"] == "wait_ended" and e["payload"].get("ticket", tk) == tk and e["payload"].get("agent") == "b"]
    print(f"   ticket {tk}: wait_started {len(started)}, lease_renewed with it {len(renewed)}, wait_ended {[e['payload'].get('reason') for e in ended]}", flush=True)
    check(f"ticket {tk} was renewed by b's waits ({len(renewed)} times; 2 TTLs of waiting need at least 4 at a 5 s step)", len(renewed) >= 4, len(renewed))
    check(f"ticket {tk} never lapsed: its only end is granted", [e["payload"].get("reason") for e in ended][-1:] == ["granted"] and not any(e["payload"].get("reason") == "lapsed" for e in bev if e["type"] == "wait_ended"), ended)
    a.close()
    b.close()
    stop_fleetd()
    with open(OUT / "events.json", "w") as f:
        json.dump(ev, f, indent=1)
    print(f"\nall {N} driver assertions passed", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        stop_fleetd()
