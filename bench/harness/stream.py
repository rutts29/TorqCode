"""Accounting from one `claude -p --output-format stream-json --verbose` log."""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

import pricing

TOKEN_CLASSES = ("input", "cache_write", "cache_read", "output")
WORKSPACE = "/workspace/"
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
# Paths of this repo as they appear in a shell command. Real agents read and edit mostly through Bash
# (`cat`, heredocs), which the Read and Edit tool counts never see, so this is what makes duplicated
# reads visible at all. Approximate: it cannot tell a read from a write or a mention.
DEFAULT_TOPS = ("rich", "tests", "docs", "benchmarks", "examples", "tools")


def bash_path_pattern(tops: tuple[str, ...] | list[str]) -> re.Pattern:
    """One workload's paths in a shell command, from the top-level directories of its trunk."""
    alternatives = "|".join(re.escape(t) for t in sorted(tops))
    return re.compile(rf"(?<![\w./-])(?:\./)?((?:{alternatives})/[\w./-]+\.\w+|[A-Z][A-Z_]+\.(?:md|rst|txt))")


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n\s*\2\b", re.S)
REDIRECT = re.compile(r"(?:^|[\s;&|(])\d?>>?\s*([^\s;&|<>()]+)")
SEGMENT = re.compile(r"[;&|\n]+")
PY_OPEN_WRITE = re.compile(r"open\(\s*(f?['\"]([^'\"]+)['\"]|[\w.\[\]]+)\s*,\s*(?:mode\s*=\s*)?f?['\"][^'\"]*[wax+]")
PY_WRITE_TEXT = re.compile(r"(?:Path\(\s*f?['\"]([^'\"]+)['\"]\s*\))?\.write_(?:text|bytes)\(")
PY_PROGRAM = re.compile(r"(?:^|[\s;&|(])(?:uv run (?:--no-sync )?)?python3?\b")


def bash_write_targets(command: str) -> list[str]:
    """Paths a shell command writes, as well as text can tell. Finds redirects (heredocs included), tee, sed -i,
    perl -i, cp, mv, rm, touch, git apply, patch, and open(..., "w") or write_text in inline Python. "<unknown>"
    means a write whose target the text does not name: a patch, or a path held in a Python variable."""
    bodies = [m.group(3) for m in HEREDOC.finditer(command)]
    shell = HEREDOC.sub("<<HEREDOC", command)
    targets = [t for t in REDIRECT.findall(shell) if not t.startswith("&")]
    for segment in SEGMENT.split(shell):
        words = segment.split()
        if not words:
            continue
        args = [w.strip("'\"") for w in words[1:] if not w.startswith("-") and w != "<<HEREDOC" and not re.match(r"\d?>", w)]
        if words[0] == "tee":
            targets += args
        elif words[0] in ("sed", "perl") and any(w.startswith("-") and "i" in w for w in words[1:]):
            targets += args[1:] or args
        elif words[0] in ("cp", "mv", "install") and len(args) >= 2:
            targets.append(args[-1])
        elif words[0] in ("rm", "touch"):
            targets += args
        elif words[:2] == ["git", "rm"]:
            targets += [a for a in args[1:]]
        elif words[:2] == ["git", "apply"] and "--check" not in words or words[0] == "patch":
            targets.append("<unknown>")
    if PY_PROGRAM.search(shell):
        for source in [*bodies, shell]:
            for m in PY_OPEN_WRITE.finditer(source):
                # open(p, "w"): the path is often a variable set a few lines up.
                held = re.search(rf"\b{re.escape(m.group(1))}\s*=\s*f?['\"]([^'\"]+)['\"]", source) if not m.group(2) else None
                targets.append(m.group(2) or (held.group(1) if held else "<unknown>"))
            for m in PY_WRITE_TEXT.finditer(source):
                targets.append(m.group(1) or "<unknown>")
    return targets


def _in_repo(target: str, tracked: set[str] | None, dirs: set[str]) -> bool:
    """Is this a tracked file, or a new file inside one of the repo's directories? A shell may have changed
    directory, so a relative path matches at any depth. Scratch files in /tmp or at the root do not count."""
    if target == "<unknown>":
        return True
    path = target[len(WORKSPACE):] if target.startswith(WORKSPACE) else target
    if path.startswith(("/", "$", "~")):
        return False
    path = path.removeprefix("./")
    if tracked is None:
        return True
    if path in tracked or any(f.endswith(f"/{path}") for f in tracked):
        return True
    return "/" in path and path.rsplit("/", 1)[0].split("/")[0] in dirs


def first_edit(name: str, tool_input: dict, tracked: set[str] | None, dirs: set[str]) -> dict | None:
    """The plan's "first edit": an Edit or Write call, or a Bash command that writes into the repo."""
    if name in EDIT_TOOLS:
        return {"tool": name, "target": _rel(str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")), "how": "tool"}
    if name == "Bash":
        command = str(tool_input.get("command", ""))
        hits = [t for t in bash_write_targets(command) if _in_repo(t, tracked, dirs)]
        if hits:
            return {"tool": "Bash", "target": hits[0], "how": "bash_text", "command": command[:200]}
    return None


def usage_by_model(model_usage: dict) -> dict[str, dict[str, int]]:
    """Token counts by the classes that have their own price. A write's price depends on its cache lifetime."""
    out = {}
    for model, u in model_usage.items():
        one_hour = int(u.get("cacheCreationEphemeral1hInputTokens", 0))
        five_min = int(u.get("cacheCreationEphemeral5mInputTokens", 0))
        total = int(u.get("cacheCreationInputTokens", 0))
        out[model] = {"input": int(u.get("inputTokens", 0)), "output": int(u.get("outputTokens", 0)),
                      "cache_read": int(u.get("cacheReadInputTokens", 0)), "cache_write_1h": one_hour,
                      "cache_write_5m": five_min + max(0, total - one_hour - five_min)}
    return out


def _message_priced(u: dict) -> dict[str, int]:
    split = u.get("cache_creation") or {}
    one_hour = int(split.get("ephemeral_1h_input_tokens", 0) or 0)
    total = int(u.get("cache_creation_input_tokens", 0) or 0)
    return {"input": int(u.get("input_tokens", 0) or 0), "output": int(u.get("output_tokens", 0) or 0),
            "cache_read": int(u.get("cache_read_input_tokens", 0) or 0), "cache_write_1h": one_hour,
            "cache_write_5m": max(0, total - one_hour)}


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


def parse_stream(path: Path, tracked: set[str] | None = None) -> dict:
    """Everything the run report needs from one invocation. A log with no result line (a kill, a
    timeout) still yields its token count from the per-message usage, with has_result=False.
    `tracked` is the repo's file list at the base commit, for the workload's paths and for finding the first edit."""
    tops = sorted({f.split("/")[0] for f in tracked if "/" in f}) if tracked else DEFAULT_TOPS
    dirs = set(tops)
    bash_path = bash_path_pattern(tops)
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
        "first_edit": None,
        "exploration_tokens": zero_tokens(),
        "usage_by_model": {},
    }
    tools: collections.Counter = collections.Counter()
    per_message: dict[str, dict[str, int]] = {}
    per_message_priced: dict[str, tuple[str, dict[str, int]]] = {}
    message_at_first_edit: str | None = None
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
                per_message_priced[key] = (msg.get("model") or "?", _message_priced(msg["usage"]))
            for block in msg.get("content") or []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name, tool_input = block.get("name", "?"), block.get("input") or {}
                tools[name] += 1
                if out["first_edit"] is None:
                    edit = first_edit(name, tool_input, tracked, dirs)
                    if edit:
                        out["first_edit"], message_at_first_edit = edit, key
                fp = tool_input.get("file_path") or tool_input.get("notebook_path")
                if name == "Read" and fp:
                    out["files_read"].append(_rel(fp))
                elif name in EDIT_TOOLS and fp:
                    out["files_edited"].append(_rel(fp))
                elif name == "Bash":
                    out["files_in_bash"].extend(bash_path.findall(str(tool_input.get("command", ""))))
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
            out["usage_by_model"] = usage_by_model(since if since is not None else out["model_usage"])
            out["permission_denials"] = len(ev.get("permission_denials") or [])
    out["tool_counts"] = dict(tools)
    out["message_priced"] = per_message_priced  # in memory only (id -> (model, priced usage)): apply_transcript reads it
    out["tokens_truncated"] = False
    out["cost_computed_usd"], out["unpriced_models"] = pricing.cost(out["usage_by_model"])
    out["message_tokens"] = zero_tokens()
    # Exploration: the messages before the one that holds the first edit, in stream order. Message usage
    # undercounts output (it is reported at stream start); the input classes are exact.
    exploring = True
    for key, t in per_message.items():
        out["message_tokens"] = add_tokens(out["message_tokens"], t)
        exploring = exploring and key != message_at_first_edit
        if exploring:
            out["exploration_tokens"] = add_tokens(out["exploration_tokens"], t)
    if not out["has_result"]:
        # Killed before its result. Message usage undercounts output (it is reported at stream start) and
        # misses subagents, so this is a lower bound, marked by usage_source.
        out["tokens"] = dict(out["message_tokens"])
        out["usage_source"] = "messages_lower_bound"
        out["tokens_truncated"] = True
        for model, priced in per_message_priced.values():
            into = out["usage_by_model"].setdefault(model, pricing.zero_usage())
            for c in pricing.CLASSES:
                into[c] += priced[c]
    return out


def transcript_messages(text: str) -> dict[str, tuple[str, dict[str, int]]]:
    """Per assistant message id, (model, priced usage) from the session transcript Claude Code keeps (~/.claude/projects/*/<session>.jsonl).
    The stream carries each message's usage as it was when the message *started*, so output is a snapshot of a few tokens;
    the transcript's records are written after the message ends. A message appears once per content block, so the record
    with the largest output count is the last one the API returned."""
    best: dict[str, tuple[str, dict[str, int]]] = {}
    for raw in text.splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        msg = ev.get("message") if ev.get("type") == "assistant" else None
        if not isinstance(msg, dict) or not msg.get("id") or not msg.get("usage"):
            continue
        priced = _message_priced(msg["usage"])
        if msg["id"] not in best or priced["output"] >= best[msg["id"]][1]["output"]:
            best[msg["id"]] = (msg.get("model") or "?", priced)
    return best


def apply_transcript(inv: dict, transcript: dict[str, tuple[str, dict[str, int]]]) -> None:
    """A session killed before its result line (the stream's lower bound undercounts output about tenfold, review D11): take each
    message's tokens from the last usage record the API returned, as the transcript has it, falling back to the stream's own
    snapshot for a message the transcript does not hold. `tokens_truncated` stays true when the kill came mid-turn: the
    stream's last message has no transcript record, or there is no transcript, so its output is a snapshot."""
    ids = list(inv.get("message_priced") or {})
    if inv["has_result"]:
        return
    found = [i for i in ids if i in transcript]
    if not found:
        inv["tokens_truncated"] = True
        return
    usage: dict[str, dict[str, int]] = {}
    tokens = zero_tokens()
    for i in ids:
        model, priced = transcript.get(i) or inv["message_priced"][i]
        into = usage.setdefault(model, pricing.zero_usage())
        for c in pricing.CLASSES:
            into[c] += priced[c]
        tokens = add_tokens(tokens, {"input": priced["input"], "output": priced["output"], "cache_read": priced["cache_read"],
                                     "cache_write": priced["cache_write_1h"] + priced["cache_write_5m"]})
    inv["tokens"], inv["usage_by_model"], inv["usage_source"] = tokens, usage, "transcript_last_usage"
    inv["cost_computed_usd"], inv["unpriced_models"] = pricing.cost(usage)
    inv["tokens_truncated"] = ids[-1] not in transcript
