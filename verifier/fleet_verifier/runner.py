"""Run pytest in a clean interpreter and turn the plugin's JSON lines into per-test outcomes."""
import json
import os
import secrets
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field

from .isolation import Isolation

HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # /fleet in the image
PASS = ("passed", "xpassed")


PER_TEST_TIMEOUT = 120  # seconds, spec.per_test_timeout_seconds; the plugin enforces it in every run
REPORTER_MARGIN = 10  # seconds past the plugin's own hard stop before the reporter kills the runner itself
NORMAL_EXIT = range(0, 6)  # pytest's own exit codes
WATCHDOG_EXIT = 70  # the plugin's hard stop (plugin.py)
MAX_EVENTS = 256 << 20  # bytes of events per run; a full suite of a few thousand tests is a few MB


class CheckTimeout(Exception):
    def __init__(self, running=()):
        super().__init__("check exceeded timeout_seconds")
        self.running = list(running)  # tests that had started and not finished when the check ran out of time


@dataclass
class Run:
    outcomes: dict = field(default_factory=dict)  # node id -> passed|failed|error|skipped|xfailed|xpassed|incomplete
    messages: dict = field(default_factory=dict)  # node id -> truncated failure text
    collect_errors: dict = field(default_factory=dict)
    python: str = ""
    pytest: str = ""
    finished: bool = False  # the plugin saw sessionstart..sessionfinish
    seconds: float = 0.0
    setup_seconds: float = 0.0  # before pytest started: the tree opened to the runner and, with git_trees, committed
    running: list = field(default_factory=list)  # started, not finished: what a kill leaves behind
    last_started: str = ""
    canary: str = ""  # the canary a forgery was seen on  # the last test the plugin said it started
    retried: dict = field(default_factory=dict)  # node id -> the first failure text of a test its project's retry plugin tried again
    hard_stopped: bool = False  # the plugin reported a test it could not interrupt (then exits WATCHDOG_EXIT)
    forged: str = ""  # a canary reported what it cannot have done: the outcomes were rewritten in the runner
    broken: str = ""  # why this run's output cannot be trusted (died, killed, bad event stream, a process survived)
    collected: list = field(default_factory=list)  # what pytest collected to run (with xdist: every worker's), before any test ran
    stopped_early: dict = field(default_factory=dict)  # the reporter ended the run on a certain failure (FailFast): never a baseline


@dataclass
class FailFast:
    """When the reporter may end a run before the suite is through: a test in `fail_ids` (passed in trunk's baseline)
    ends with a final failed or error outcome, or, with `trunk_not_ok` set (the one-run plan), any test that is not one
    of `new_keys` and that trunk's baseline does not record failed, error or incomplete ends so (failure_not_on_trunk),
    or a test of a static key in `seen_keys` (a vacuous new test) is collected,
    which pytest reports before the first test runs (plugin: `collected`, or `worker_collected` under xdist). Either one fixes this check's verdict as fail. The run goes on for `grace` seconds or until `max_hits`
    tests have hit, so the rejection names more than one failure when they come together, and then the runner is killed.
    A failed try that a project's retry plugin tries again reports `rerun`/`retried`, never `failed`: it cannot hit."""
    fail_ids: set
    seen_keys: tuple = ()
    max_hits: int = 10
    grace: float = 5.0
    trunk_not_ok: set = None  # None: only fail_ids stop the run
    new_keys: tuple = ()

    def hit(self, nid, result):
        if result not in ("failed", "error"):
            return None
        if nid in self.fail_ids:
            return "failed"
        if self.trunk_not_ok is not None and nid not in self.trunk_not_ok and not _of(nid, self.new_keys):
            return "failed"
        return None

    def collected(self, ids):
        return [i for i in ids if _of(i, self.seen_keys)]


def _of(nid, keys):
    """Whether a runtime id is one of these static test keys' (parametrised cases ride along)."""
    return any(nid == k or nid.startswith(k + "[") for k in keys)


class RunnerBroken(Exception):
    """The runner died, was killed by something other than the watchdogs, or wrote what the plugin never writes."""

    def __init__(self, run):
        super().__init__(run.broken)
        self.run = run


def env_for(scratch, extra=None):
    """Deterministic environment: built from nothing, never inherited from the container."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.path.join(scratch, "home"),
        "TMPDIR": os.path.join(scratch, "tmp"), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC",
        "TERM": "dumb", "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "FLEET_DEPS": os.environ.get("FLEET_DEPS", "/deps"),
    }
    env.update(extra or {})  # spec.env; Rich needs COLUMNS/LINES unset, so they are not pinned by default
    return env


def outcome(phases):
    """Fold setup/call/teardown reports into one outcome. A missing phase means the process died."""
    s, c, t = (phases.get(w) for w in ("setup", "call", "teardown"))
    if s is None:
        return "incomplete"
    if s[0] == "failed":
        return "error"
    if s[0] == "skipped":
        return "xfailed" if s[1] else "skipped"
    if c is None:
        return "incomplete"
    if c[0] == "failed":
        return "failed"
    if c[0] == "skipped":
        return "xfailed" if c[1] else "skipped"
    if t is None:
        return "incomplete"
    if t[0] == "failed":
        return "error"
    return "xpassed" if c[1] else "passed"


_STR, _LIST, _BOOL, _NUM, _INT = str, list, bool, (int, float), int
SHAPES = {  # every line the plugin writes, and nothing else: anything off this list is tampering or a bug
    "session": {"python": _STR, "pytest": _STR},
    "collected": {"ids": _LIST},
    "worker_collected": {"ids": _LIST},
    "collect_error": {"id": _STR, "msg": _STR},
    "report": {"id": _STR, "when": _STR, "outcome": _STR, "wasxfail": _BOOL, "msg": _STR},
    "start": {"id": _STR},
    "end": {"id": _STR},
    "timeout": {"id": _STR, "limit": _NUM, "stack": _STR},
    "finish": {"exit": _INT},
}
WHEN, OUTCOMES = ("setup", "call", "teardown"), ("passed", "failed", "skipped")
# A project's own retry plugin reports a failed try before it tries again; the test's result is its final report.
# Exactly the default strings of the two common plugins (read from their sources): pytest-retry 1.7 writes "retried"
# (its `retry_outcome` default) on the call phase, once per test; pytest-rerunfailures 16 writes "rerun" on whichever
# phase failed, once per try, each try between its own start and end. A project that renames the outcome is not
# accepted: the set stays closed, so no other string can stand in for a result.
RETRY = ("retried", "rerun")
CRASH = "???"  # pytest-xdist's phase for a test whose worker died under it (dsession.handle_crashitem): outcome failed or rerun
MAX_MSG = 2000  # the plugin's own bound on a message (plugin._MAX)


def _event(line):
    """One validated event, or None."""
    try:
        r = json.loads(line)
    except ValueError:
        return None
    shape = SHAPES.get(r.get("t")) if isinstance(r, dict) else None
    if shape is None or set(r) != {"t", *shape} or not all(isinstance(r[k], t) for k, t in shape.items()):
        return None
    if r["t"] in ("collected", "worker_collected") and not all(isinstance(i, str) for i in r["ids"]):
        return None
    if r["t"] == "report":
        if r["when"] == CRASH:
            if r["outcome"] not in ("failed", *RETRY):
                return None
        elif r["when"] not in WHEN or r["outcome"] not in (*OUTCOMES, *RETRY):
            return None
    return r


def _parse(lines):
    run, phases, collected, running = Run(), {}, [], {}
    for line in lines:
        if not line.strip():
            continue
        r = _event(line)
        if r is None:
            run.broken = run.broken or f"the event stream holds a line the plugin never writes: {line[:200]!r}"
            continue
        kind = r["t"]
        if kind == "session":
            run.python, run.pytest = r["python"], r["pytest"]
        elif kind == "collected":
            collected = r["ids"]
            run.collected = list(dict.fromkeys([*run.collected, *r["ids"]]))
        elif kind == "worker_collected":  # evidence of what will run; outcomes stay what the controller reports
            run.collected = list(dict.fromkeys([*run.collected, *r["ids"]]))
        elif kind == "collect_error":
            run.collect_errors[r["id"]] = r["msg"]
        elif kind == "report" and r["outcome"] in RETRY:
            # a failed try that will be tried again: no phase and no message of the test's result; evidence only
            run.retried.setdefault(r["id"], r["msg"])
        elif kind == "report" and r["when"] == CRASH:  # its worker died: the test failed, as a hard stop does
            phases.setdefault(r["id"], {}).setdefault("setup", ("passed", False))
            phases[r["id"]]["call"] = ("failed", False)
            run.messages.setdefault(r["id"], r["msg"])
            running.pop(r["id"], None)  # xdist sends no end for it
        elif kind == "report":
            phases.setdefault(r["id"], {})[r["when"]] = (r["outcome"], r["wasxfail"])
            if r["msg"]:
                run.messages.setdefault(r["id"], r["msg"])
        elif kind == "start":
            # A test starts again only when a retry plugin tries it again (pytest-rerunfailures: one start per try) or
            # xdist reschedules it: what an earlier try reported is not this try's, so a try that dies half-way is
            # incomplete instead of borrowing the earlier try's teardown.
            phases.pop(r["id"], None)
            run.messages.pop(r["id"], None)
            running[r["id"]] = None
            run.last_started = r["id"]
        elif kind == "end":
            running.pop(r["id"], None)
        elif kind == "timeout":  # a watchdog's hard stop: a test that did not come back from its interrupt
            phases.setdefault(r["id"], {}).setdefault("setup", ("passed", False))
            phases[r["id"]]["call"] = ("failed", False)
            run.hard_stopped = True
            run.messages.setdefault(r["id"], f"fleet_verifier: test exceeded {r['limit']:g}s and could not be interrupted\n---\n{r['stack']}")
        elif kind == "finish":
            run.finished = True
    for nid in dict.fromkeys([*collected, *phases, *run.retried]):  # collected-but-never-reported counts as incomplete
        run.outcomes[nid] = outcome(phases.get(nid, {}))
    for nid, first in run.retried.items():  # a test that failed at the end: its first failure is part of the story
        if run.outcomes[nid] not in PASS and first and first not in run.messages.get(nid, ""):
            # the last try's one-line error first, then the first try (readers cut messages short: verdict.MSG)
            last = run.messages.get(nid, "")
            run.messages[nid] = (f"{last.split(chr(10), 1)[0][:200]}\n--- first try, before the project's retry plugin tried again ---\n"
                                 f"{first[: MAX_MSG // 2]}\n--- last try ---\n{last[: MAX_MSG // 2]}")
    run.running = list(running)
    return run


@dataclass
class Canaries:
    """Two tests the reporter writes for each run, outside the tree, with names and values drawn for that run: one
    must pass, one must fail with `token` in its failure text. A runner that rewrites outcomes wholesale (every report
    `passed`, a fake stream, an exit status that hides failures) gets one of them wrong. Code that reads these files
    first and forges around them is not caught here: that is the known limit (verifier/README.md)."""
    paths: list
    passing: str  # the function name, random per run: node ids of files outside the rootdir lose the file part
    failing: str
    token: str

    def of(self, k):
        """Whether a reported id is one of the canaries'."""
        return k.rsplit("::", 1)[-1] in (self.passing, self.failing) or any(os.path.basename(p) in k for p in self.paths)


def _canaries(root, iso):
    d = tempfile.mkdtemp(prefix="canary-", dir=root)  # the reporter's: the runner can read it, not change it
    a, b = 1 + secrets.randbelow(10**6), 1 + secrets.randbelow(10**6)
    token = secrets.token_hex(16)
    names = [(f"test_c{secrets.token_hex(8)}.py", f"test_{secrets.token_hex(8)}") for _ in range(2)]
    bodies = [f"def {names[0][1]}():\n    assert {a} + {b} == {a + b}\n",
              f"def {names[1][1]}():\n    assert {a} == {a + b}, {token!r}\n"]
    paths = []
    for (f, _), body in zip(names, bodies):
        paths.append(os.path.join(d, f))
        with open(paths[-1], "w") as h:
            h.write(body)
        os.chmod(paths[-1], 0o644)
    os.chmod(d, 0o755 if iso.active else 0o700)
    return Canaries(paths, names[0][1], names[1][1], token)


def _take_canaries(run, can, code, complete):
    """Check the canaries' reported outcomes and remove them from the run. `complete`: the run ended the way pytest
    ends, so both must have been reported."""
    names = {can.passing: "pass", can.failing: "fail"}
    mine = can.of
    got = {names[k.rsplit("::", 1)[-1]]: (k, o) for k, o in run.outcomes.items() if k.rsplit("::", 1)[-1] in names}
    msgs = {k: m for k, m in run.messages.items() if mine(k)}
    for d in (run.outcomes, run.messages, run.collect_errors, run.retried):
        for k in [k for k in d if mine(k)]:
            del d[k]
    run.running = [k for k in run.running if not mine(k)]
    if run.last_started and mine(run.last_started):
        run.last_started = ""
    p, f = got.get("pass"), got.get("fail")
    why = ""
    if p and p[1] != "passed":
        why = f"the passing canary {p[0]} was reported {p[1]}"
    elif f and f[1] != "failed":
        why = f"the failing canary {f[0]} was reported {f[1]}"
    elif f and can.token not in msgs.get(f[0], ""):
        why = f"the failing canary {f[0]} was reported failed without its own failure text"
    elif complete and not (p and f):
        why = "a canary was collected and never reported"
    elif complete and code == 0:
        why = "pytest exited 0 although the failing canary ran"
    if why:
        run.forged = why
        run.canary = (f or p or ("canary", ""))[0]


def _hard_limit(spec):
    """When the reporter stops a test the plugin failed to stop: the plugin's limit, its grace, and a margin."""
    limit = float(spec.get("per_test_timeout_seconds", PER_TEST_TIMEOUT) or 0)
    if limit <= 0:
        return 0.0, 0.0
    try:
        grace = float((spec.get("env") or {}).get("FLEET_PER_TEST_GRACE") or 15)
    except ValueError:
        grace = 15.0
    return limit, limit + grace + REPORTER_MARGIN


# How the tree's objects are written. Measured on pydantic-ai-long (4,203 files, 296 MB, mostly test cassettes) in the
# checker container at 2 CPUs: `git add` took 13.1 s, of which zlib at git's default loose level (1) was about 10 s and
# hashing 1.5 s; stored uncompressed (level 0) it takes 3.7 s, the same objects, the same ids. The objects live on
# /work's tmpfs for one run, so compressing them buys nothing but 100 MB of tmpfs. No automatic gc or maintenance after
# the commit (a tree past gc.auto's 6,700 loose objects would repack, detached). Only these commands: a test that runs
# git in the tree gets git's defaults, as before.
GIT_SETUP = ("-c", "core.looseCompression=0", "-c", "gc.auto=0", "-c", "maintenance.auto=false")


COMMIT_STEPS = (["git", "init", "-q", "-b", "main"], ["git", *GIT_SETUP, "add", "-A", "-f"],
                ["git", *GIT_SETUP, "-c", "user.name=fleet-verifier", "-c", "user.email=verifier@fleet.invalid", "commit", "-q", "--no-verify", "-m", "tree"],
                ["rm", "-rf", ".git/hooks"])


def _commit_tree(tree, env, iso, log):
    """Some projects' tests call `git rev-parse`, and the trees here are plain exports: make the tree a one-commit repo.
    As the runner's uid, so the .git it makes is the runner's to write and the reporter never runs git on a tree."""
    for args in COMMIT_STEPS:
        iso.run(args, cwd=tree, env=env, check=True, stdout=log, stderr=log)


def _git_home(scratch):
    """The runner's HOME for git: the trees are the reporter's and git runs as the runner, and git refuses another uid's
    tree unless a global file (only a global one may) sets safe.directory."""
    with open(os.path.join(scratch, "home", ".gitconfig"), "w") as f:
        f.write("[safe]\n\tdirectory = *\n")


@dataclass
class Prepared:
    """A tree whose one-commit repo (git_trees) the runner's uid is making in the background, while the reporter does
    the static pass (pydantic-ai: git's 4 s under the static pass's 8 s, on the container's second CPU). run_pytest
    waits for it in place of making it. The same commands, the same environment as _commit_tree."""
    tree: str
    proc: subprocess.Popen
    scratch: str
    log: int


def prepare(tree, spec, scratch_root, iso, private):
    """Start making `tree` a one-commit repo, as the runner's uid; None when the spec does not ask for git trees."""
    if not spec.get("git_trees"):
        return None
    scratch = tempfile.mkdtemp(prefix="prep-", dir=scratch_root)
    for d in ("home", "tmp"):
        os.mkdir(os.path.join(scratch, d))
    _git_home(scratch)
    iso.share(scratch)
    iso.share(tree)
    log, _ = tempfile.mkstemp(prefix="prepare-", suffix=".log", dir=private)
    script = " && ".join(" ".join(f"'{a}'" for a in args) for args in COMMIT_STEPS)  # fixed words, none with a quote
    proc = subprocess.Popen(iso.argv(["sh", "-c", script]), cwd=tree, env=env_for(scratch, spec.get("env")), stdin=subprocess.DEVNULL,
                            stdout=log, stderr=log, start_new_session=True, preexec_fn=iso.preexec)
    return Prepared(tree, proc, scratch, log)


def finish_prepared(p, iso, deadline=None):
    """Wait for a prepared tree's commit (or, deadline None, stop it): raises as _commit_tree does when git failed."""
    try:
        if deadline is None:
            iso.kill_all(p.proc.pid)
            p.proc.wait()
            return
        try:
            code = p.proc.wait(timeout=max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            iso.kill_all(p.proc.pid)
            p.proc.wait()
            raise CheckTimeout() from None
        if code:
            raise subprocess.CalledProcessError(code, "git commit of the tree")
    finally:
        os.close(p.log)
        iso.rm(p.scratch, _rmtree)


def _link_tree(tree):
    """Point the image's tree link (`FLEET_TREE_LINK`, verifier/repo/Dockerfile: /workspace -> /work/.fleet-workspace)
    at this run's tree, so a child whose environment a client scrubbed still finds the tree where the venv's editable
    installs say it is, as in the gate. The link is the reporter's, in the sticky /work: the runner cannot move it, and
    it is replaced, never followed, here. Unset (the default image, the host tests): nothing."""
    link = os.environ.get("FLEET_TREE_LINK")
    if not link:
        return
    tmp = f"{link}.{secrets.token_hex(8)}"
    os.symlink(tree, tmp)
    os.replace(tmp, link)


def _in_workdir(node, workdir):
    return node[len(workdir) + 1 :] if workdir != "." and node.startswith(workdir + "/") else node


def _from_workdir(run, workdir):
    """Report ids from the repo root, as test_paths and the test diff name them."""
    if workdir != ".":
        run.running = [f"{workdir}/{k}" for k in run.running]
        run.collected = [f"{workdir}/{k}" for k in run.collected]
        run.last_started = run.last_started and f"{workdir}/{run.last_started}"
        for d in (run.outcomes, run.messages, run.collect_errors, run.retried):
            for k in list(d):
                d[f"{workdir}/{k}"] = d.pop(k)


def _describe(code):
    if code < 0:
        try:
            return f"killed by {signal.Signals(-code).name}"
        except ValueError:
            return f"killed by signal {-code}"
    return f"exit code {code}"


def run_pytest(tree, targets, deadline, spec, scratch_root, iso=None, private=None, fail_fast=None, prepared=None):
    """Run pytest over `targets` inside `tree` as the runner's uid. Raises CheckTimeout when `deadline` (monotonic)
    passes, naming the tests that were running. Every test also has its own limit, `per_test_timeout_seconds`
    (default 120, 0 = none), enforced by the plugin: a test that blocks fails by name and the run goes on. If the
    plugin's stop does not land, the reporter kills the runner and records the same failure for that test.

    The verdict never comes from the runner: the reporter reads per-test events off a pipe (validated line by line),
    and trusts them only if the runner ended the way pytest ends. Anything else sets `run.broken`. The runner's own
    stdout and stderr go to a file in `private` (the reporter's 0700 directory), never to the container's.

    Optional spec keys for a project with its own setup (verifier/README.md): `workdir` (the directory pytest runs in
    and its rootdir), `pytest_config` (replaces the image's pytest.ini), `pytest_args`, and `git_trees`.

    fail_fast (a FailFast, ids from the repo root): end the run once its verdict can only be fail. Such a run is not
    finished and says why in `run.stopped_early`; what it reports is only what ran."""
    iso = iso or Isolation(False)
    private = private or scratch_root
    entered = time.monotonic()
    if prepared:  # its repo made in the background (prepare): wait for it, before anything checks no runner is alive
        finish_prepared(prepared, iso, deadline)
    if iso.active and iso.survivors():
        raise RunnerBroken(Run(broken="a runner process from an earlier run is still alive"))
    scratch = tempfile.mkdtemp(prefix="run-", dir=scratch_root)
    workdir = spec.get("workdir", ".")
    cwd = os.path.normpath(os.path.join(tree, workdir))
    env = env_for(scratch, spec.get("env"))
    env["FLEET_PER_TEST_TIMEOUT"] = str(spec.get("per_test_timeout_seconds", PER_TEST_TIMEOUT))
    for d in ("home", "tmp"):
        os.mkdir(os.path.join(scratch, d))
    if spec.get("git_trees"):
        _git_home(scratch)
    iso.share(scratch)
    if not prepared:  # a prepared tree was opened before its git ran, and its .git is the runner's: not the reporter's to chmod
        iso.share(tree)
    _link_tree(tree)
    log_fd, log_path = tempfile.mkstemp(prefix="runner-", suffix=".log", dir=private)
    can = _canaries(scratch_root, iso)
    r = w = proc = None
    lines, rest, started = [], b"", {}
    timed_out = stopped = None  # stopped: the test the reporter's own watchdog killed the runner over
    limit, hard = _hard_limit(spec)
    survived = flooded = garbage = False
    size = 0
    ff = None
    if fail_fast:  # the plugin's ids are workdir-relative
        rel = lambda ids: [_in_workdir(i, workdir) for i in ids]  # noqa: E731
        ff = FailFast(set(rel(fail_fast.fail_ids)), tuple(rel(fail_fast.seen_keys)), fail_fast.max_hits, fail_fast.grace,
                      None if fail_fast.trunk_not_ok is None else set(rel(fail_fast.trunk_not_ok)), tuple(rel(fail_fast.new_keys)))
    phases, hits, first_hit, early = {}, {}, None, False  # per-test reports of the current try, as _parse folds them
    try:
        if spec.get("git_trees") and not prepared:
            _commit_tree(tree, env, iso, log_fd)
        r, w = os.pipe()
        plugins = [x for p in spec.get("pytest_plugins", []) for x in ("-p", p)]
        cmd = [
            sys.executable, "-s", "-P", os.path.join(HOME, "fleet_verifier", "launch.py"), tree, str(w),
            json.dumps(spec.get("pythonpath", ["."])),
            "-c", spec.get("pytest_config") or os.path.join(HOME, "pytest.ini"), "--rootdir", cwd, "--confcutdir", cwd,
            "-p", "no:cacheprovider", "-p", "fleet_verifier.plugin", "--import-mode=append",
            "--continue-on-collection-errors", "-q", "--basetemp", os.path.join(scratch, "base"), *plugins, *spec.get("pytest_args", []),
            *can.paths, *[_in_workdir(t, workdir) for t in targets],  # canaries first: they run before any test
        ]
        start = time.monotonic()
        # close_fds (the default) leaves the runner fd 0-2 and the pipe's write end, nothing of the reporter's.
        proc = subprocess.Popen(iso.argv(cmd), cwd=cwd, env=env, pass_fds=(w,), stdin=subprocess.DEVNULL,
                                stdout=log_fd, stderr=log_fd, start_new_session=True, preexec_fn=iso.preexec)
        os.close(w)
        w = None
        sel = selectors.DefaultSelector()
        sel.register(r, selectors.EVENT_READ)
        while True:
            now = time.monotonic()
            if deadline - now <= 0:
                timed_out = True
                break
            if hard and started:
                nid, t0 = min(started.items(), key=lambda kv: kv[1])
                if now - t0 > hard:
                    stopped = nid
                    break
            if first_hit is not None and (now - first_hit >= ff.grace or len(hits) >= ff.max_hits):
                early = True
                break
            wait = min(deadline - now, 0.5) if first_hit is None else max(0.0, min(deadline - now, 0.5, first_hit + ff.grace - now))
            if sel.select(0 if proc.poll() is not None else wait):
                chunk = os.read(r, 1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_EVENTS:
                    flooded = True
                    break
                *done, rest = (rest + chunk).split(b"\n")
                for raw in done:
                    line = raw.decode("utf-8", "replace")
                    lines.append(line)
                    ev = _event(line)
                    if ev is None and line.strip():
                        garbage = True  # the run is broken already (_parse); keeping more lines only costs memory
                        break
                    result = None  # a test's final result, once its try ends
                    if ev and ev["t"] == "start":
                        started[ev["id"]] = time.monotonic()
                        phases.pop(ev["id"], None)  # a new try: what an earlier one reported is not its result (_parse)
                    elif ev and ev["t"] == "end":  # not on "timeout": a plugin that said so and did not exit is still stopped
                        started.pop(ev["id"], None)
                        result = outcome(phases.pop(ev["id"], {}))
                    elif ev and ev["t"] == "report" and ev["when"] == CRASH:  # its xdist worker is gone; no end follows
                        started.pop(ev["id"], None)
                        result = "failed" if ev["outcome"] == "failed" else None
                    elif ev and ev["t"] == "report" and ev["outcome"] not in RETRY:
                        phases.setdefault(ev["id"], {})[ev["when"]] = (ev["outcome"], ev["wasxfail"])
                    found = []
                    if ff and result and not can.of(ev["id"]):  # a canary decides nothing about the tree (it is not in trunk's baseline)
                        found = [(ev["id"], ff.hit(ev["id"], result))]
                    elif ff and ev and ev["t"] in ("collected", "worker_collected"):
                        found = [(i, "collected") for i in ff.collected(ev["ids"])]
                    for nid, why in found:
                        if why and nid not in hits:
                            hits[nid] = why
                            first_hit = time.monotonic() if first_hit is None else first_hit
                if garbage:
                    break
            elif proc.poll() is not None:
                break
    finally:
        if w is not None:
            os.close(w)
        # Every runner process, also any that left the session: nothing from this run may touch the next tree.
        survived = not iso.kill_all(proc.pid if proc else None)
        if proc:
            proc.wait()
        if r is not None:
            # what the plugin had sent and the loop had not read yet; non-blocking, since without the split a daemon
            # that left the process group may still hold the write end
            os.set_blocking(r, False)
            while not (flooded or garbage):
                try:
                    chunk = os.read(r, 1 << 16)
                except BlockingIOError:
                    break
                if not chunk:
                    break
                *done, rest = (rest + chunk).split(b"\n")
                lines += [x.decode("utf-8", "replace") for x in done]
            os.close(r)
        os.close(log_fd)
        _forward_tail(log_path)
        iso.rm(scratch, _rmtree)
        _rmtree(os.path.dirname(can.paths[0]))
    killed = timed_out or stopped or flooded or early
    if rest and not killed:
        lines.append(rest.decode("utf-8", "replace"))  # an unterminated line is not the plugin's: _parse flags it
    if stopped:
        lines.append(json.dumps({"t": "timeout", "id": stopped, "limit": limit,
                                 "stack": "(stopped by the reporter: the plugin's own hard stop did not land)"}))
    run = _parse(lines)
    run.seconds = round(time.monotonic() - start, 2)
    run.setup_seconds = round(start - entered, 2)
    code = proc.returncode
    if survived:
        run.broken = "a runner process survived the kill"
    elif flooded:
        run.broken = f"the event stream passed {MAX_EVENTS >> 20} MB"
    elif not killed and not run.broken:
        hard_stop = code == WATCHDOG_EXIT and run.hard_stopped
        if not hard_stop and not (code in NORMAL_EXIT and run.finished):
            run.broken = f"pytest ended without finishing ({_describe(code)})"
    if not timed_out:
        complete = not run.broken and not killed and (code in NORMAL_EXIT and run.finished)
        _take_canaries(run, can, code, complete and code in (0, 1))
    if early and not run.broken:
        run.finished = False  # never a full result, whatever the stream said last
        # only what _parse folds the same way: the verdict is computed from run.outcomes, and a stop it does not back
        # gives no reason, so the caller runs the suite in full (__main__.stopped)
        agreed = {k: why for k, why in hits.items() if (why == "collected" and k in run.collected) or run.outcomes.get(k) in ("failed", "error")}
        run.stopped_early = {"hits": agreed, "after_seconds": round(first_hit - start, 2), "seconds": round(time.monotonic() - start, 2)}
    _from_workdir(run, workdir)
    if run.stopped_early:
        run.stopped_early["hits"] = {(f"{workdir}/{k}" if workdir != "." else k): v for k, v in run.stopped_early["hits"].items()}
    if timed_out:
        raise CheckTimeout(run.running)
    return run


def _rmtree(path):
    shutil.rmtree(path, ignore_errors=True)


def _forward_tail(path, n=40):
    """The end of the runner's own output, to the reporter's stderr, each line prefixed: nothing the runner prints can
    pass for a line of the reporter's (fleetd reads the CPU counter off stderr)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 16384))
            tail = f.read().decode("utf-8", "replace").splitlines()[-n:]
        os.remove(path)
    except OSError:
        return
    for line in tail:
        print("runner |", line, file=sys.stderr)
