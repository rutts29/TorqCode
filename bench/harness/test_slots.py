"""The run's test slots (run.py --test-slots N, S3's --verify-width): the lock scheme every taker uses, the in-container
plugin's discovery of the slot files, the N-aware audit, the batched lane's measures, and the argument checks.

  python3 -m unittest discover -s bench/harness -p 'test_*.py'
"""
from __future__ import annotations

import fcntl
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fleet_metrics  # noqa: E402
import friendliness  # noqa: E402
import proof_assert  # noqa: E402
import report  # noqa: E402
import run as run_py  # noqa: E402
import s3  # noqa: E402
import sandbox  # noqa: E402
from common import concurrency  # noqa: E402

EVIDENCE = HERE.parent.parent / "docs" / "proof" / "batched-lane"


def held_elsewhere(path: Path) -> int:
    """An flock held by another open file description, as another process's would be (flock locks belong to the description)."""
    fd = os.open(path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


class SlotFiles(unittest.TestCase):
    def test_the_names_are_fleetds(self):
        # internal/verify takeSlot: SlotLock, then SlotLock.1 ... SlotLock.<Width-1>
        first = Path("/r/slot/lock")
        self.assertEqual(sandbox.slot_files(first, 1), [first])
        self.assertEqual(sandbox.slot_files(first, 3), [first, Path("/r/slot/lock.1"), Path("/r/slot/lock.2")])

    def test_the_sandbox_makes_every_slot_file_under_the_mounted_directory(self):
        sb = sandbox.Sandbox("x", Path("/r"), True, 60, workload=SimpleNamespace(), test_slots=2)
        self.assertEqual(sb.slot_files, [Path("/r/slot/lock"), Path("/r/slot/lock.1")])
        self.assertEqual({f.parent for f in sb.slot_files}, {sb.slot_lock.parent})  # one directory: the /bench-slot mount


class TakeSlot(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def files(self, n):
        fs = sandbox.slot_files(self.dir / "lock", n)
        for f in fs:
            f.touch()
        return fs

    def test_one_slot_is_a_blocking_flock_on_the_one_file(self):
        (f,) = self.files(1)
        other = held_elsewhere(f)
        got = {}
        t = threading.Thread(target=lambda: got.update(r=sandbox.take_slot([f])))
        t.start()
        time.sleep(0.3)
        self.assertNotIn("r", got)  # waits while the slot is held
        os.close(other)
        t.join(5)
        fd, i = got["r"]
        self.assertEqual(i, 0)
        with self.assertRaises(BlockingIOError):  # and now holds it
            held_elsewhere(f)
        os.close(fd)

    def test_several_slots_hand_out_a_free_one_without_waiting(self):
        fs = self.files(2)
        other = held_elsewhere(fs[0])
        t0 = time.monotonic()
        fd, i = sandbox.take_slot(fs, poll_s=0.05)
        self.assertEqual(i, 1)
        self.assertLess(time.monotonic() - t0, 0.05)
        os.close(fd)
        os.close(other)

    def test_a_waiter_gets_whichever_slot_frees_first_never_more_than_n_at_once(self):
        fs = self.files(2)
        a, b = held_elsewhere(fs[0]), held_elsewhere(fs[1])
        got = {}
        t = threading.Thread(target=lambda: got.update(r=sandbox.take_slot(fs, poll_s=0.05)))
        t.start()
        time.sleep(0.3)
        self.assertNotIn("r", got)  # both busy: it waits
        os.close(b)  # the second frees first; a waiter blocked on the first file would sit there
        t.join(2)
        fd, i = got["r"]
        self.assertEqual(i, 1)
        os.close(fd)
        os.close(a)

    def test_below_the_slots_the_verifier_is_not_shut_out_of_the_one_file_it_can_use(self):
        # --test-slots 2 --verify-width 1: fleetd flocks only the first file. The harness's takers try from the last, so an
        # agent's suite started first leaves the first file free and the verifier starts at once.
        fs = self.files(2)
        fd, i = sandbox.take_slot(fs, poll_s=0.05)
        self.assertEqual(i, 1)
        verifier = held_elsewhere(fs[0])  # fleetd's takeSlot at width 1: LOCK_NB on the first file only; it does not wait
        os.close(verifier)
        os.close(fd)

    def test_the_slot_is_released_when_its_file_closes_and_the_others_are_not_left_open(self):
        fs = self.files(3)
        before = len(os.listdir("/proc/self/fd"))
        fd, i = sandbox.take_slot(fs)
        self.assertEqual(len(os.listdir("/proc/self/fd")), before + 1)  # only the held slot's file stays open
        os.close(fd)
        os.close(held_elsewhere(fs[i]))  # free again


class Plugin(unittest.TestCase):
    """bench/agent-image/bench_slot.py, the pytest plugin baked into the agent images, loaded with its lock path moved."""

    def load(self, lock: Path):
        if "pytest" not in sys.modules:
            stub = types.ModuleType("pytest")
            stub.hookimpl = lambda **_: (lambda f: f)
            self.addCleanup(sys.modules.pop, "pytest", None)
            sys.modules["pytest"] = stub
        spec = importlib.util.spec_from_file_location("bench_slot_under_test", HERE.parent / "agent-image" / "bench_slot.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.LOCK = str(lock)
        mod.POLL_S = 0.05
        return mod

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def test_it_says_it_knows_several_slots_by_the_name_the_preflight_greps_for(self):
        text = (HERE.parent / "agent-image" / "bench_slot.py").read_text()
        self.assertIn(sandbox.SLOTS_AWARE_MARKER + " = True", text)

    def test_it_finds_the_slot_files_the_harness_made_in_index_order(self):
        mod = self.load(self.dir / "lock")
        for f in sandbox.slot_files(self.dir / "lock", 12):
            f.touch()
        (self.dir / "lock.tmp").touch()  # not a slot
        self.assertEqual(mod.slot_files(), [str(f) for f in sandbox.slot_files(self.dir / "lock", 12)])

    def test_one_slot_file_is_the_old_single_lock(self):
        mod = self.load(self.dir / "lock")
        (self.dir / "lock").touch()
        self.assertEqual(mod.slot_files(), [str(self.dir / "lock")])
        mod._take_slot(mod.FULL_SUITE_MIN_ITEMS)
        with self.assertRaises(BlockingIOError):
            held_elsewhere(self.dir / "lock")
        os.close(mod._state["fd"])

    def test_with_two_slots_a_full_suite_takes_the_free_one(self):
        mod = self.load(self.dir / "lock")
        fs = sandbox.slot_files(self.dir / "lock", 2)
        for f in fs:
            f.touch()
        other = held_elsewhere(fs[0])  # say fleetd's verifier holds the first
        mod._take_slot(mod.FULL_SUITE_MIN_ITEMS)
        self.assertIsNotNone(mod._state["slot_start"])
        with self.assertRaises(BlockingIOError):
            held_elsewhere(fs[1])
        os.close(mod._state["fd"])
        os.close(other)

    def test_with_two_free_slots_it_takes_the_last_leaving_the_verifiers_first(self):
        mod = self.load(self.dir / "lock")
        fs = sandbox.slot_files(self.dir / "lock", 2)
        for f in fs:
            f.touch()
        mod._take_slot(mod.FULL_SUITE_MIN_ITEMS)
        os.close(held_elsewhere(fs[0]))  # the first is free: a width-1 verifier gets it
        with self.assertRaises(BlockingIOError):
            held_elsewhere(fs[1])
        os.close(mod._state["fd"])

    def test_a_small_run_takes_no_slot(self):
        mod = self.load(self.dir / "lock")
        (self.dir / "lock").touch()
        mod._take_slot(mod.FULL_SUITE_MIN_ITEMS - 1)
        self.assertIsNone(mod._state["fd"])


class Audit(unittest.TestCase):
    def test_one_slot_keeps_the_old_test_and_adds_the_peak(self):
        a = report.audit_intervals([(0, 10, "a"), (10, 20, "b"), (25, 30, "c")], 1)
        self.assertEqual((a["full_suite_runs"], a["overlaps"], a["overlap_pairs"]), (3, 0, []))  # back to back is not an overlap
        self.assertEqual((a["peak"], a["held"], a["over_limit_s"]), (1, True, 0))
        self.assertEqual(a["time_at_concurrency_s"], {"0": 5.0, "1": 25.0})
        b = report.audit_intervals([(0, 10, "a"), (5, 20, "b")], 1)
        self.assertEqual((b["overlaps"], b["peak"], b["held"]), (1, 2, False))

    def test_n_slots_allow_n_at_once_and_count_the_time_at_each_level(self):
        a = report.audit_intervals([(0, 10, "verify"), (2, 8, "agent-1:pytest"), (10, 12, "score")], 2)
        self.assertEqual((a["peak"], a["held"]), (2, True))
        self.assertEqual(a["overlaps"], 1)  # pairwise overlaps are expected now and still reported
        self.assertEqual(a["time_at_concurrency_s"], {"1": 6.0, "2": 6.0})

    def test_three_at_once_on_two_slots_is_refused(self):
        a = report.audit_intervals([(0, 10, "a"), (1, 9, "b"), (2, 8, "c")], 2)
        self.assertEqual((a["peak"], a["held"], a["over_limit_s"]), (3, False, 6.0))

    def test_the_proof_check_recomputes_the_peak_and_refuses_a_lying_audit(self):
        good = report.audit_intervals([(0, 10, "a"), (1, 9, "b")], 2)
        run = {"config": {"test_slots": 2}, "slot": good}
        self.assertEqual(proof_assert.peak_held(run), (True, 2))
        forged = {**good, "intervals": good["intervals"] + [[2, 8, "c"]]}  # a third run the stored peak does not show
        self.assertEqual(proof_assert.peak_held({"config": {"test_slots": 2}, "slot": forged}), (False, 3))

    def test_one_slot_assertions_keep_their_words(self):
        run = {"config": {}, "slot": report.audit_intervals([(0, 1, "a"), (1, 2, "b")], 1)}
        out = io.StringIO()
        with redirect_stdout(out):
            proof_assert.slot_held(run, "test slot held: no two full-suite runs overlapped", "unused {n}", need_runs=True)
            proof_assert.slot_held(run, "test slot held", "unused {n}", detail_one="")
        self.assertEqual(out.getvalue(), "PASS  test slot held: no two full-suite runs overlapped: 2\nPASS  test slot held\n")
        self.assertEqual(report.slot_line(run["slot"]), "2 full-suite runs, 0 overlaps")

    def test_concurrency_of_nothing_is_nothing(self):
        self.assertEqual(concurrency([]), (0, {}))


def evidence_dir(name: str) -> Path:
    """A fleet verify directory from the batched lane's proof: slots.jsonl beside the results, as fleetd writes them."""
    d = Path(tempfile.mkdtemp())
    shutil.copy(EVIDENCE / name / "slots.jsonl", d / "slots.jsonl")
    for p in (EVIDENCE / name / "verify").glob("J*-*.json"):
        shutil.copy(p, d / p.name)
    return d


@unittest.skipUnless(EVIDENCE.is_dir(), "docs/proof/batched-lane is not in this checkout")
class Batched(unittest.TestCase):
    def measures(self, name):
        d = evidence_dir(name)
        self.addCleanup(shutil.rmtree, d)
        events = json.loads((EVIDENCE / name / "events.json").read_text())
        jobs = json.loads((EVIDENCE / name / "jobs.json").read_text())["jobs"]  # `fleet land status --json`; the harness saves the list
        return fleet_metrics.batched(events, jobs, d), d

    def test_width_two_throughput_run(self):
        # runs/w2-r1, read by hand: J2..J8 each rebased on the job ahead; J1 computed trunk's baseline (two containers), five
        # took the hand-off, J3 and J7 found the baseline cached; nine suites over eight verifications; two at once at most.
        b, d = self.measures("runs/w2-r1")
        self.assertEqual(b["landings_behind_head"], 7)
        self.assertEqual(b["invalidations"]["count"], 0)
        self.assertEqual((b["baselines"]["handed_off"], b["baselines"]["cached"], b["baselines"]["computed"]), (5, 2, 1))
        self.assertEqual((b["full_suite_runs"], b["verification_attempts"], b["full_suites_per_verification"]), (9, 8, 1.125))
        self.assertEqual(b["peak_verifications"], 2)
        self.assertGreater(b["time_at_verifications_s"]["2"], 0)

    def test_red_head_invalidates_the_job_behind_it(self):
        # red: J1 failed (two containers), J2's speculative attempt was cut and counted, then J2 verified again on trunk and
        # landed there, so it is not a landing behind the head.
        b, _ = self.measures("red")
        self.assertEqual(b["landings_behind_head"], 0)
        self.assertEqual(b["invalidations"]["count"], 1)
        self.assertEqual(b["invalidations"]["jobs"][0]["built_on"], "J1")
        self.assertAlmostEqual(b["invalidations"]["seconds"], 23.88, places=2)
        self.assertEqual((b["full_suite_runs"], b["verification_attempts"]), (4, 3))
        self.assertEqual(b["peak_verifications"], 2)

    def test_the_gate_and_the_metrics_count_the_same_suites(self):
        b, d = self.measures("runs/w2-r1")
        # friendliness._verifications reads <run_dir>/fleet-repo/.fleet/verify: lay the copy out that way
        run_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, run_dir)
        (run_dir / "fleet-repo" / ".fleet").mkdir(parents=True)
        shutil.copytree(d, run_dir / "fleet-repo" / ".fleet" / "verify")
        landings = [{"state": "landed"}] * 8
        v = friendliness._verifications({}, run_dir, {"verification_attempts": 8, "landings": landings})
        self.assertEqual(v["full_suite_runs_per_attempt"], b["full_suites_per_verification"])
        self.assertEqual(v["full_suite_runs"], b["full_suite_runs"])

    def test_a_serial_run_has_no_batched_figures(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        (d / "slots.jsonl").write_text("".join(json.dumps(s) + "\n" for s in [
            {"job": "J1", "attempt": 1, "started_at": 0, "ended_at": 10, "containers": 2, "baseline": "computed"},
            {"job": "J2", "attempt": 1, "started_at": 11, "ended_at": 20, "containers": 1, "baseline": "cached"}]))
        events = [{"type": "job_verify_started"}, {"type": "job_verify_started"}]
        jobs = [{"id": "J1", "state": "landed"}, {"id": "J2", "state": "landed"}]
        b = fleet_metrics.batched(events, jobs, d)
        self.assertEqual((b["landings_behind_head"], b["invalidations"]["count"], b["peak_verifications"]), (0, 0, 1))
        self.assertEqual(b["full_suites_per_verification"], 1.5)


class Arguments(unittest.TestCase):
    def parse_error(self, *argv) -> str:
        err = io.StringIO()
        with self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr", err):
            run_py.main(["--setup", "S3", "--fake-agent", "--out", "/nonexistent/x", *argv])
        self.assertEqual(cm.exception.code, 2)
        return err.getvalue()

    def test_a_width_above_the_slots_is_refused(self):
        self.assertIn("--verify-width 2: want 1 to --test-slots (1)", self.parse_error("--verify-width", "2"))
        self.assertIn("--verify-width 3: want 1 to --test-slots (2)", self.parse_error("--test-slots", "2", "--verify-width", "3"))

    def test_zero_slots_is_refused(self):
        self.assertIn("--test-slots: want 1 or more", self.parse_error("--test-slots", "0"))

    def test_s3s_width_is_the_slots_unless_given(self):
        width = lambda slots, w=None: s3.S3Fleet.verify_width(SimpleNamespace(cfg=SimpleNamespace(test_slots=slots, verify_width=w)))
        self.assertEqual((width(1), width(2), width(2, 1), width(4, 3)), (1, 2, 1, 3))
        with self.assertRaises(SystemExit):
            width(1, 2)

if __name__ == "__main__":
    unittest.main()
