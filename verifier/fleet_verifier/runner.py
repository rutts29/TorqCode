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


class CheckTimeout(Exception):
    pass


@dataclass
class Run:
    outcomes: dict = field(default_factory=dict)  # node id -> passed|failed|error|skipped|xfailed|xpassed|incomplete
    messages: dict = field(default_factory=dict)  # node id -> truncated failure text
    collect_errors: dict = field(default_factory=dict)
    python: str = ""
    pytest: str = ""
    finished: bool = False  # the plugin saw sessionstart..sessionfinish
    seconds: float = 0.0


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
    run, phases, collected = Run(), {}, []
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
        elif kind == "finish":
            run.finished = True
    for nid in dict.fromkeys([*collected, *phases]):  # collected-but-never-reported counts as incomplete
        run.outcomes[nid] = outcome(phases.get(nid, {}))
    return run


def run_pytest(tree, targets, deadline, spec, scratch_root):
    """Run pytest over `targets` inside `tree`. Raises CheckTimeout when `deadline` (monotonic) passes."""
    scratch = tempfile.mkdtemp(prefix="run-", dir=scratch_root)
    for d in ("home", "tmp"):
        os.mkdir(os.path.join(scratch, d))
    r, w = os.pipe()
    plugins = [x for p in spec.get("pytest_plugins", []) for x in ("-p", p)]
    cmd = [
        sys.executable, "-s", "-P", os.path.join(HOME, "fleet_verifier", "launch.py"), tree, str(w),
        json.dumps(spec.get("pythonpath", ["."])),
        "-c", os.path.join(HOME, "pytest.ini"), "--rootdir", tree, "--confcutdir", tree,
        "-p", "no:cacheprovider", "-p", "fleet_verifier.plugin", "--import-mode=append",
        "--continue-on-collection-errors", "-q", "--basetemp", os.path.join(scratch, "base"), *plugins, *targets,
    ]
    start = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=tree, env=env_for(scratch, spec.get("env")), pass_fds=(w,), stdin=subprocess.DEVNULL,
                            stdout=2, stderr=2, start_new_session=True)
    os.close(w)
    buf, sel = b"", selectors.DefaultSelector()
    sel.register(r, selectors.EVENT_READ)
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise CheckTimeout()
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
        os.close(r)
        shutil.rmtree(scratch, ignore_errors=True)
    run = _parse(buf.decode("utf-8", "replace").splitlines())
    run.seconds = round(time.monotonic() - start, 2)
    return run
