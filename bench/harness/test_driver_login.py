"""Runner.invoke with a real (non-fake) login, through the code that runs it: the wait for a renewed host token, the safety
stop brought inside the token's life (and a kill there recorded as token_cut), and S3's per-message final usage. Only docker
is replaced, and the login is a temporary credentials file holding a fake token: no real login is read."""
from __future__ import annotations

import datetime
import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import auth  # noqa: E402
import driver  # noqa: E402

FAKE = "sk-ant-oat01-" + "f" * 40


def now_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def assistant(mid: str, *content) -> dict:
    return {"type": "assistant", "timestamp": now_stamp(), "message": {"id": mid, "model": "claude-sonnet-5-5",
            "usage": {"input_tokens": 2, "output_tokens": 3, "cache_read_input_tokens": 100}, "content": list(content)}}


RESULT = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
          "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 2, "outputTokens": 90}},
          "model_usage_since_last_result": {"claude-sonnet-5-5": {"inputTokens": 2, "outputTokens": 90, "costUSD": 0.01}}}


class Harness(unittest.TestCase):
    SESSION = "6f1c2a9e-0000-4000-8000-00000000b0b0"

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.cred = self.tmp / "credentials.json"
        self.saved = auth.CRED
        auth.CRED = self.cred
        self.stdin_seen: list[bytes] = []

    def tearDown(self) -> None:
        auth.CRED = self.saved

    def host(self, value: str, left_s: float) -> None:
        self.cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": value, "expiresAt": int((time.time() + left_s) * 1000)}}))

    def invoke(self, lines: list[dict], *, ends: bool, setup_name: str = "S2", transcript: str = "", timeout_s: float = 0.5) -> tuple[dict, driver.Runner]:
        test = self

        class Session:  # `docker exec ... claude -p`: takes the token on stdin, writes its stream, ends or runs until signalled
            def __init__(self, cmd, stdin, stdout, stderr, env):
                self.returncode = None
                outer = self

                class In(io.BytesIO):
                    def close(self_inner):
                        test.stdin_seen.append(self_inner.getvalue())
                        super().close()
                self.stdin = In()
                stdout.write(("\n".join(json.dumps(e) for e in lines) + "\n").encode())
                stdout.flush()
                if ends:
                    outer.returncode = 0

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    time.sleep(min(timeout or 0, 0.01))
                    raise subprocess.TimeoutExpired("claude", timeout)
                return self.returncode

        procs: list[Session] = []

        def popen(*a, **kw):
            procs.append(Session(*a, **kw))
            return procs[-1]

        def stop_session(agent, session, sig):
            procs[-1].returncode = -15

        runner = driver.Runner.__new__(driver.Runner)
        runner.cfg = types.SimpleNamespace(fake=False, fake_plan={}, seed=1, fake_own_suite=[], model="claude-sonnet-5-5", effort="medium",
                                           max_turns=5, token_source="host", token_wait_max_s=30.0)
        runner.workload = types.SimpleNamespace(agent_env=lambda: {})
        runner.run_dir, runner.t0, runner.tracked = self.tmp, time.monotonic(), None
        runner.token_waits, runner.setup_timeout = [], timeout_s
        runner.stop_session = stop_session
        setup = types.SimpleNamespace(name=setup_name, invocation_timeout=lambda: timeout_s, agent_env=lambda a, t: {}, claude_flags=lambda a: [])
        agent = types.SimpleNamespace(name="agent-1", container="c", cpu_s=lambda: 0.0,
                                      sh=lambda script, **kw: subprocess.CompletedProcess(script, 0, stdout=transcript, stderr=""))
        with mock.patch.object(driver.subprocess, "Popen", popen), mock.patch.object(driver.budget, "POLL_S", 0.01):
            inv = runner.invoke(agent, setup, {"id": "t"}, "do it", self.SESSION, 0, resume=False)
        return inv, runner


class Login(Harness):
    def test_a_short_token_is_waited_for_and_the_wait_recorded(self) -> None:
        self.host("old-" + FAKE, 0.5)  # less than this start needs (2 x 0.5 s + 300 s)

        def renew() -> None:
            time.sleep(0.3)
            self.host(FAKE, 8 * 3600)  # Claude Code on the host renewed its login
        threading.Thread(target=renew).start()
        with mock.patch.object(auth, "POLL_S", 0.05):
            inv, runner = self.invoke([assistant("m1"), RESULT], ends=True)
        self.assertEqual(len(runner.token_waits), 1)
        w = runner.token_waits[0]
        self.assertGreaterEqual(w["waited_s"], 0.25)
        self.assertGreaterEqual(w["end_s"] - w["start_s"], 0.25)
        self.assertEqual(self.stdin_seen, [FAKE.encode() + b"\n"])  # the renewed token, over stdin only
        self.assertFalse(inv["hard_lowered_by_token"])
        self.assertFalse(inv["token_cut"])

    def test_the_safety_stop_comes_inside_the_tokens_life_and_a_kill_there_is_token_cut(self) -> None:
        self.host(FAKE, 1.6)
        blocked = assistant("m1", {"type": "tool_use", "id": "u1", "name": "mcp__fleet__land_wait", "input": {}})  # never answered: blocked
        with mock.patch.object(auth, "START_MARGIN_S", 0.0), mock.patch.object(auth, "STOP_MARGIN_S", 0.3):
            inv, runner = self.invoke([blocked], ends=False)
        self.assertTrue(inv["hard_lowered_by_token"])
        self.assertEqual(inv["hard_stop_s"], 1)  # int(1.6 - 0.3); four budgets would be 2 s
        self.assertEqual((inv["killed_by"], inv["exit"], inv["token_cut"]), ("hard_stop", 124, True))
        self.assertEqual(runner.token_waits, [])

    def test_a_refusal_after_the_longest_wait_names_no_secret(self) -> None:
        self.host("old-" + FAKE, 0.1)
        with mock.patch.object(auth, "POLL_S", 0.05), self.assertRaises(auth.TokenRefused) as e:
            runner = driver.Runner.__new__(driver.Runner)
            runner.cfg = types.SimpleNamespace(token_source="host", token_wait_max_s=0.2)
            runner.token_waits, runner.setup_timeout, runner.t0 = [], 0.5, time.monotonic()
            runner.token_for(driver._Named("agent-1"), {"id": "t"})
        self.assertNotIn(FAKE, str(e.exception))


class S3FinalUsage(Harness):
    def test_each_messages_final_usage_is_kept_for_conflict_rounds(self) -> None:
        self.host(FAKE, 8 * 3600)
        transcript = "\n".join(json.dumps(e) for e in [
            {"type": "assistant", "message": {"id": "m1", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 2, "output_tokens": 40}}},
            {"type": "assistant", "message": {"id": "m1", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 2, "output_tokens": 90}}},
            {"type": "assistant", "message": {"id": "other-session", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 1, "output_tokens": 1}}}])
        inv, _ = self.invoke([assistant("m1"), RESULT], ends=True, setup_name="S3", transcript=transcript)
        kept = json.loads((self.tmp / "agents" / "agent-1" / "t.0.usage.json").read_text())
        self.assertEqual(list(kept), ["m1"])  # this invocation's messages only
        self.assertEqual(kept["m1"][1]["output"], 90)  # the last usage the API returned, not the stream's opening 3
        self.assertNotIn(FAKE, json.dumps(kept))
        self.assertEqual(inv["tokens"]["output"], 90)  # a session with a result line stays as the CLI reported it

    def test_s2_keeps_no_usage_file(self) -> None:
        self.host(FAKE, 8 * 3600)
        self.invoke([assistant("m1"), RESULT], ends=True, setup_name="S2")
        self.assertFalse((self.tmp / "agents" / "agent-1" / "t.0.usage.json").exists())


if __name__ == "__main__":
    unittest.main()
