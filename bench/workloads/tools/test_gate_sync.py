"""gate.py sync must refuse a workload whose venv, wheel cache or checkout directory is a symlink.

Everything here lives in a throwaway directory: a fake workload and a fake data volume. No real workload is
synced, and docker is never reached (the tests make any subprocess call fail).

    python3 -m unittest bench/workloads/tools/test_gate_sync.py
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gate  # noqa: E402


class SyncRefusesSymlinks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "workloads" / "toy-h1").mkdir(parents=True)
        (self.tmp / "workloads" / "toy-h1" / "repo.json").write_text(json.dumps(
            {"slug": "toy-h1", "clone": "toy", "pin": "HEAD", "workdir": ".", "sync": "true"}))
        self.parent = self.tmp / "data" / "toy"  # the measured set's directory
        for sub in ("venv", "uv-cache", "base"):
            (self.parent / sub).mkdir(parents=True)
        (self.parent / "venv" / "marker").write_text("the measured set's environment")
        self.held_out = self.tmp / "data" / "toy-h1"
        self.held_out.mkdir()
        for p in (mock.patch.object(gate, "WORKLOADS", self.tmp / "workloads"), mock.patch.object(gate, "DATA", self.tmp / "data"),
                  mock.patch.object(gate, "install_cleanup")):
            p.start()
            self.addCleanup(p.stop)

    def run_sync(self):
        err = io.StringIO()
        with mock.patch.object(gate.subprocess, "run", side_effect=AssertionError("sync went on to run a command")), \
                mock.patch.object(gate.subprocess, "Popen", side_effect=AssertionError("sync went on to run a command")), \
                mock.patch.object(sys, "argv", ["gate.py", "sync", "toy-h1"]), contextlib.redirect_stderr(err):
            try:
                gate.main()
            except SystemExit as e:
                return e.code, err.getvalue()
        return 0, err.getvalue()

    def test_a_symlinked_venv_is_refused_and_nothing_changes(self):
        (self.held_out / "venv").symlink_to(self.parent / "venv")
        (self.held_out / "uv-cache").mkdir()
        code, _ = self.run_sync()
        self.assertIsInstance(code, str)  # sys.exit(message): non-zero, the message goes to stderr
        self.assertIn("venv", code)
        self.assertIn(str(self.parent / "venv"), code)
        self.assertEqual((self.parent / "venv" / "marker").read_text(), "the measured set's environment")
        self.assertFalse((self.held_out / "base").exists(), "the checkout must not have been exported")

    def test_a_symlinked_checkout_cache_or_root_is_refused(self):
        for name in ("base", "uv-cache"):
            with self.subTest(name):
                link = self.held_out / name
                link.symlink_to(self.parent / name)
                code, _ = self.run_sync()
                self.assertIn(name, str(code))
                link.unlink()
        with self.subTest("root"):
            self.held_out.rmdir()
            self.held_out.symlink_to(self.parent)
            code, _ = self.run_sync()
            self.assertIn("toy-h1", str(code))

    def test_plain_directories_go_ahead(self):
        # No symlink: sync proceeds to its first command, which the test stops (it must not reach docker).
        with self.assertRaises(AssertionError):
            self.run_sync()
        self.assertTrue(gate.DATA.joinpath("toy-h1").exists())


if __name__ == "__main__":
    unittest.main()
