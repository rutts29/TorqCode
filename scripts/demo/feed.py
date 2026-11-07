#!/usr/bin/env python3
"""One line per tool call from a Claude Code stream-json session, for the demo.

usage: claude -p ... --output-format stream-json --verbose | feed.py NAME RAW_FILE

A filter over real data: the whole stream is written to RAW_FILE unchanged; the
terminal gets the agent's name, the time since the feed started, each tool call
with its main argument, what fleet's tools answered (their `next` sentence) and
how long each fleet call took, and the session's own result line.
"""
import json
import sys
import time

name, raw_path = sys.argv[1], sys.argv[2]
start = time.monotonic()
calls = {}  # tool_use id -> (tool name, started)
cwd = ""


def say(text):
    t = int(time.monotonic() - start)
    print(f"[{t // 60:02d}:{t % 60:02d}] {name:<5} {text}", flush=True)


def short(s, n=90):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 3] + "..."


def arg(tool, inp):
    if tool.startswith("mcp__fleet__"):
        if "paths" in inp:
            return " ".join(inp["paths"])
        return " ".join(f"{k}={v}" for k, v in inp.items() if k in ("job", "lease_id", "since"))
    path = inp.get("file_path") or inp.get("path") or ""
    if path:
        return path.removeprefix(cwd + "/") if cwd else path
    if tool == "Bash":
        return inp.get("description") or inp.get("command", "")
    return inp.get("pattern", "")


def text_of(content):
    if isinstance(content, str):
        return content
    return " ".join(c.get("text", "") for c in content if isinstance(c, dict))


with open(raw_path, "w") as raw:
    for line in sys.stdin:
        raw.write(line)
        raw.flush()
        try:
            m = json.loads(line)
        except ValueError:
            continue
        kind = m.get("type")
        if kind == "system" and m.get("subtype") == "init":
            cwd = m.get("cwd", "")
            fleet = [s["name"] + " " + s["status"] for s in m.get("mcp_servers", [])]
            say(f"session started: {m.get('model')}, {m.get('permissionMode')}, MCP: {', '.join(fleet)}")
        elif kind == "assistant":
            for c in m["message"]["content"]:
                if c.get("type") == "tool_use":
                    calls[c["id"]] = (c["name"], time.monotonic())
                    tool = c["name"].replace("mcp__fleet__", "fleet ")
                    say(short(f"{tool}  {arg(c['name'], c['input'])}"))
        elif kind == "user":
            for c in m["message"]["content"]:
                if not isinstance(c, dict) or c.get("type") != "tool_result":
                    continue
                tool, began = calls.get(c.get("tool_use_id"), ("?", time.monotonic()))
                took = time.monotonic() - began
                body = text_of(c.get("content", ""))
                if tool.startswith("mcp__fleet__"):
                    try:
                        said = json.loads(body).get("next", body)
                    except ValueError:
                        said = body
                    say(short(f"  <- {tool.removeprefix('mcp__fleet__')} ({took:.0f}s): {said}", 150))
                elif c.get("is_error"):
                    say(short(f"  <- {tool} refused: {body}", 150))
        elif kind == "result":
            say(
                f"finished: {m.get('subtype')}, {m.get('num_turns')} turns, "
                f"{(m.get('duration_ms') or 0) / 1000:.0f}s, ${m.get('total_cost_usd') or 0:.4f} at list price"
            )
