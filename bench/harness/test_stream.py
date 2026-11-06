"""The stream parser, on lines shaped like what Claude Code 2.1.319 actually writes."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stream  # noqa: E402

USAGE = {"inputTokens": 6, "outputTokens": 61, "cacheReadInputTokens": 36264, "cacheCreationInputTokens": 406, "costUSD": 0.0058724}
CUMULATIVE = {"inputTokens": 14, "outputTokens": 996, "cacheReadInputTokens": 98440, "cacheCreationInputTokens": 7619, "costUSD": 0.0503}


def lines(*events) -> Path:
    f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
    for e in events:
        f.write(e if isinstance(e, str) else json.dumps(e))
        f.write("\n")
    f.close()
    return Path(f.name)


def assistant(mid, *blocks, **usage):
    return {"type": "assistant", "message": {"id": mid, "usage": usage, "content": list(blocks)}}


class ParseStream(unittest.TestCase):
    def test_resume_takes_the_delta_not_the_running_total(self):
        p = stream.parse_stream(lines({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2,
                                       "total_cost_usd": 0.0503, "modelUsage": {"m": CUMULATIVE},
                                       "model_usage_since_last_result": {"m": USAGE}}))
        self.assertEqual(p["tokens"], {"input": 6, "output": 61, "cache_read": 36264, "cache_write": 406})
        self.assertEqual(p["cumulative_tokens"]["cache_read"], 98440)
        self.assertAlmostEqual(p["cost_usd"], 0.0058724)
        self.assertEqual(p["usage_source"], "since_last_result")

    def test_killed_run_counts_messages_as_a_lower_bound(self):
        p = stream.parse_stream(lines(assistant("a", input_tokens=5, output_tokens=1), assistant("a", input_tokens=5, output_tokens=2),
                                      assistant("b", input_tokens=7, output_tokens=3, cache_read_input_tokens=100)))
        self.assertFalse(p["has_result"])
        self.assertEqual(p["tokens"], {"input": 12, "output": 5, "cache_read": 100, "cache_write": 0})
        self.assertEqual(p["usage_source"], "messages_lower_bound")

    def test_tools_and_paths(self):
        p = stream.parse_stream(lines(
            assistant("a", {"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/rich/live.py"}}),
            assistant("b", {"type": "tool_use", "name": "Edit", "input": {"file_path": "/workspace/rich/live.py"}}),
            assistant("c", {"type": "tool_use", "name": "Bash", "input": {"command": "cat rich/file_proxy.py && head -15 CHANGELOG.md; ls tests/test_live.py"}}),
        ))
        self.assertEqual(p["tool_counts"], {"Read": 1, "Edit": 1, "Bash": 1})
        self.assertEqual(p["files_read"], ["rich/live.py"])
        self.assertEqual(p["files_edited"], ["rich/live.py"])
        self.assertEqual(p["files_in_bash"], ["rich/file_proxy.py", "CHANGELOG.md", "tests/test_live.py"])

    def test_retries_and_rate_limits_are_kept_apart_from_wall_clock(self):
        p = stream.parse_stream(lines(
            {"type": "system", "subtype": "api_retry", "attempt": 1, "retry_delay_ms": 1500, "error": "rate_limit", "error_status": 429},
            {"type": "system", "subtype": "api_retry", "attempt": 2, "retry_delay_ms": 3000, "error": "overloaded", "error_status": 529},
            {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.56}}}},
        ))
        self.assertEqual(p["throttle_ms"], 4500)
        self.assertEqual(len(p["api_retries"]), 2)
        self.assertEqual(p["rate_limit_events"][0]["five_hour"], 0.56)

    def test_bad_lines_are_counted_not_fatal(self):
        p = stream.parse_stream(lines("not json", {"type": "system", "subtype": "init", "session_id": "s", "tools": ["Bash"]}))
        self.assertEqual(p["malformed_lines"], 1)
        self.assertEqual(p["session_id"], "s")


if __name__ == "__main__":
    unittest.main()
