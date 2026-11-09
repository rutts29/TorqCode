"""Run pytest in a clean interpreter and turn the plugin's JSON lines into per-test outcomes."""
import json
import os
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field

HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # /fleet in the image
PASS = ("passed", "xpassed")


PER_TEST_TIMEOUT = 120  # seconds, spec.per_test_timeout_seconds; the plugin enforces it in every run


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
    running: list = field(default_factory=list)  # started, not finished: what a kill leaves behind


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


def _parse(lines):
    run, phases, collected, running = Run(), {}, [], {}
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        kind = r.get("t")
        if kind == "session":
            run.python, run.pytest = r["python"], r["pytest"]
        elif kind == "collected":
            collected = r["ids"]
        elif kind == "collect_error":
            run.collect_errors[r["id"]] = r["msg"]
        elif kind == "report":
            phases.setdefault(r["id"], {})[r["when"]] = (r["outcome"], r["wasxfail"])
            if r["msg"]:
                run.messages.setdefault(r["id"], r["msg"])
        elif kind == "start":
            running[r["id"]] = None
        elif kind == "end":
            running.pop(r["id"], None)
        elif kind == "timeout":  # the plugin's hard stop: a test that did not come back from its interrupt
            phases.setdefault(r["id"], {}).setdefault("setup", ("passed", False))
            phases[r["id"]]["call"] = ("failed", False)
            run.messages.setdefault(r["id"], f"fleet_verifier: test exceeded {r['limit']:g}s and could not be interrupted\n---\n{r['stack']}")
        elif kind == "finish":
            run.finished = True
    for nid in dict.fromkeys([*collected, *phases]):  # collected-but-never-reported counts as incomplete
        run.outcomes[nid] = outcome(phases.get(nid, {}))
    run.running = list(running)
    return run


def _commit_tree(tree, env):
    """Some projects' tests call `git rev-parse`, and the trees here are plain exports: make the tree a one-commit repo."""
    for args in (["init", "-q", "-b", "main"], ["add", "-A", "-f"],
                 ["-c", "user.name=fleet-verifier", "-c", "user.email=verifier@fleet.invalid", "commit", "-q", "--no-verify", "-m", "tree"]):
        subprocess.run(["git", *args], cwd=tree, env=env, check=True, stdin=subprocess.DEVNULL, stdout=2, stderr=2)
    shutil.rmtree(os.path.join(tree, ".git", "hooks"), ignore_errors=True)


def _in_workdir(node, workdir):
    return node[len(workdir) + 1 :] if workdir != "." and node.startswith(workdir + "/") else node


def _from_workdir(run, workdir):
    """Report ids from the repo root, as test_paths and the test diff name them."""
    if workdir != ".":
        run.running = [f"{workdir}/{k}" for k in run.running]
        for d in (run.outcomes, run.messages, run.collect_errors):
            for k in list(d):
                d[f"{workdir}/{k}"] = d.pop(k)


def run_pytest(tree, targets, deadline, spec, scratch_root):
    """Run pytest over `targets` inside `tree`. Raises CheckTimeout when `deadline` (monotonic) passes, naming the
    tests that were running. Every test also has its own limit, `per_test_timeout_seconds` (default 120, 0 = none),
    enforced by the plugin: a test that blocks fails by name and the run goes on.

    Optional spec keys for a project with its own setup (verifier/README.md): `workdir` (the directory pytest runs in
    and its rootdir), `pytest_config` (replaces the image's pytest.ini), `pytest_args`, and `git_trees`."""
    scratch = tempfile.mkdtemp(prefix="run-", dir=scratch_root)
    workdir = spec.get("workdir", ".")
    cwd = os.path.normpath(os.path.join(tree, workdir))
    env = env_for(scratch, spec.get("env"))
    env["FLEET_PER_TEST_TIMEOUT"] = str(spec.get("per_test_timeout_seconds", PER_TEST_TIMEOUT))
    if spec.get("git_trees"):
        _commit_tree(tree, env)
    for d in ("home", "tmp"):
        os.mkdir(os.path.join(scratch, d))
    r, w = os.pipe()
    plugins = [x for p in spec.get("pytest_plugins", []) for x in ("-p", p)]
    cmd = [
        sys.executable, "-s", "-P", os.path.join(HOME, "fleet_verifier", "launch.py"), tree, str(w),
        json.dumps(spec.get("pythonpath", ["."])),
        "-c", spec.get("pytest_config") or os.path.join(HOME, "pytest.ini"), "--rootdir", cwd, "--confcutdir", cwd,
        "-p", "no:cacheprovider", "-p", "fleet_verifier.plugin", "--import-mode=append",
        "--continue-on-collection-errors", "-q", "--basetemp", os.path.join(scratch, "base"), *plugins, *spec.get("pytest_args", []),
        *[_in_workdir(t, workdir) for t in targets],
    ]
    start = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, pass_fds=(w,), stdin=subprocess.DEVNULL,
                            stdout=2, stderr=2, start_new_session=True)
    os.close(w)
    buf, sel = b"", selectors.DefaultSelector()
    sel.register(r, selectors.EVENT_READ)
    timed_out = False
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            if sel.select(0 if proc.poll() is not None else min(left, 0.5)):
                chunk = os.read(r, 1 << 16)
                if not chunk:
                    break
                buf += chunk
            elif proc.poll() is not None:
                break
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # also reaps anything a test left running
        except ProcessLookupError:
            pass
        proc.wait()
        if timed_out:  # the group is dead, so the pipe has a writer-free end: read what the plugin had sent
            while sel.select(0):
                chunk = os.read(r, 1 << 16)
                if not chunk:
                    break
                buf += chunk
        os.close(r)
        shutil.rmtree(scratch, ignore_errors=True)
    run = _parse(buf.decode("utf-8", "replace").splitlines())
    run.seconds = round(time.monotonic() - start, 2)
    _from_workdir(run, workdir)
    if timed_out:
        raise CheckTimeout(run.running)
    return run
