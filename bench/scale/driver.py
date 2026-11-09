#!/usr/bin/env python3
"""LLM-free scale driver: N synthetic agents against the real fleetd.

One process, one thread per agent, each speaking fleetd's HTTP API over its unix
socket exactly as the `fleet` CLI and the MCP server do (internal/api/client.go).
An agent's behaviour is resampled from the pilot (bench/scale/distributions.json),
every agent-side time (think, work, fix, lease TTL and wait) divided by the agent
compression factor C, and every verification time by the verifier factor Cv:

  gap -> lease_acquire (no wait; on conflict, the default blocking wait, retried
  after a timeout as the pilot's agents did) -> work (trunk_digest from cursor 0
  as a new MCP session does, board_intents, activity pings, sometimes
  lease_extend) -> a real commit on trunk's tip -> land_submit -> land_wait ->
  landed, or rejected and resubmit / release.

Faults: agents that die holding a lease and come back as zombies submitting on
the lapsed lease; duplicate idempotency keys (concurrent and sequential); a
kill -9 of fleetd mid-run (a supervisor in scale.sh restarts it).

Subcommands:
  prepare  make the seed repo, trunk (fleet init), candidate repo and config
  run      drive N agents for a fixed time and write calls.tsv, faults.json, ...
Stdlib only.
"""

import argparse
import http.client
import json
import os
import random
import socket
import statistics
import subprocess
import sys
import threading
import time
import uuid
import zlib
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENTS_MAX = 1000
MODULES = 8  # private files per agent in the seed tree


# ---------------------------------------------------------------- prepare

def git(*args, cwd=None, env=None, input=None):
    e = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
             GIT_AUTHOR_NAME="scale", GIT_AUTHOR_EMAIL="scale@fleet.invalid",
             GIT_COMMITTER_NAME="scale", GIT_COMMITTER_EMAIL="scale@fleet.invalid")
    if env:
        e.update(env)
    r = subprocess.run(["git", *args], cwd=cwd, env=e, input=input, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])}: {r.stderr.strip()}")
    return r.stdout.strip()


def prepare(a):
    work = Path(a.work).resolve()
    work.mkdir(parents=True)
    dist = json.loads(Path(a.dist).read_text())
    hubs = dist["rates"]["hub_paths"]
    seed = work / "seed"
    seed.mkdir()
    git("init", "--quiet", "--initial-branch=main", str(seed))
    for i in range(AGENTS_MAX):
        d = seed / "pkg" / f"a{i:04d}"
        d.mkdir(parents=True)
        for m in range(MODULES):
            (d / f"m{m}.py").write_text(f"# agent {i} module {m}\nVALUE = 0\n")
    (seed / "pkg" / "hub").mkdir()
    for h in range(hubs):
        (seed / "pkg" / "hub" / f"h{h}.py").write_text(f"# hub {h}\n")
    git("add", "-A", cwd=seed)
    git("commit", "--quiet", "-m", "scale seed", cwd=seed)
    fleet = ROOT / "bin" / "fleet"
    r = subprocess.run([str(fleet), "init", "--repo", str(seed)], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("fleet init: " + r.stderr)
    fdir = seed / ".fleet"
    cfg = json.loads((fdir / "config.json").read_text())
    C = a.compression  # agent side: think and work times, lease TTL and wait
    Cv = a.verify_compression or C  # the stubbed verifier: how long one verification takes
    stub = work / "stub.json"
    v = dist["rates"]["verdict"]
    timeout_s = 900.0 / Cv  # the pilot's verify_timeout (15 min), compressed
    stub.write_text(json.dumps({"compression": Cv, "seed": a.seed, "verdict": v, "retryable_rate": a.retryable_rate,
                                "timeout_s": timeout_s,
                                "samples": {"pass": dist["samples"]["verify_s_pass"],
                                            "fail_static": dist["samples"]["verify_s_fail_static"],
                                            "fail_retryable": dist["samples"]["verify_s_pass"],
                                            "timeout": dist["samples"]["verify_s_timeout"]}}))
    cfg.update({
        "lease_ttl": f"{1800.0 / C:.3f}s",  # 30 min
        "lease_wait": f"{600.0 / C:.3f}s",  # 10 min
        "hot_files": [],
        "allow_path_landing": True,
        "verify_timeout": f"{timeout_s:.3f}s",
        "verifier_command": ["/usr/bin/env", f"FLEET_SCALE_STUB={stub}", sys.executable, "-I", "-S",
                             str(ROOT / "bench/scale/stub_verifier.py")],
    })
    (fdir / "config.json").write_text(json.dumps(cfg, indent=2) + "\n")
    cand = work / "cand"
    git("init", "--quiet", str(cand))
    (cand / ".git" / "objects" / "info" / "alternates").write_text(str(fdir / "trunk.git" / "objects") + "\n")
    (cand / ".git" / "idx").mkdir()
    json.dump({"fleet_dir": str(fdir), "cand": str(cand), "compression": C, "verify_compression": Cv, "seed": a.seed,
               "hub_paths": hubs, "stub": str(stub)}, open(work / "setup.json", "w"), indent=1)
    print(json.dumps({"work": str(work), "fleet_dir": str(fdir), "config": cfg}, indent=1))


# ---------------------------------------------------------------- HTTP over the socket

class UnixConn(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("fleetd", timeout=timeout)
        self.path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self.path)
        self.sock = s


CONN_ERRORS = (ConnectionError, http.client.HTTPException, socket.timeout, OSError)


class Client:
    def __init__(self, sock, token=""):
        self.sock, self.token, self.conn = sock, token, None

    def call(self, method, path, body=None, key=None, timeout=120):
        """Returns (status, json). Raises on a connection-level failure."""
        if self.conn is None:
            self.conn = UnixConn(self.sock, timeout)
        self.conn.timeout = timeout
        if self.conn.sock is not None:
            self.conn.sock.settimeout(timeout)
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        if key:
            h["Idempotency-Key"] = key
        data = json.dumps(body).encode() if body is not None else None
        try:
            self.conn.request(method, path, body=data, headers=h)
            r = self.conn.getresponse()
            raw = r.read()
        except CONN_ERRORS:
            self.close()
            raise
        try:
            return r.status, json.loads(raw) if raw else {}
        except ValueError:
            return r.status, {"_raw": raw[:200].decode(errors="replace")}

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        self.conn = None


# ---------------------------------------------------------------- git objects
#
# Candidates are built here without spawning git: one long-lived `git cat-file
# --batch` reads trunk's trees (through the candidate repo's alternates), and the
# new blobs, trees and commit are written as loose objects in git's own format.
# Spawning four git commands per candidate over an 8,000-entry index cost ~20 s
# per commit at N=1,000 inside the driver's one-core quota, which made the
# harness, not fleetd, the limiter.

def human_token(run):
    """The human's token, from .fleet as `fleet` on the host reads it; "" until fleetd made it."""
    try:
        return (run.fleet_dir / "human.token").read_text().strip()
    except FileNotFoundError:
        return ""


def write_object(objdir, kind: bytes, content: bytes):
    """Write a loose object the way git does, return its id."""
    store = kind + b" %d\0" % len(content) + content
    sha = hashlib.sha1(store).hexdigest()
    d = objdir / sha[:2]
    p = d / sha[2:]
    if not p.exists():
        d.mkdir(exist_ok=True)
        tmp = d / f"tmp-{uuid.uuid4().hex}"
        tmp.write_bytes(zlib.compress(store, 1))
        os.replace(tmp, p)
    return sha


def write_blob(objdir, content: bytes):
    return write_object(objdir, b"blob", content)


class ObjectReader:
    """One `git cat-file --batch` shared by every agent thread."""

    def __init__(self, git_dir):
        env = dict(os.environ, GIT_DIR=git_dir, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
        self.p = subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.lock = threading.Lock()

    def read(self, sha):
        with self.lock:
            self.p.stdin.write(sha.encode() + b"\n")
            self.p.stdin.flush()
            head = self.p.stdout.readline().split()
            if len(head) < 3:
                raise RuntimeError(f"cat-file: {sha}: {head}")
            data = self.p.stdout.read(int(head[2]))
            self.p.stdout.read(1)
            return head[1], data

    def tree(self, sha):
        kind, data = self.read(sha)
        assert kind == b"tree", (sha, kind)
        ents, i = {}, 0
        while i < len(data):
            sp = data.index(b" ", i)
            nul = data.index(b"\0", sp)
            ents[data[sp + 1:nul]] = (data[i:sp], data[nul + 1:nul + 21].hex())
            i = nul + 21
        return ents

    def commit_tree(self, sha):
        kind, data = self.read(sha)
        assert kind == b"commit"
        return data.split(b"\n", 1)[0].split()[1].decode()


def tree_key(item):
    name, (mode, _) = item
    return name + b"/" if mode == b"40000" else name


def update_tree(reader, objdir, sha, changes):
    """Return a new tree: sha (or None for an empty tree) with changes {path: blob} applied."""
    ents = reader.tree(sha) if sha else {}
    here, below = {}, {}
    for path, blob in changes.items():
        head, _, rest = path.partition("/")
        if rest:
            below.setdefault(head, {})[rest] = blob
        else:
            here[head] = blob
    for name, blob in here.items():
        ents[name.encode()] = (b"100644", blob)
    for name, sub in below.items():
        old = ents.get(name.encode())
        ents[name.encode()] = (b"40000", update_tree(reader, objdir, old[1] if old else None, sub))
    body = b"".join(mode + b" " + name + b"\0" + bytes.fromhex(h) for name, (mode, h) in sorted(ents.items(), key=tree_key))
    return write_object(objdir, b"tree", body)


# ---------------------------------------------------------------- the run

class Run:
    def __init__(self, a):
        self.a = a
        s = json.loads((Path(a.work) / "setup.json").read_text())
        self.fleet_dir = Path(s["fleet_dir"])
        self.cand = Path(s["cand"])
        self.objdir = self.cand / ".git" / "objects"
        self.trunk = self.fleet_dir / "trunk.git"
        self.sock = str(self.fleet_dir / "fleetd.sock")
        self.C = s["compression"]
        self.Cv = s["verify_compression"]
        self.hubs = s["hub_paths"]
        self.dist = json.loads(Path(a.dist).read_text())
        self.out = Path(a.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.calls = []  # (t, agent, call, status, ms, note)
        self.faults = []
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.t0 = time.monotonic()
        self.wall0 = time.time()
        self.down = []  # (kill_t, back_t)
        self.reader = ObjectReader(str(self.cand / ".git"))

    def now(self):
        return time.monotonic() - self.t0

    def rec(self, agent, call, status, ms, note=""):
        self.calls.append((round(self.now(), 4), agent, call, status, round(ms, 3), note))

    def fault(self, **kw):
        kw["t"] = round(self.now(), 3)
        with self.lock:
            self.faults.append(kw)

    def sample(self, name):
        return random.choice(self.dist["samples"][name])

    def tip(self):
        try:
            return (self.trunk / "refs" / "heads" / "main").read_text().strip()
        except FileNotFoundError:
            return git("--git-dir", str(self.trunk), "rev-parse", "refs/heads/main")

    def commit(self, agent, paths, msg):
        """A real commit on trunk's current tip that rewrites each path."""
        tip = self.tip()
        changes = {p: write_blob(self.objdir, f"# {msg} {uuid.uuid4().hex}\n".encode()) for p in paths}
        tree = update_tree(self.reader, self.objdir, self.reader.commit_tree(tip), changes)
        when = f"{int(time.time())} +0000"
        body = (f"tree {tree}\nparent {tip}\nauthor {agent} <{agent}@fleet.invalid> {when}\n"
                f"committer {agent} <{agent}@fleet.invalid> {when}\n\n{msg}\n").encode()
        return write_object(self.objdir, b"commit", body)


class Agent(threading.Thread):
    def __init__(self, run: Run, i: int):
        super().__init__(daemon=True, name=f"agent-{i}")
        self.r, self.i, self.name_ = run, i, f"s{i:04d}"
        self.rng = random.Random(f"{run.a.seed}/{i}")
        self.cli = Client(run.sock)
        self.tasks = 0

    # -- calls with retry across a fleetd restart --------------------------------
    def call(self, label, method, path, body=None, key=None, timeout=600, retry_key=True):
        """One API call, timed. On a connection failure (fleetd down) retry with the
        same idempotency key until it answers, recording the gap."""
        first_fail = None
        while True:
            t = time.monotonic()
            try:
                st, js = self.cli.call(method, path, body, key, timeout)
            except CONN_ERRORS as e:
                if first_fail is None:
                    first_fail = t
                    self.r.rec(self.name_, label, -1, (time.monotonic() - t) * 1000, type(e).__name__)
                if self.r.stop.is_set() and time.monotonic() - first_fail > 5:
                    raise
                if not retry_key:
                    raise
                # back off with jitter: 1,000 agents retrying in step starve the driver itself
                backoff = min(1.0, 0.05 * 2 ** min(5, int((time.monotonic() - first_fail) / 0.1)))
                time.sleep(self.rng.uniform(0.5, 1.0) * backoff)
                continue
            ms = (time.monotonic() - t) * 1000
            note = "after_conn_error" if first_fail is not None else ""
            self.r.rec(self.name_, label, st, ms, note)
            return st, js

    def sleep(self, secs):
        end = time.monotonic() + secs
        while not self.r.stop.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(left, 0.5))
        return False

    def run(self):
        try:
            self.main()
        except Exception as e:  # recorded, never silent
            if not self.r.stop.is_set():
                self.r.fault(kind="agent_crashed", agent=self.name_, err=repr(e)[:300])

    def main(self):
        r, rng = self.r, self.rng
        # Registering an agent is the human's call (0.0.2, review A F2): the host's
        # .fleet/human.token, as `fleet agent setup` reads it. Then the agent's own token.
        self.cli.token = human_token(r)
        st, js = self.call("register", "POST", "/v1/agents", {"Name": self.name_}, key=str(uuid.uuid4()))
        if st != 200:
            raise RuntimeError(f"register: {st} {js}")
        self.cli.token = js["token"]
        rates = r.dist["rates"]
        while not r.stop.is_set():
            self.tasks += 1
            task = f"{self.name_}-t{self.tasks}"
            # paths: private modules plus, for a hub task, one or more hub files
            n_paths = rng.choice(r.dist["samples"]["paths_per_lease"])
            n_new = rng.choice(r.dist["samples"]["new_paths_per_lease"])
            hub = []
            if rng.random() < (r.a.hub_share if r.a.hub_share is not None else rates["hub_share"]):
                k = min(rng.choice(r.dist["samples"]["hub_paths_per_hub_task"]), r.hubs)
                pool = list(range(r.hubs))
                w = list(rates["hub_weights"])
                while len(hub) < k:
                    h = rng.choices(pool, weights=w)[0]
                    j = pool.index(h)
                    pool.pop(j), w.pop(j)
                    hub.append(f"pkg/hub/h{h}.py")
            priv = [f"pkg/a{self.i:04d}/m{m}.py" for m in rng.sample(range(MODULES), min(MODULES, max(0, n_paths - len(hub))))]
            paths = hub + priv
            new = [f"tests/a{self.i:04d}/test_{task}_{n}.py" for n in range(n_new)]
            if not paths and not new:
                new = [f"tests/a{self.i:04d}/test_{task}_0.py"]
            # spread the task's activity pings and board reads over gap + work
            gap = rng.choice(r.dist["samples"]["gap_before_request_s"]) / r.C
            work = rng.choice(r.dist["samples"]["lease_to_submit_s"]) / r.C
            pings = self.poisson(rates["activity_per_task"])
            boards = self.poisson(rates["board_per_task"])
            # gap: pings only (no lease yet)
            if not self.spread(gap, pings * gap / max(gap + work, 1e-9), 0, 0):
                return
            lease = self.acquire(task, paths, new)
            if lease is None:
                if r.stop.is_set():
                    return
                continue
            # injected fault: die holding the lease, come back as a zombie
            if rng.random() < r.a.die_rate:
                self.die_and_haunt(lease, paths + new, task)
                continue
            if not self.spread(work, pings * work / max(gap + work, 1e-9), boards, 1, lease=lease, task=task):
                return
            if lease.get("_extended_new"):
                new = new + lease["_extended_new"]
            self.land(lease, paths + new, task)

    def poisson(self, mean):
        # Knuth; means here are small
        L, k, p = pow(2.718281828, -mean), 0, 1.0
        while True:
            p *= self.rng.random()
            if p <= L:
                return k
            k += 1

    def spread(self, dur, n_ping, n_board, n_digest, lease=None, task=None):
        """Sleep dur seconds, making the given calls at random points in it."""
        rng = self.rng
        n_ping = int(n_ping) + (1 if rng.random() < n_ping - int(n_ping) else 0)
        events = [(rng.random() * dur, "ping") for _ in range(n_ping)]
        events += [(rng.random() * dur, "board") for _ in range(n_board)]
        events += [(rng.random() * dur * 0.2, "digest") for _ in range(n_digest)]  # early in a session
        if lease is not None and rng.random() < self.r.a.extend_rate:
            events.append((rng.random() * dur, "extend"))
        events.sort()
        t0 = time.monotonic()
        cursor = 0  # a new MCP session starts its digest cursor at 0
        for at, what in events:
            if not self.sleep(at - (time.monotonic() - t0)):
                return False
            if what == "ping":
                self.call("activity", "POST", "/v1/activity", {}, key=None)
            elif what == "board":
                self.call("board_intents", "GET", "/v1/board")
            elif what == "digest":
                st, js = self.call("trunk_digest", "GET", f"/v1/digest?since={cursor}")
                if st == 200:
                    cursor = js.get("cursor", cursor)
            elif what == "extend":
                extra = [f"tests/a{self.i:04d}/test_{task}_x.py"]
                st, js = self.call("lease_extend", "POST", f"/v1/leases/{lease['id']}/extend", {"new_paths": extra}, key=str(uuid.uuid4()))
                if st == 200 and "lease" not in js:
                    self.r.fault(kind="malformed_200", agent=self.name_, call="lease_extend", body=str(js)[:300])
                elif st == 200:
                    lease.update(js["lease"])
                    lease["_extended_new"] = extra
                else:
                    self.r.fault(kind="extend_refused", agent=self.name_, status=st, body=str(js)[:200])
        return self.sleep(dur - (time.monotonic() - t0))

    def acquire(self, task, paths, new):
        r = self.r
        body = {"goal": f"synthetic {task}", "paths": paths, "new_paths": new}
        key = str(uuid.uuid4())
        dup = self.rng.random() < r.a.dup_rate
        st, js = self.call("lease_acquire", "POST", "/v1/leases", body | {"wait": ""}, key=key)
        if dup:  # injected: the same request again, same key: must replay, not grant twice
            st2, js2 = self.call("lease_acquire_dup", "POST", "/v1/leases", body | {"wait": ""}, key=key)
            same = st2 == st and (js2.get("lease") or {}).get("id") == (js.get("lease") or {}).get("id") and js2.get("replayed") is True
            r.fault(kind="dup_acquire", agent=self.name_, ok=same, first=st, second=st2, replayed=js2.get("replayed"),
                    lease=(js.get("lease") or {}).get("id"), lease2=(js2.get("lease") or {}).get("id"))
        if st == 200 and "lease" not in js:
            r.fault(kind="malformed_200", agent=self.name_, call="lease_acquire", body=str(js)[:300])
            return None
        if st == 200:
            return js["lease"]
        waits = 0
        while not r.stop.is_set():
            if st != 409:
                raise RuntimeError(f"acquire: {st} {js}")
            # pilot behaviour: block on the default wait, and on a timeout ask again
            waits += 1
            wkey = str(uuid.uuid4())
            t = time.monotonic()
            try:
                st, js = self.call("lease_acquire_wait", "POST", "/v1/leases", body | {"wait": "default"}, key=wkey,
                                   timeout=600, retry_key=False)
            except CONN_ERRORS:
                # fleetd died under a blocked wait. Retry once with the same key to see
                # what the log says about the cut wait, then go on with a fresh key.
                st, js = self.retry_cut_wait(body, wkey)
            r.calls.append((round(r.now(), 4), self.name_, "acquire_blocked_s", st, round((time.monotonic() - t) * 1000, 3), ""))
            if st == 200 and "lease" not in js and js.get("replayed"):
                # a retried key whose logged batch ended with neither a grant nor a denial
                # replays as an empty 200 (finding, see README); not granted: ask again
                r.fault(kind="replay_empty_200", agent=self.name_, call="lease_acquire_wait", body=str(js)[:300])
                st, js = 409, {"denial": {"reason": "conflict"}}
            if st == 200 and "lease" not in js:
                r.fault(kind="malformed_200", agent=self.name_, call="lease_acquire_wait", body=str(js)[:300])
                return None
            if st == 200:
                return js["lease"]
            reason = ((js.get("denial") or {}).get("reason")) if isinstance(js, dict) else None
            # 0.0.2: a blocked request keeps a ticket after its wait; the agent waits on
            # the ticket with one blocking call each time, never by asking again.
            while st == 409 and reason == "queued" and not r.stop.is_set():
                ticket = js["denial"]["ticket"]
                t = time.monotonic()
                st, js = self.call("lease_ticket_wait", "GET", f"/v1/leases/tickets/{ticket}/wait?timeout=600s", timeout=650)
                r.calls.append((round(r.now(), 4), self.name_, "acquire_blocked_s", st, round((time.monotonic() - t) * 1000, 3), "ticket"))
                reason = ((js.get("denial") or {}).get("reason")) if isinstance(js, dict) else None
            if st == 200 and "lease" in js:
                return js["lease"]
            if st == 409 and reason in ("timeout", "deadlock", "conflict", "expired", "dropped"):
                if not self.sleep(self.rng.uniform(1.0, 5.0) / r.C):  # pilot: re-asked within a few seconds
                    return None
                continue
        return None

    def retry_cut_wait(self, body, wkey):
        r = self.r
        while not r.stop.is_set():
            try:
                st, js = self.cli.call("POST", "/v1/leases", body | {"wait": "default"}, wkey, 600)
            except CONN_ERRORS:
                time.sleep(self.rng.uniform(0.2, 1.0))
                continue
            r.fault(kind="cut_wait_same_key", agent=self.name_, status=st, body=str(js)[:160], key=wkey)
            if st == 409 and "still waiting" in str(js):
                st, js = self.call("lease_acquire_wait", "POST", "/v1/leases", body | {"wait": "default"}, key=str(uuid.uuid4()), timeout=600)
            return st, js
        return 0, {}

    def land(self, lease, files, task):
        r, rng = self.r, self.rng
        attempt = 0
        while not r.stop.is_set():
            attempt += 1
            t = time.monotonic()
            sha = r.commit(self.name_, files, f"{task} attempt {attempt}")
            r.calls.append((round(r.now(), 4), self.name_, "build_commit", 0, round((time.monotonic() - t) * 1000, 3), ""))
            body = {"lease_id": lease["id"], "workspace": str(r.cand), "candidate": sha}
            key = str(uuid.uuid4())
            if rng.random() < r.a.dup_rate:
                # injected: the same submit twice at once on two connections, same key
                other = Client(r.sock, self.cli.token)
                res = {}
                th = threading.Thread(target=lambda: res.update(v=self.timed_other(other, body, key)))
                th.start()
                st, js = self.call("land_submit", "POST", "/v1/land", body, key=key)
                th.join()
                other.close()
                st2, js2 = res.get("v", (0, {}))
                j1, j2 = (js.get("job") or {}).get("id"), (js2.get("job") or {}).get("id")
                # deduped: exactly one of the two was decided, the other replayed the same answer
                one_replayed = bool(js.get("replayed")) != bool(js2.get("replayed"))
                r.fault(kind="dup_submit", agent=self.name_, ok=(one_replayed and st == st2 and j1 == j2 and js.get("event_ids") == js2.get("event_ids")),
                        first=st, second=st2, job=j1, job2=j2, replayed=[js.get("replayed"), js2.get("replayed")])
            else:
                st, js = self.call("land_submit", "POST", "/v1/land", body, key=key)
            den = (js.get("denial") or {}) if isinstance(js, dict) else {}
            if st == 409 and den.get("reason") == "out_of_lease" and not set(den.get("paths") or []) & set(files):
                # fleetd's submit pre-check measured the candidate from the log's trunk, which
                # lags the ref between update-ref and job_landed (finding, see README): another
                # agent's just-landed paths read as ours. Rebuild and submit again, as an agent would.
                r.fault(kind="false_out_of_lease", agent=self.name_, paths=den.get("paths"), lease=lease["id"], wall=time.time())
                if not self.sleep(0.2):
                    return
                continue
            if st not in (200, 202):
                r.fault(kind="submit_refused", agent=self.name_, status=st, body=str(js)[:240], lease=lease["id"])
                self.release(lease)
                return
            job = js["job"]["id"]
            while True:
                st, js = self.call("land_wait", "GET", f"/v1/land/{job}/wait?timeout=30s", timeout=60)
                if st == 200 and not js.get("timed_out"):
                    break
                if r.stop.is_set():
                    return
            j = js["job"]
            if j["state"] == "landed":
                return
            rej = (j.get("rejection") or {}).get("reason")
            if rej not in ("verification_failed", "verifier_error"):
                r.fault(kind="unexpected_rejection", agent=self.name_, job=job, reason=rej, msg=str(j.get("rejection"))[:240])
            if rng.random() < r.dist["rates"]["resubmit_after_reject"]:
                if not self.sleep(rng.choice(r.dist["samples"]["fix_after_reject_s"]) / r.C):
                    return
                continue
            self.release(lease)
            return

    def timed_other(self, other, body, key):
        t = time.monotonic()
        while True:  # a copy cut by a fleetd restart is retried with the same key, as any client would
            try:
                st, js = other.call("POST", "/v1/land", body, key, 600)
                break
            except CONN_ERRORS:
                if self.r.stop.is_set():
                    return 0, {}
                time.sleep(self.rng.uniform(0.2, 1.0))
        self.r.rec(self.name_, "land_submit_dup", st, (time.monotonic() - t) * 1000)
        return st, js

    def release(self, lease):
        self.call("lease_release", "POST", f"/v1/leases/{lease['id']}/release", {}, key=str(uuid.uuid4()))

    def die_and_haunt(self, lease, files, task):
        """Go silent past the TTL (the lease must lapse and free its paths), then
        submit on the dead lease as a zombie would: it must be refused."""
        r = self.r
        ttl = 1800.0 / r.C
        r.fault(kind="die", agent=self.name_, lease=lease["id"], epoch=lease["epoch"], paths=files)
        self.cli.close()
        if not self.sleep(ttl * 2.5):
            return
        sha = r.commit(self.name_, files, f"{task} zombie")
        st, js = self.call("land_submit_zombie", "POST", "/v1/land", {"lease_id": lease["id"], "workspace": str(r.cand), "candidate": sha},
                           key=str(uuid.uuid4()))
        reason = (js.get("denial") or {}).get("reason") if isinstance(js, dict) else None
        r.fault(kind="zombie_submit", agent=self.name_, lease=lease["id"], epoch=lease["epoch"], status=st, reason=reason,
                ok=(st == 409 and reason == "not_active"), body=str(js)[:200])


def monitor(run: Run, pidfile: Path, rows: list):
    """Once a second: fleetd's RSS and CPU, the log's size, the driver's own lag."""
    hz = os.sysconf("SC_CLK_TCK")
    db = run.fleet_dir / "events.db"
    lag = []
    last = time.monotonic()
    nxt = last + 1
    while not run.stop.is_set():
        t = time.monotonic()
        time.sleep(0.01)
        lag.append((time.monotonic() - t - 0.01) * 1000)
        if time.monotonic() < nxt:
            continue
        nxt += 1
        row = {"t": round(run.now(), 2)}
        try:
            pid = int(pidfile.read_text().strip())
            stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            row["pid"] = pid
            row["cpu_s"] = (int(stat[11]) + int(stat[12])) / hz
            row["child_cpu_s"] = (int(stat[13]) + int(stat[14])) / hz
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    row["rss_mb"] = int(line.split()[1]) / 1024
                if line.startswith("Threads:"):
                    row["threads"] = int(line.split()[1])
        except (OSError, ValueError, IndexError):
            row["pid"] = None
        for suf in ("", "-wal"):
            try:
                row["db" + suf.replace("-", "_") + "_mb"] = round((db.parent / (db.name + suf)).stat().st_size / 2**20, 2)
            except OSError:
                pass
        try:
            st = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
            row["drv_cpu_s"] = (int(st[11]) + int(st[12])) / hz
            cg = Path("/proc/self/cgroup").read_text().strip().split("::", 1)[1]
            for line in Path(f"/sys/fs/cgroup{cg}/cpu.stat").read_text().splitlines():
                k, v = line.split()
                if k in ("usage_usec", "nr_throttled", "throttled_usec"):
                    row["drv_cg_" + k] = int(v)
        except (OSError, ValueError, IndexError):
            pass
        row["drv_rss_mb"] = int([l for l in Path("/proc/self/status").read_text().splitlines() if l.startswith("VmRSS:")][0].split()[1]) / 1024
        row["drv_lag_p50_ms"] = round(statistics.median(lag), 2) if lag else None
        row["drv_lag_max_ms"] = round(max(lag), 2) if lag else None
        row["load1"] = float(Path("/proc/loadavg").read_text().split()[0])
        lag = []
        rows.append(row)


def crasher(run: Run, pidfile: Path, at: float):
    """kill -9 fleetd at `at` seconds into the run; the supervisor restarts it."""
    while run.now() < at:
        if run.stop.wait(0.2):
            return
    pid = int(pidfile.read_text().strip())
    os.kill(pid, 9)
    kill_t = run.now()
    # back when a fresh fleetd answers on the socket (every call needs a token since 0.0.2: the human's)
    cli = Client(run.sock, human_token(run))
    while not run.stop.is_set():
        try:
            if int(pidfile.read_text().strip()) != pid:
                st, _ = cli.call("GET", "/v1/status", timeout=5)
                if st == 200:
                    break
        except (CONN_ERRORS + (ValueError,)):
            pass
        time.sleep(0.02)
    cli.close()
    run.down.append((kill_t, run.now()))
    run.fault(kind="fleetd_kill9", pid=pid, killed_at=round(kill_t, 3), back_at=round(run.now(), 3))


def run_cmd(a):
    threading.stack_size(512 * 1024)
    run = Run(a)
    pidfile = Path(a.pidfile)
    # wait for fleetd (it writes .fleet/human.token before it listens)
    cli = Client(run.sock)
    for _ in range(200):
        try:
            cli.token = human_token(run)
            if cli.call("GET", "/v1/status", timeout=5)[0] == 200:
                break
        except CONN_ERRORS:
            time.sleep(0.05)
    else:
        raise SystemExit("fleetd did not answer")
    cli.close()
    mon_rows = []
    threading.Thread(target=monitor, args=(run, pidfile, mon_rows), daemon=True).start()
    if a.kill_at > 0:
        threading.Thread(target=crasher, args=(run, pidfile, a.kill_at), daemon=True).start()
    agents = [Agent(run, i) for i in range(a.agents)]
    # stagger starts over the first second so registrations do not all collide
    for ag in agents:
        ag.start()
        time.sleep(1.0 / a.agents)
    deadline = run.t0 + a.duration
    while time.monotonic() < deadline:
        time.sleep(0.5)
    run.stop.set()
    wall_stop = time.time()
    for ag in agents:
        ag.join(timeout=15)
    alive = sum(ag.is_alive() for ag in agents)
    with open(run.out / "calls.tsv", "w") as f:
        f.write("t\tagent\tcall\tstatus\tms\tnote\n")
        for c in list(run.calls):
            f.write("\t".join(map(str, c)) + "\n")
    with open(run.out / "monitor.tsv", "w") as f:
        keys = sorted({k for r in mon_rows for k in r})
        f.write("\t".join(keys) + "\n")
        for r in mon_rows:
            f.write("\t".join(str(r.get(k, "")) for k in keys) + "\n")
    json.dump({"faults": run.faults, "down": run.down}, open(run.out / "faults.json", "w"), indent=1)
    json.dump({"agents": a.agents, "duration_s": a.duration, "compression": run.C, "verify_compression": run.Cv, "seed": a.seed, "tasks": sum(x.tasks for x in agents),
               "agents_still_running": alive, "wall_start": run.wall0, "wall_stop": wall_stop, "wall_end": time.time(), "die_rate": a.die_rate,
               "dup_rate": a.dup_rate, "extend_rate": a.extend_rate, "kill_at": a.kill_at, "hub_share": a.hub_share}, open(run.out / "driver.json", "w"), indent=1)
    print(f"driver: {a.agents} agents, {len(run.calls)} calls, {len(run.faults)} fault records, {alive} threads still running")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--work", required=True)
    p.add_argument("--dist", default=str(ROOT / "bench/scale/distributions.json"))
    p.add_argument("--compression", type=float, required=True, help="agent-side times, lease TTL and wait")
    p.add_argument("--verify-compression", type=float, default=None, help="the stub verifier's times (default: --compression)")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--retryable-rate", type=float, default=0.03)
    p.set_defaults(fn=prepare)
    r = sub.add_parser("run")
    r.add_argument("--work", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--pidfile", required=True)
    r.add_argument("--dist", default=str(ROOT / "bench/scale/distributions.json"))
    r.add_argument("--agents", type=int, required=True)
    r.add_argument("--duration", type=float, required=True)
    r.add_argument("--seed", type=int, default=1)
    r.add_argument("--die-rate", type=float, default=0.01)
    r.add_argument("--dup-rate", type=float, default=0.03)
    r.add_argument("--extend-rate", type=float, default=0.25)
    r.add_argument("--hub-share", type=float, default=None, help="override the pilot's hub-task share (control runs)")
    r.add_argument("--kill-at", type=float, default=0, help="seconds into the run to kill -9 fleetd; 0 for none")
    r.set_defaults(fn=run_cmd)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
