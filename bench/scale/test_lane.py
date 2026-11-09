"""bench/scale/lane.py on small hand-made event logs: what holds at width 1, what holds at width W,
and the breakages each width must catch. (The event log of the recorded N=100 batched run,
docs/proof/batched-lane/scale-n100/, was not kept, only its check output, so these stand in for it.)

    python3 -m unittest bench/scale/test_lane.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lane  # noqa: E402


class Log:
    def __init__(self):
        self.evs = []
        self.add("trunk_initialized", tip="T0")

    def add(self, type_, **p):
        self.evs.append({"id": len(self.evs) + 1, "type": type_, "p": p})
        return self

    def rebase(self, job, base, commit, on=()):
        return self.add("job_rebased", job=job, base=base, rebased=commit, speculative_on=list(on))

    def start(self, job):
        return self.add("job_verify_started", job=job)

    def result(self, job):
        return self.add("job_verify_result", job=job)

    def land(self, job, old, new):
        return self.add("job_landing", job=job, old=old, new=new).add("job_landed", job=job)


def serial_run():
    return (Log().add("job_checked", job="J1").rebase("J1", "T0", "A").start("J1").result("J1").land("J1", "T0", "A")
            .add("job_checked", job="J2").rebase("J2", "A", "B").start("J2").result("J2").land("J2", "A", "B")).evs


def batched_run():
    """J2 is verified on J1's commit while J1 verifies; J1 lands, then J2 lands on it."""
    return (Log().add("job_checked", job="J1").rebase("J1", "T0", "A").start("J1")
            .add("job_checked", job="J2").rebase("J2", "A", "B", on=["J1"]).start("J2")
            .result("J1").add("job_landing", job="J1", old="T0", new="A")
            .result("J2").add("job_landing", job="J2", old="A", new="B")   # J2 behind the head: written before J1 lands
            .add("job_landed", job="J1").add("job_landed", job="J2")).evs


def ok(checks):
    return {k: v[0] for k, v in checks.items()}


class SerialLane(unittest.TestCase):
    def test_a_serial_run_passes_at_width_one(self):
        self.assertEqual(ok(lane.lane_checks(serial_run(), 1)), {"lane_serial": True, "landing_chain_cas": True})

    def test_width_one_still_fails_the_interleaved_run_it_always_failed(self):
        got = ok(lane.lane_checks(batched_run(), 1))
        self.assertEqual(got, {"lane_serial": False, "landing_chain_cas": False})

    def test_a_landing_that_is_not_on_trunk_fails(self):
        evs = (Log().add("job_checked", job="J1").rebase("J1", "T0", "A").start("J1").result("J1").land("J1", "XX", "A")).evs
        self.assertFalse(lane.lane_checks(evs, 1)["landing_chain_cas"][0])


class BatchedLane(unittest.TestCase):
    def test_a_batched_run_passes_at_width_two(self):
        self.assertEqual(ok(lane.lane_checks(batched_run(), 2)), {
            "lane_in_flight_at_most_width": True, "landing_chain_cas": True,
            "speculation_lands_on_its_head_or_is_reverified": True, "landings_in_queue_order": True})

    def test_a_serial_run_also_passes_at_width_two(self):
        self.assertTrue(all(ok(lane.lane_checks(serial_run(), 2)).values()))

    def test_more_than_width_verifying_fails(self):
        log = Log()
        for j, base, c in (("J1", "T0", "A"), ("J2", "A", "B"), ("J3", "B", "C")):
            log.add("job_checked", job=j).rebase(j, base, c).start(j)
        self.assertFalse(lane.lane_checks(log.evs, 2)["lane_in_flight_at_most_width"][0])
        self.assertTrue(lane.lane_checks(log.evs, 3)["lane_in_flight_at_most_width"][0])

    def test_a_landing_whose_old_is_not_the_previous_landings_new_fails(self):
        evs = batched_run()
        for e in evs:
            if e["type"] == "job_landing" and e["p"]["job"] == "J2":
                e["p"]["old"] = "ZZ"
        self.assertFalse(lane.lane_checks(evs, 2)["landing_chain_cas"][0])

    def test_landing_on_a_verification_older_than_an_invalidation_fails(self):
        # J2 was verified on J1's commit, J1 was rejected (J2 invalidated), and J2 landed without being verified again.
        evs = (Log().add("job_checked", job="J1").rebase("J1", "T0", "A").start("J1")
               .add("job_checked", job="J2").rebase("J2", "A", "B", on=["J1"]).start("J2").result("J2")
               .add("job_rejected", job="J1").add("job_verify_invalidated", job="J2", built_on="J1")
               .land("J2", "T0", "B")).evs
        self.assertFalse(lane.lane_checks(evs, 2)["speculation_lands_on_its_head_or_is_reverified"][0])

    def test_invalidated_and_reverified_lands(self):
        evs = (Log().add("job_checked", job="J1").rebase("J1", "T0", "A").start("J1")
               .add("job_checked", job="J2").rebase("J2", "A", "B", on=["J1"]).start("J2")
               .add("job_rejected", job="J1").add("job_verify_invalidated", job="J2", built_on="J1")
               .add("job_checked", job="J2").rebase("J2", "T0", "B2").start("J2").result("J2").land("J2", "T0", "B2")).evs
        self.assertTrue(all(ok(lane.lane_checks(evs, 2)).values()), lane.lane_checks(evs, 2))

    def test_landing_a_commit_other_than_the_one_verified_fails(self):
        evs = batched_run()
        for e in evs:
            if e["type"] == "job_landing" and e["p"]["job"] == "J2":
                e["p"]["new"] = "EVIL"
        self.assertFalse(lane.lane_checks(evs, 2)["speculation_lands_on_its_head_or_is_reverified"][0])

    def test_landing_out_of_queue_order_fails(self):
        evs = (Log().add("job_checked", job="J1").rebase("J1", "T0", "A").start("J1")
               .add("job_checked", job="J2").rebase("J2", "T0", "B").start("J2").result("J2").land("J2", "T0", "B")
               .result("J1").land("J1", "B", "A")).evs
        self.assertFalse(lane.lane_checks(evs, 2)["landings_in_queue_order"][0])


class ConfiguredWidth(unittest.TestCase):
    def width(self, config):
        with tempfile.TemporaryDirectory() as d:
            if config is not None:
                Path(d, "config.json").write_text(json.dumps(config))
            return lane.configured_width(d)

    def test_it_is_read_from_the_fleet_config(self):
        self.assertEqual(self.width({"verify_width": 2, "lease_ttl": "180s"}), 2)

    def test_absent_means_the_serial_lane(self):
        self.assertEqual((self.width(None), self.width({}), self.width({"verify_width": 0})), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
