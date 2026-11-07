#!/usr/bin/env python3
"""What the look at a workspace costs.

  m6_look_cost.py calls <socket>           real calls to fleetd, alternating: an agent with a workspace
                                           (TOK_WS) against one without (TOK_NO), then a burst
  m6_look_cost.py git <workspace> <.fleet> the git commands of one look, each timed alone
  m6_look_cost.py premise <created> <settled>  a settled workspace's diff must be cheaper than a new one's
"""
import http.client
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time


def calls(path: str) -> None:
    class Conn(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.connect(path)

    errors = [0]

    def call(tok):
        c = Conn("fleetd", timeout=30)
        t = time.perf_counter()
        c.request("GET", "/v1/board", headers={"Authorization": "Bearer " + tok})
        r = c.getresponse()
        body = r.read()
        d = (time.perf_counter() - t) * 1000
        if r.status != 200 or not body:
            errors[0] += 1
        c.close()
        return d, r.getheader("X-Fleet-Warning")

    def line(name, xs):
        xs = sorted(xs)
        print(f"      {name:<38} n={len(xs):>2}  mean {statistics.mean(xs):7.1f} ms  p50 {xs[len(xs)//2]:7.1f} ms  max {xs[-1]:7.1f} ms")

    tw, tn = os.environ["TOK_WS"], os.environ["TOK_NO"]
    cold, none, warned = [], [], 0
    n = 20
    for _ in range(n):  # alternating, each past the 1 s burst window, so every look runs git
        time.sleep(1.1)
        d, w = call(tw)
        cold.append(d)
        warned += w is not None
        d, _w = call(tn)
        none.append(d)
    time.sleep(1.1)
    call(tw)  # the look the burst below shares
    burst = [call(tw)[0] for _ in range(n)]
    line("no workspace (no git)", none)
    line("with a workspace: a fresh look", cold)
    line("with a workspace: inside a burst", burst)
    print(f"      a fresh look costs about {statistics.median(cold) - statistics.median(none):.1f} ms per call (difference of medians); {errors[0]} errors; {warned}/{n} replies carried the warning")
    assert errors[0] == 0, "calls failed"
    assert warned == n, "the workload did not exercise the warning"
    assert statistics.median(burst) < statistics.median(cold), "the burst cache did nothing"


def git(ws: str, fleet: str) -> None:
    fleet = os.path.abspath(fleet)
    gd = os.path.join(fleet, "scratch", "wscheck.git")
    tmp = tempfile.mkdtemp()
    idx = os.path.join(tmp, "index")
    env = {"PATH": os.environ["PATH"], "GIT_DIR": gd, "GIT_WORK_TREE": ws, "GIT_INDEX_FILE": idx, "GIT_OBJECT_DIRECTORY": ws + "/.git/objects",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES": fleet + "/trunk.git/objects", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_ATTR_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"}
    plain = {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    head = subprocess.run(["git", "ls-remote", ws, "HEAD"], env=plain, capture_output=True, text=True, cwd=gd, check=True).stdout.split()[0]
    steps = {
        "ls-remote HEAD (upload-pack)": (["git", "ls-remote", ws, "HEAD"], plain, gd),
        "merge-base": (["git", "merge-base", head, head], env, ws),
        "diff --name-only": (["git", "diff", "--no-ext-diff", "--no-renames", "--ignore-submodules=all", "--name-only", "-z", head], env, ws),
        "ls-files --others": (["git", "-c", "core.excludesFile=" + ws + "/.git/info/exclude", "ls-files", "--others", "--exclude-standard", "-z"], env, ws),
        "(spawn: git --version)": (["git", "--version"], plain, gd),
    }
    res = {k: [] for k in steps}
    copy = []
    for _ in range(15):
        t = time.perf_counter()
        shutil.copy2(ws + "/.git/index", idx)  # keeps the mtime, as fleetd's copy does
        copy.append((time.perf_counter() - t) * 1000)
        for k, (cmd, e, cwd) in steps.items():
            t = time.perf_counter()
            p = subprocess.run(cmd, env=e, cwd=cwd, capture_output=True)
            res[k].append((time.perf_counter() - t) * 1000)
            assert p.returncode == 0, (k, p.stderr)
    print(f"index bytes {os.path.getsize(idx)}; copy p50 {statistics.median(copy):.2f} ms")
    for k, v in res.items():
        print(f"{k:<32} p50 {statistics.median(v):7.1f} ms  max {max(v):7.1f} ms")
    print(f"sum of the look's p50s: {sum(statistics.median(v) for k, v in res.items() if not k.startswith('(')):.1f} ms")
    shutil.rmtree(tmp)


def premise(created: str, settled: str) -> None:
    def diff(f):
        return float(re.search(r"diff --name-only\s+p50\s+([\d.]+)", open(f).read()).group(1))

    c, t = diff(created), diff(settled)
    assert t < c, f"the premise is wrong: diff took {c} ms as created and {t} ms settled"
    print(f"   ok: the premise holds: the look's diff takes {c:.0f} ms on a just-created workspace and {t:.0f} ms once the index has been written")


if __name__ == "__main__":
    {"calls": calls, "git": git, "premise": premise}[sys.argv[1]](*sys.argv[2:])
