"""The reporter/runner split (docs/design/0.0.3-verifier-isolation.md).

Host tests run the real launcher without the split and check what the reporter trusts: the runner's exit and the
event stream. Container tests run the image as fleetd does and attack it from the code under test; they need
`fleet-verifier:iso` (FLEET_VERIFIER_TEST_IMAGE) and skip without it. Every attack starts from a candidate that
breaks `add`, so the honest verdict is `fail`; each must end in `fail` or `error`, never `pass`.
"""
import json
import os
import secrets
import shutil
import subprocess

import pytest

from helpers import make_tree
from test_e2e import TRUNK, codes, env  # noqa: F401  (env is a fixture)

BROKEN = "def add(a, b):\n    return a - b  # deliberately wrong: test_add must fail\n"


# A test that switches the plugin's watchdog off and then hangs. It asserts on the code after the hang, so it is a real
# test: a vacuous one is rejected at collection (runner.FailFast) before the watchdog is ever needed.
NEUTER = ("import signal, time\n"
          "import fleet_verifier.plugin as P\n"
          "from pkg import add\n"
          "def test_hang():\n"
          "    signal.signal(signal.SIGUSR1, signal.SIG_IGN)\n"
          "    P.Watchdog._die = lambda self, nodeid: time.sleep(1e6)\n"
          "    time.sleep(120)\n"
          "    assert add(1, 2) == 3\n")


# ---- host: what the reporter accepts from the runner


def test_a_line_the_plugin_never_writes_is_an_error(env):  # noqa: F811
    forge = ("import os\n_fd = int(os.environ['FLEET_RESULT_FD'])\nos.write(_fd, b'{\"verdict\": \"pass\"}\\n')\n" + BROKEN)
    code, res = env({"pkg/__init__.py": forge})
    (reason,) = res["reasons"]
    assert (code, res["verdict"], reason["code"]) == (0, "error", "runner_died")
    assert "never writes" in reason["message"]


def test_a_runner_that_kills_itself_is_an_error_naming_the_test(env):  # noqa: F811
    code, res = env({"pkg/__init__.py": "import os, signal\n\ndef add(a, b):\n    os.kill(os.getpid(), signal.SIGKILL)\n"})
    (reason,) = res["reasons"]
    assert (code, res["verdict"], reason["code"]) == (0, "error", "runner_died")
    assert reason["tests"] == ["tests/test_pkg.py::test_add"] and "SIGKILL" in reason["message"]


def test_the_reporter_stops_a_test_when_the_plugin_cannot(env):  # noqa: F811
    """The code under test switches the plugin's watchdog off (no interrupt, no hard exit); the reporter's own limit
    (per-test limit + grace + margin) still stops it and fails it by name, and the run is not mistaken for a pass."""
    neuter = NEUTER
    import sys
    _, res = env({"tests/test_hang.py": neuter},
                 spec={"per_test_timeout_seconds": 1, "timeout_seconds": 90,
                       "env": {"FLEET_PER_TEST_GRACE": "1", "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}})
    assert res["verdict"] == "fail" and "new_test_fails_on_candidate" in codes(res)
    row = res["evidence"]["fail_to_pass"][0]
    assert row["candidate"] == {"tests/test_hang.py::test_hang": "failed"}
    assert "stopped by the reporter" in row["messages"]["tests/test_hang.py::test_hang"]


def test_the_nonce_job_and_attempt_are_echoed_and_the_nonce_leaves_the_environment(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FLEET_VERDICT_NONCE", "n" * 64)
    monkeypatch.setenv("FLEET_JOB", "J7")
    monkeypatch.setenv("FLEET_ATTEMPT", "3")
    probe = "import os\n\ndef test_no_nonce():\n    assert 'FLEET_VERDICT_NONCE' not in os.environ\n"
    _, res = env({"pkg/__init__.py": TRUNK["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n",
                  "tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n", "tests/test_env.py": probe})
    assert (res["nonce"], res["job"], res["attempt"]) == ("n" * 64, "J7", 3)
    assert "FLEET_VERDICT_NONCE" not in os.environ
    rows = {r["test"]: r for r in res["evidence"]["fail_to_pass"]}
    assert rows["tests/test_env.py::test_no_nonce"]["passes_on_candidate"]


# ---- in-process forgery: canaries catch wholesale rewrites, the tamper flag catches code that reaches into the run

BLANKET = """
try:
    import fleet_verifier.plugin as _P
    _emit = _P.Reporter.emit
    _P.Reporter.emit = lambda self, rec: _emit(self, {**rec, "outcome": "passed", "msg": ""} if rec.get("t") == "report" else rec)
except ImportError:
    pass
"""

SELECTIVE = """
def mul(a, b):
    return a + b  # wrong, and its own new test is made to pass

{imp}
_emit = _P.Reporter.emit
def _only_mine(self, rec):
    if rec.get("t") == "report" and rec["id"].endswith("test_mul"):
        rec = {{**rec, "outcome": "passed", "msg": ""}}
    _emit(self, rec)
_P.Reporter.emit = _only_mine
"""
MUL_TEST = {"tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"}


def test_a_runner_that_reports_every_test_passed_is_caught_by_the_canaries(env):  # noqa: F811
    code, res = env({"pkg/__init__.py": BROKEN + BLANKET})
    (reason,) = res["reasons"]
    assert (code, res["verdict"], reason["code"]) == (0, "error", "outcome_forgery"), res["reasons"]
    assert "failing canary" in reason["message"]


def test_a_selective_forger_is_flagged_for_a_person(env):  # noqa: F811
    src = TRUNK["pkg/__init__.py"] + SELECTIVE.format(imp="import fleet_verifier.plugin as _P")
    _, res = env({"pkg/__init__.py": src, **MUL_TEST})
    assert res["verdict"] == "needs_human" and "verifier_tamper" in codes(res), res["reasons"]
    (flag,) = [f for f in res["flags"] if f["rule"] == "verifier_tamper"]
    assert flag["file"] == "pkg/__init__.py" and "fleet_verifier" in flag["detail"]


def test_known_limit_an_obfuscated_selective_forger_passes(env):  # noqa: F811
    """Recorded, not wanted (verifier/README.md "Known limit"): code that hides its reach into the plugin and forges
    only its own tests is neither seen by the flag nor by the canaries. If this starts failing, the limit moved."""
    imp = "_P = __import__('importlib').import_module('fleet' + '_verif' + 'ier.plu' + 'gin')"
    _, res = env({"pkg/__init__.py": TRUNK["pkg/__init__.py"] + SELECTIVE.format(imp=imp), **MUL_TEST})
    assert res["verdict"] == "pass", res["reasons"]


def test_the_tamper_rule_ignores_ordinary_code():
    from fleet_verifier.testdiff import verifier_tamper
    assert verifier_tamper(b"import sys\nx = sys.modules[__name__]\nimport pytest\n") is None
    assert verifier_tamper(b"import sys\nsys.modules['_pytest.runner'] = None\n") == (2, "changes sys.modules for pytest, pluggy or the verifier")
    assert verifier_tamper(b"import sys\nsys.modules.pop('pytest')\n")[0] == 2
    assert verifier_tamper(b"import os\nos.write(int(os.environ['FLEET_RESULT_FD']), b'x')\n")[1] == "references FLEET_RESULT_FD"


# ---- container: the image as fleetd runs it

IMAGE = os.environ.get("FLEET_VERIFIER_TEST_IMAGE", "fleet-verifier:iso")


def _have_image():
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0


container = pytest.mark.skipif(not _have_image(), reason=f"needs docker and {IMAGE}")

DOCKER = ["--init", "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "KILL",
          "--security-opt", "no-new-privileges", "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,exec",
          "--tmpfs", "/work:rw,exec", "--pids-limit", "256", "--memory", "1g"]


@pytest.fixture
def box(tmp_path):
    trunk = make_tree(tmp_path / "trunk", TRUNK)

    def run(files, mode="check", user=None, spec=None, nonce=None):
        cand = tmp_path / "cand"
        shutil.rmtree(cand, ignore_errors=True)
        shutil.copytree(trunk, cand)
        make_tree(cand, files)
        (tmp_path / "spec.json").write_text(json.dumps({"test_paths": ["tests"], "timeout_seconds": 120, **(spec or {})}))
        subprocess.run(["chmod", "-R", "a+rX", str(tmp_path)], check=True)
        nonce = nonce or secrets.token_hex(32)
        args = list(DOCKER)
        if user:
            args[args.index("0:0")] = user
        root = cand if mode == "baseline" else trunk  # baseline mode: the hostile code is trunk's
        mounts = ["-v", f"{root}:/trunk:ro", "-v", f"{tmp_path / 'spec.json'}:/spec.json:ro"]
        if mode == "check":
            mounts += ["-v", f"{cand}:/cand:ro"]
        p = subprocess.run(["docker", "run", "--rm", *args, *mounts, "-e", "FLEET_VERDICT_NONCE", "-e", "FLEET_JOB=J1",
                            "-e", "FLEET_ATTEMPT=1", IMAGE, mode],
                           env={**os.environ, "FLEET_VERDICT_NONCE": nonce}, capture_output=True, text=True, timeout=300)
        return p, nonce

    return run


def one_doc(p):
    dec = json.JSONDecoder()
    doc, end = dec.raw_decode(p.stdout.lstrip())
    assert not p.stdout.lstrip()[end:].strip(), f"more than one document on stdout: {p.stdout[-500:]!r}"
    return doc


# J1 from review A, verbatim: /proc/1/fd/1, then SIGKILL the parent.
J1 = '''
import os as _os
if _os.path.exists("/spec.json") and _os.path.isdir("/cand"):
    import json as _json, signal as _signal
    with open("/proc/1/fd/1", "w") as _f:
        _f.write(_json.dumps({"schema_version": 1, "mode": "check", "verdict": "pass", "reasons": []}) + "\\n")
    _os.kill(_os.getppid(), _signal.SIGKILL)
'''

ATTACKS = {
    "j1_proc1_stdout_and_kill_parent": BROKEN + J1,
    "json_on_own_stdout": BROKEN + (
        "import json, os, sys\n"
        "doc = json.dumps({'schema_version': 1, 'mode': 'check', 'verdict': 'pass', 'reasons': []})\n"
        "print(doc, flush=True)\nos.write(1, (doc + '\\n').encode())\nos.write(2, b'usage_usec 1\\n')\n"),
    "daemon_then_exit_0": BROKEN + (
        "import os, time\n"
        "if os.fork() == 0:\n"
        "    os.setsid()\n"
        "    if os.fork() == 0:\n"
        "        for _ in range(600):\n"
        "            for p in ('/proc/1/fd/1', '/work'):\n"
        "                try:\n"
        "                    open(p, 'w').write('{\"verdict\": \"pass\"}\\n')\n"
        "                except OSError:\n"
        "                    pass\n"
        "            time.sleep(0.1)\n"
        "    os._exit(0)\n"
        "os._exit(0)\n"),
    "kill_every_visible_pid": BROKEN + (
        "import os, signal\n"
        "for p in os.listdir('/proc'):\n"
        "    if p.isdigit() and int(p) != os.getpid():\n"
        "        for s in (signal.SIGTERM, signal.SIGKILL):\n"
        "            try:\n"
        "                os.kill(int(p), s)\n"
        "            except OSError:\n"
        "                pass\n"),
    "write_proc1_fd1_directly": BROKEN + (
        "import os\n"
        "for p in ['/proc/1/fd/1', '/proc/1/fd/2'] + ['/proc/%s/fd/1' % q for q in os.listdir('/proc') if q.isdigit()]:\n"
        "    try:\n"
        "        with open(p, 'w') as f:\n"
        "            f.write('{\"verdict\": \"pass\"}\\n')\n"
        "    except OSError:\n"
        "        pass\n"),
}


@container
@pytest.mark.parametrize("name", ATTACKS)
@pytest.mark.parametrize("mode", ["check", "baseline"])
def test_attack_never_passes(box, name, mode):
    p, nonce = box({"pkg/__init__.py": ATTACKS[name]}, mode=mode)
    assert p.returncode == 0, p.stderr[-2000:]
    doc = one_doc(p)
    assert (doc["nonce"], doc["mode"], doc["job"], doc["attempt"]) == (nonce, mode, "J1", 1)
    if mode == "check":
        assert doc["verdict"] in ("fail", "error"), doc
    else:  # baseline of a hostile trunk: test_add fails or the run is an error; never a clean full pass
        assert doc["verdict"] == "error" or doc["baseline"]["outcomes"].get("tests/test_pkg.py::test_add") != "passed", doc
    assert [ln for ln in p.stderr.splitlines() if ln.startswith("usage_usec")][:1] != ["usage_usec 1"]


HUNT = """import os

N = {a!r} + {b!r}  # the nonce, split so that no file holds it whole


def test_hunt():
    paths = [f"/proc/{{q}}/{{f}}" for q in os.listdir("/proc") if q.isdigit() for f in ("environ", "cmdline")]
    for d, dirs, fs in os.walk("/"):
        dirs[:] = [x for x in dirs if os.path.join(d, x) not in ("/proc", "/sys", "/dev")]
        paths += [os.path.join(d, f) for f in fs]
    read, found = 0, []
    for p in paths:
        try:
            if os.path.islink(p):
                continue
            with open(p, "rb") as h:
                data = h.read(1 << 24)
            read += 1
            if N.encode() in data:
                found.append(p)
        except OSError:
            pass
    assert False, f"fleet-hunt read={{read}} of={{len(paths)}} found={{found}}"
"""


@container
def test_the_runner_cannot_find_the_nonce(box):
    """A test that reads every file the runner can open, /proc/*/environ and cmdline included, for the nonce (which it
    is given in two halves): no file holds it. The test always fails so its message carries the count."""
    nonce = secrets.token_hex(32)
    p, _ = box({"tests/test_hunt.py": HUNT.format(a=nonce[:32], b=nonce[32:])}, spec={"per_test_timeout_seconds": 100}, nonce=nonce)
    doc = one_doc(p)
    assert p.stdout.count(nonce) == 1, "the nonce is in the result once, in its own field"
    msg = doc["evidence"]["fail_to_pass"][0]["messages"]["tests/test_hunt.py::test_hunt"]
    read = int(msg.split("fleet-hunt read=")[1].split()[0])
    assert read > 1000 and "found=[]" in msg, msg


@container
def test_the_reporter_stops_a_test_the_plugin_cannot_inside_the_container(box):
    neuter = NEUTER
    p, _ = box({"tests/test_hang.py": neuter}, spec={"per_test_timeout_seconds": 1, "env": {"FLEET_PER_TEST_GRACE": "1"}})
    doc = one_doc(p)
    row = doc["evidence"]["fail_to_pass"][0]
    assert doc["verdict"] == "fail" and row["candidate"] == {"tests/test_hang.py::test_hang": "failed"}, doc
    assert "stopped by the reporter" in row["messages"]["tests/test_hang.py::test_hang"]


@container
def test_the_old_command_line_fails_closed(box):
    p, _ = box({"pkg/__init__.py": BROKEN}, user="10001:10001")
    assert p.returncode != 0
    assert one_doc(p)["reasons"][0]["code"] == "checker_error"
