"""A7 item 4: the session budget is active time. Synthetic stream logs and a fake clock: no run, no model."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import budget  # noqa: E402

T0 = 1_000_000.0


def stamp(t: float) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(T0 + t, datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def use(i: str, name: str, t: float) -> str:
    return json.dumps({"type": "assistant", "timestamp": stamp(t), "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": {}}]}})


def done(i: str, t: float) -> str:
    return json.dumps({"type": "user", "timestamp": stamp(t), "message": {"content": [{"type": "tool_result", "tool_use_id": i, "content": "x"}]}})


class Active(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "s.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *lines: str) -> None:
        self.log.write_text("\n".join(lines) + "\n")

    def test_time_blocked_in_fleet_calls_is_not_active_time(self):
        self.write(use("a", "mcp__fleet__lease_acquire", 10), done("a", 410), use("b", "mcp__fleet__land_wait", 500), done("b", 700))
        b = budget.Budget(self.log, T0, 1000)
        b.poll(T0 + 800)
        self.assertEqual(b.blocked_s(T0 + 800), 600.0)
        self.assertEqual(b.active_s(T0 + 800), 200.0)

    def test_other_tools_do_not_count_as_blocked(self):
        self.write(use("a", "Bash", 10), done("a", 400))
        b = budget.Budget(self.log, T0, 1000)
        b.poll(T0 + 500)
        self.assertEqual((b.blocked_s(T0 + 500), b.active_s(T0 + 500)), (0.0, 500.0))

    def test_a_call_still_open_counts_up_to_now(self):
        self.write(use("a", "mcp__fleet__lease_acquire", 100))
        b = budget.Budget(self.log, T0, 1000)
        b.poll(T0 + 150)
        self.assertEqual(b.blocked_s(T0 + 900), 800.0)
        self.assertEqual(b.active_s(T0 + 900), 100.0)

    def test_parallel_calls_are_blocked_once(self):
        self.write(use("a", "mcp__fleet__lease_acquire", 100), use("b", "mcp__fleet__board_intents", 150), done("b", 160), done("a", 300))
        b = budget.Budget(self.log, T0, 1000)
        b.poll(T0 + 400)
        self.assertEqual(b.blocked_s(T0 + 400), 200.0)

    def test_the_log_may_grow_between_polls_and_end_mid_line(self):
        self.write(use("a", "mcp__fleet__land_wait", 10))
        b = budget.Budget(self.log, T0, 1000)
        b.poll(T0 + 20)
        with open(self.log, "a") as f:
            f.write(done("a", 110)[:30])  # half a line
        b.poll(T0 + 120)
        self.assertEqual(b.blocked_s(T0 + 120), 110.0)  # still open
        with open(self.log, "a") as f:
            f.write(done("a", 110)[30:] + "\n")
        b.poll(T0 + 130)
        self.assertEqual(b.blocked_s(T0 + 130), 100.0)

    def test_expiry_is_active_time_over_the_budget_not_wall_time(self):
        self.write(use("a", "mcp__fleet__lease_acquire", 100), done("a", 900))
        b = budget.Budget(self.log, T0, 500)
        b.poll(T0 + 1000)
        self.assertIsNone(b.expired(T0 + 1000))  # 1000 s of wall, 200 active
        self.assertIsNone(b.expired(T0 + 1300))  # 500 active: not over
        self.assertEqual(b.expired(T0 + 1301), "active_budget")

    def test_the_safety_stop_is_four_budgets_of_wall_time(self):
        self.write(use("a", "mcp__fleet__lease_acquire", 1))
        b = budget.Budget(self.log, T0, 500)
        b.poll(T0 + 10)
        self.assertIsNone(b.expired(T0 + 1999))
        self.assertEqual(b.expired(T0 + 2000), "hard_stop")

    def test_a_session_without_fleet_calls_has_the_old_rule(self):
        self.write(use("a", "Bash", 1), done("a", 2))
        b = budget.Budget(self.log, T0, 500)
        b.poll(T0 + 600)
        self.assertEqual(b.expired(T0 + 501), "active_budget")
        self.assertIsNone(b.expired(T0 + 500))


class Watch(unittest.TestCase):
    def run_watch(self, lines: list[tuple[float, str]], limit: float, stop_at: float, dies_on: str | None = None):
        """`lines` are (time, line): the stream log grows as the fake clock passes each time, as a live session's does."""
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "s.jsonl"
            log.write_text("")
            clock = {"t": T0}
            sent: list[tuple[float, str]] = []
            state = {"alive": True, "next": 0}

            def release() -> None:
                while state["next"] < len(lines) and lines[state["next"]][0] <= clock["t"] - T0:
                    with open(log, "a") as f:
                        f.write(lines[state["next"]][1] + "\n")
                    state["next"] += 1

            def wait(seconds: float) -> None:
                clock["t"] += seconds
                release()
                if clock["t"] >= T0 + stop_at:
                    state["alive"] = False

            def kill(sig: str) -> None:
                sent.append((clock["t"] - T0, sig))
                if sig == dies_on:
                    state["alive"] = False

            res = budget.watch(lambda: state["alive"], wait, budget.Budget(log, T0, limit), kill, clock=lambda: clock["t"])
            return res, sent

    def test_a_session_that_ends_inside_its_budget_is_left_alone(self):
        res, sent = self.run_watch([(1, use("a", "Bash", 1)), (2, done("a", 2))], 100, 50)
        self.assertEqual(sent, [])
        self.assertIsNone(res["killed_by"])
        self.assertEqual((res["active_s"], res["blocked_s"]), (50.0, 0.0))

    def test_blocked_time_extends_the_deadline_so_the_kill_comes_later(self):
        res, sent = self.run_watch([(0, use("a", "mcp__fleet__lease_acquire", 0)), (200, done("a", 200))], 100, 1000, dies_on="TERM")
        self.assertEqual(sent[0][1], "TERM")
        self.assertAlmostEqual(sent[0][0], 301, delta=1)  # 200 blocked + 100 budget, not 100
        self.assertEqual(res["killed_by"], "active_budget")
        self.assertAlmostEqual(res["blocked_s"], 200.0, delta=1)

    def test_term_is_followed_by_kill_after_the_grace_when_the_session_will_not_die(self):
        res, sent = self.run_watch([(1, use("a", "Bash", 1)), (2, done("a", 2))], 30, 200, dies_on="KILL")
        self.assertEqual([s for _, s in sent], ["TERM", "KILL"])
        self.assertGreaterEqual(sent[1][0] - sent[0][0], budget.KILL_GRACE_S)

    def test_a_session_blocked_for_good_hits_the_safety_stop(self):
        res, sent = self.run_watch([(0, use("a", "mcp__fleet__lease_acquire", 0))], 100, 10_000, dies_on="TERM")
        self.assertEqual(res["killed_by"], "hard_stop")
        self.assertAlmostEqual(sent[0][0], 400, delta=1)


if __name__ == "__main__":
    unittest.main()
