"""The login: per-invocation checks, the wait for a renewed host token, the safety stop inside the token's life, and the
setup-token source. Fake tokens, a fake clock and temporary files only: no real login is read."""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import auth  # noqa: E402

FAKE_OAUTH = "sk-ant-oat01-" + "x" * 40   # shaped like a token; not one
FAKE_API = "sk-ant-api03-" + "y" * 40


class Env(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.cred, self.cloud = d / "credentials.json", d / "cloud.env"
        self.saved = auth.CRED, auth.CLOUD_ENV
        auth.CRED, auth.CLOUD_ENV = self.cred, self.cloud

    def tearDown(self) -> None:
        auth.CRED, auth.CLOUD_ENV = self.saved
        self.tmp.cleanup()

    def host(self, value: str, expires_at: float) -> None:
        self.cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": value, "expiresAt": int(expires_at * 1000),
                                                           "refreshToken": "never-read"}}))

    def cloud_env(self, text: str, mode: int = 0o600) -> None:
        self.cloud.write_text(text)
        os.chmod(self.cloud, mode)


class HostSource(Env):
    def test_wait_returns_at_once_when_the_token_is_long_enough(self) -> None:
        self.host("tok-a", 10_000)
        tok, waited = auth.wait_for_token(3000, clock=lambda: 1000.0, sleep=lambda s: self.fail("no wait expected"))
        self.assertEqual((tok.value, waited), ("tok-a", 0.0))

    def test_waits_until_the_host_renews_the_token(self) -> None:
        now = [1000.0]
        self.host("old", 2000)  # 1000 s left, needs 3000
        seen = []

        def sleep(s: float) -> None:
            now[0] += s
            if now[0] >= 1300:  # the operator used Claude Code on the host: a new 8 h token
                self.host("new", now[0] + 8 * 3600)

        tok, waited = auth.wait_for_token(3000, clock=lambda: now[0], sleep=sleep, on_wait=lambda r, w: seen.append((r, w)), poll_s=30)
        self.assertEqual(tok.value, "new")
        self.assertEqual(waited, 300.0)
        self.assertEqual(seen[0], (1000.0, 0.0))

    def test_refused_after_the_longest_wait(self) -> None:
        now = [0.0]
        self.host("old", 100)

        def sleep(s: float) -> None:
            now[0] += s
        with self.assertRaises(auth.TokenRefused) as e:
            auth.wait_for_token(3000, clock=lambda: now[0], sleep=sleep, max_wait_s=600, poll_s=60)
        self.assertNotIn("old", str(e.exception))

    def test_safety_stop_comes_before_expiry(self) -> None:
        tok = auth.Token("t", 10_000, "host")
        self.assertEqual(auth.invocation_hard_s(5000, tok, now=0), (5000, False))
        stop, lowered = auth.invocation_hard_s(20_000, tok, now=0)
        self.assertTrue(lowered)
        self.assertEqual(stop, 10_000 - auth.STOP_MARGIN_S)

    def test_need_covers_the_whole_safety_stop_so_it_is_never_lowered(self) -> None:
        # gate review finding 1: a start checked for 2 x budget + 300 s ran under a 4 x budget stop, lowered to fit the token,
        # so only sessions long blocked in fleet's lane (S3) could be cut. Now the start needs the stop itself and more.
        hard = 4 * 1700  # agno: HARD_FACTOR budgets
        need = auth.invocation_need_s(hard)
        self.assertEqual(need, hard + auth.CONTAINER_SLACK_S + auth.KILL_GRACE_S + auth.STOP_MARGIN_S + auth.START_MARGIN_S)
        tok = auth.Token("t", need, "host")  # a token that just passed the check
        for late in (0, 60, auth.START_MARGIN_S):  # the start follows the check by up to START_MARGIN_S
            stop, lowered = auth.invocation_hard_s(hard, tok, now=late)
            self.assertEqual((stop, lowered), (hard, False))
        old_need = 2 * 1700 + 300  # what the old check let start
        stop, lowered = auth.invocation_hard_s(hard, auth.Token("t", old_need, "host"), now=0)
        self.assertTrue(lowered)  # the old window, now never started: wait_for_token(need) holds such a start instead
        self.assertLess(old_need, need)

    def test_the_kill_grace_matches_the_budgets(self) -> None:
        import budget
        self.assertEqual(auth.KILL_GRACE_S, budget.KILL_GRACE_S)

    def test_a_token_without_expiry_never_waits_and_never_lowers(self) -> None:
        tok = auth.Token("t", math.inf, "env-file")
        self.assertEqual(auth.invocation_hard_s(4 * 3150, tok, now=0), (4 * 3150, False))

    def test_read_token_keeps_its_contract(self) -> None:  # tools/cloud/fleetcloud.py calls it
        import time
        self.host("t", time.time() + 100)
        with self.assertRaises(auth.TokenRefused):
            auth.read_token(600, what="a cloud job needs to start")
        self.host("t", time.time() + 10_000)
        self.assertEqual(auth.read_token(600).value, "t")

    def test_repr_never_shows_the_value(self) -> None:
        self.assertNotIn(FAKE_OAUTH, repr(auth.Token(FAKE_OAUTH, 1e12)))
        self.assertNotIn(FAKE_OAUTH, str(auth.Token(FAKE_OAUTH, math.inf, "env-file")))


class EnvFileSource(Env):
    def test_reads_the_setup_token_without_expiry(self) -> None:
        self.cloud_env(f"DAYTONA_API_KEY=d\nFLEET_REMOTE_CLAUDE_TOKEN={FAKE_API}\n{auth.ENV_FILE_KEY}='{FAKE_OAUTH}'\n")
        tok, waited = auth.wait_for_token(1e9, "env-file", clock=lambda: 0.0, sleep=lambda s: self.fail("no wait"))
        self.assertEqual((tok.value, waited, tok.source), (FAKE_OAUTH, 0.0, "env-file"))
        self.assertEqual(auth.invocation_hard_s(5000, tok)[1], False)

    def test_never_falls_back_to_the_cloud_runners_key(self) -> None:
        self.cloud_env(f"FLEET_REMOTE_CLAUDE_TOKEN={FAKE_OAUTH}\n")
        with self.assertRaises(auth.TokenRefused) as e:
            auth.current("env-file")
        self.assertIn("setup-token", str(e.exception))

    def test_refuses_an_api_key(self) -> None:
        self.cloud_env(f"{auth.ENV_FILE_KEY}={FAKE_API}\n")
        with self.assertRaises(auth.TokenRefused) as e:
            auth.current("env-file")
        self.assertIn("API key", str(e.exception))
        self.assertNotIn(FAKE_API, str(e.exception))

    def test_refuses_a_file_others_can_read(self) -> None:
        self.cloud_env(f"{auth.ENV_FILE_KEY}={FAKE_OAUTH}\n", mode=0o644)
        with self.assertRaises(auth.TokenRefused) as e:
            auth.current("env-file")
        self.assertNotIn(FAKE_OAUTH, str(e.exception))

    def test_the_secret_scan_knows_its_shape(self) -> None:
        import report
        self.assertTrue(report.SECRET.search(FAKE_OAUTH.encode()))
        self.assertEqual(auth.SCAN_SHAPE.pattern, report.SECRET_PATTERN)
        self.cloud_env(f"{auth.ENV_FILE_KEY}=sk-ant-oat-short\n")  # an OAuth prefix the scan would not see
        with self.assertRaises(auth.TokenRefused):
            auth.current("env-file")


if __name__ == "__main__":
    unittest.main()
