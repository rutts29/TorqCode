"""Speculative checks (docs/design/0.1.0-batched-verification.md): the suite runs before trunk's baseline exists, and
the comparison waits for the hand-off file fleetd writes when the job ahead finishes its own check."""
import contextlib
import io
import json
import os
import sys
import threading
import time

from fleet_verifier import __main__ as cli
from helpers import make_tree

TRUNK = {
    "pkg/__init__.py": "def add(a, b):\n    return a + b\n",
    "tests/__init__.py": "",
    "tests/test_pkg.py": "from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
}
BROKEN = {"pkg/__init__.py": "def add(a, b):\n    return 0\n"}


def check(tmp_path, monkeypatch, cand_files, handoff_writer):
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))
    trunk = make_tree(tmp_path / "trunk", TRUNK)
    cand = make_tree(tmp_path / "cand", {**TRUNK, **cand_files})
    handoff = tmp_path / "handoff" / "baseline.json"
    handoff.parent.mkdir()
    spec = {"test_paths": ["tests"], "timeout_seconds": 60, "baseline": None, "baseline_file": str(handoff),
            "baseline_wait_seconds": 30, "env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}}
    (tmp_path / "spec.json").write_text(json.dumps(spec))
    (tmp_path / "work").mkdir()
    writer = threading.Thread(target=handoff_writer, args=(handoff,))
    writer.start()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.main(["check", "--trunk", trunk, "--cand", cand, "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
    writer.join()
    return json.loads(out.getvalue())


def late(doc, after=1.5):
    def write(path):
        time.sleep(after)
        tmp = str(path) + ".tmp"
        with open(tmp, "w") as f:
            json.dump(doc, f)
        os.rename(tmp, path)
    return write


GOOD = {"outcomes": {"tests/test_pkg.py::test_add": "passed"}, "finished": True}


def test_comparison_waits_for_a_late_hand_off(tmp_path, monkeypatch):
    res = check(tmp_path, monkeypatch, BROKEN, late(GOOD))
    assert res["verdict"] == "fail" and res["timings"]["baseline_wait_seconds"] >= 1
    assert "baseline" not in res  # no suite ran on trunk: the hand-off was the baseline
    assert res["evidence"]["pass_to_pass"]["failed"][0]["id"] == "tests/test_pkg.py::test_add"


def test_hand_off_is_the_baseline_used(tmp_path, monkeypatch):
    # A test the hand-off says passed and the candidate does not have counts as missing: the baseline is the hand-off's.
    doc = {"outcomes": {**GOOD["outcomes"], "tests/test_pkg.py::test_from_n": "passed"}, "finished": True}
    res = check(tmp_path, monkeypatch, {}, late(doc, 0))
    assert res["verdict"] == "fail"
    assert [f["id"] for f in res["evidence"]["pass_to_pass"]["failed"]] == ["tests/test_pkg.py::test_from_n"]


def test_unavailable_hand_off_computes_the_baseline_inline(tmp_path, monkeypatch):
    res = check(tmp_path, monkeypatch, {}, late({"unavailable": "the candidate changes the dependency build"}, 0.5))
    assert res["verdict"] == "pass", res["reasons"]
    assert res["baseline"]["outcomes"] == GOOD["outcomes"]
