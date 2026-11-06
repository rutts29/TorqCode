"""Accounting from one `claude -p --output-format stream-json --verbose` log."""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

TOKEN_CLASSES = ("input", "cache_write", "cache_read", "output")
WORKSPACE = "/workspace/"
# Paths of this repo as they appear in a shell command. Real agents read and edit mostly through Bash
# (`cat`, heredocs), which the Read and Edit tool counts never see, so this is what makes duplicated
# reads visible at all. Approximate: it cannot tell a read from a write or a mention.
BASH_PATH = re.compile(r"(?<![\w./-])(?:\./)?((?:rich|tests|docs|benchmarks|examples|tools)/[\w./-]+\.\w+|[A-Z][A-Z_]+\.(?:md|rst|txt))")


def zero_tokens() -> dict[str, int]:
    return {c: 0 for c in TOKEN_CLASSES}


def tokens_total(t: dict[str, int]) -> int:
    return sum(t[c] for c in TOKEN_CLASSES)


def add_tokens(a: dict[str, int], b: dict[str, int]) -> dict[str, int]:
    return {c: a[c] + b[c] for c in TOKEN_CLASSES}


def sub_tokens(a: dict[str, int], b: dict[str, int]) -> dict[str, int]:
    return {c: a[c] - b[c] for c in TOKEN_CLASSES}


def _from_model_usage(model_usage: dict) -> dict[str, int]:
    """modelUsage covers subagents and compaction; plain `usage` covers the main loop only."""
    t = zero_tokens()
    for u in model_usage.values():
        t["input"] += int(u.get("inputTokens", 0))
        t["output"] += int(u.get("outputTokens", 0))
        t["cache_read"] += int(u.get("cacheReadInputTokens", 0))
        t["cache_write"] += int(u.get("cacheCreationInputTokens", 0))
    return t


def _from_message_usage(u: dict) -> dict[str, int]:
    return {
        "input": int(u.get("input_tokens", 0) or 0),
        "output": int(u.get("output_tokens", 0) or 0),
        "cache_read": int(u.get("cache_read_input_tokens", 0) or 0),
        "cache_write": int(u.get("cache_creation_input_tokens", 0) or 0),
    }


def _rel(path: str) -> str:
    return path[len(WORKSPACE):] if path.startswith(WORKSPACE) else path


def parse_stream(path: Path) -> dict:
    """Everything the run report needs from one invocation. A log with no result line (a kill, a
    timeout) still yields its token count from the per-message usage, with has_result=False."""
    out: dict = {
        "has_result": False,
        "lines": 0,
        "malformed_lines": 0,
        "session_id": None,
        "init": {},
        "subtype": None,
        "is_error": None,
        "terminal_reason": None,
        "stop_reason": None,
        "api_error_status": None,
        "errors": [],
        "num_turns": 0,
        "duration_ms": 0,
        "duration_api_ms": 0,
        "cost_usd": 0.0,
        "tokens": zero_tokens(),
        "cumulative_tokens": zero_tokens(),
        "cumulative_cost_usd": 0.0,
        "usage_source": None,
        "model_usage": {},
        "models": [],
        "permission_denials": 0,
        "api_retries": [],
        "throttle_ms": 0,
        "rate_limit_events": [],
        "tool_counts": {},
        "files_read": [],
        "files_edited": [],
        "files_in_bash": [],
    }
    tools: collections.Counter = collections.Counter()
    per_message: dict[str, dict[str, int]] = {}
    anonymous = 0
    for raw in path.read_text(errors="replace").splitlines():
        if not raw.strip():
            continue
        out["lines"] += 1
        try:
            ev = json.loads(raw)
        except ValueError:
            out["malformed_lines"] += 1
            continue
        kind, sub = ev.get("type"), ev.get("subtype")
        if kind == "system" and sub == "init":
            out["session_id"] = ev.get("session_id")
            out["init"] = {
                k: ev.get(k)
                for k in ("model", "permissionMode", "cwd", "claude_code_version", "apiKeySource", "tools")
            }
            out["init"]["mcp_servers"] = [m.get("name") for m in ev.get("mcp_servers", [])]
        elif kind == "system" and sub == "api_retry":
            delay = int(ev.get("retry_delay_ms") or 0)
            out["api_retries"].append(
                {"attempt": ev.get("attempt"), "delay_ms": delay, "error": ev.get("error"),
                 "status": ev.get("error_status")}
            )
            out["throttle_ms"] += delay
        elif kind == "rate_limit_event":
            info = ev.get("rate_limit_info") or {}
            out["rate_limit_events"].append(
                {**{k: info.get(k) for k in ("status", "utilization", "resetsAt", "rateLimitType", "errorCode") if k in info},
                 "five_hour": ((info.get("unifiedWindows") or {}).get("five_hour") or {}).get("utilization")}
            )
        elif kind == "assistant":
            msg = ev.get("message") or {}
            key = msg.get("id")
            if not key:
                anonymous += 1
                key = f"anon-{anonymous}"
            if msg.get("usage"):
                per_message[key] = _from_message_usage(msg["usage"])  # later blocks repeat or grow it
            for block in msg.get("content") or []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name, tool_input = block.get("name", "?"), block.get("input") or {}
                tools[name] += 1
                fp = tool_input.get("file_path") or tool_input.get("notebook_path")
                if name == "Read" and fp:
                    out["files_read"].append(_rel(fp))
                elif name in ("Edit", "Write", "NotebookEdit", "MultiEdit") and fp:
                    out["files_edited"].append(_rel(fp))
                elif name == "Bash":
                    out["files_in_bash"].extend(BASH_PATH.findall(str(tool_input.get("command", ""))))
        elif kind == "result":
            out["has_result"] = True
            for k in ("subtype", "is_error", "terminal_reason", "stop_reason", "api_error_status", "num_turns",
                      "duration_ms", "duration_api_ms"):
                if ev.get(k) is not None:
                    out[k] = ev[k]
            out["errors"] = ev.get("errors") or []
            out["result_text"] = str(ev.get("result") or "")[:500]
            out["session_id"] = ev.get("session_id") or out["session_id"]
            # On --resume, modelUsage and total_cost_usd include the session's earlier invocations (measured,
            # docs/proof/m5-real-smoke/). model_usage_since_last_result is this invocation alone.
            out["model_usage"] = ev.get("modelUsage") or {}
            out["models"] = sorted(out["model_usage"])
            out["cumulative_tokens"] = _from_model_usage(out["model_usage"])
            out["cumulative_cost_usd"] = float(ev.get("total_cost_usd") or 0)
            since = ev.get("model_usage_since_last_result")
            out["usage_source"] = "since_last_result" if since is not None else "cumulative"
            out["tokens"] = _from_model_usage(since if since is not None else out["model_usage"])
            out["cost_usd"] = (sum(float(u.get("costUSD", 0)) for u in since.values()) if since is not None
                               else out["cumulative_cost_usd"])
            out["permission_denials"] = len(ev.get("permission_denials") or [])
    out["tool_counts"] = dict(tools)
    out["message_tokens"] = zero_tokens()
    for t in per_message.values():
        out["message_tokens"] = add_tokens(out["message_tokens"], t)
    if not out["has_result"]:
        # Killed before its result. Message usage undercounts output (it is reported at stream start) and
        # misses subagents, so this is a lower bound, marked by usage_source.
        out["tokens"] = dict(out["message_tokens"])
        out["usage_source"] = "messages_lower_bound"
    return out
