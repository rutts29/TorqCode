#!/usr/bin/env python3
"""Read Claude Code stream-json logs for the milestone 3 proof.

  m3_logs.py stamp LOG           copy stdin to LOG, and each line's arrival time to LOG.times
  m3_logs.py calls LOG           the tool calls in order, as JSON: name, input, ok, text, seconds
  m3_logs.py init LOG            the session's system/init event
  m3_logs.py totals LOG          one line of JSON: turns, tokens, cost, from the result event
  m3_logs.py wire REQUESTS       what the last API request carried: fleet tools, deferred tools, sizes
  m3_logs.py seen REQUESTS       every tool_result the model was sent, as JSON
"""
import json
import sys
import time


def lines(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def stamp(log):
    with open(log, "w") as out, open(log + ".times", "w") as times:
        for line in sys.stdin:
            out.write(line)
            out.flush()
            times.write(f"{time.time():.3f}\n")
            times.flush()


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict))


def calls(log):
    try:
        with open(log + ".times") as f:
            times = [float(x) for x in f]
    except FileNotFoundError:
        times = []
    out, open_calls = [], {}
    for i, m in enumerate(lines(log)):
        at = times[i] if i < len(times) else 0
        if m.get("type") == "assistant":
            for b in m["message"]["content"]:
                if b.get("type") == "tool_use":
                    call = {"name": b["name"], "input": b["input"], "ok": None, "text": None, "seconds": None}
                    open_calls[b["id"]] = (call, at)
                    out.append(call)
        elif m.get("type") == "user" and isinstance(m["message"]["content"], list):
            for b in m["message"]["content"]:
                if b.get("type") == "tool_result" and b["tool_use_id"] in open_calls:
                    call, began = open_calls[b["tool_use_id"]]
                    call["ok"], call["text"] = not b.get("is_error", False), text_of(b.get("content"))
                    call["seconds"] = round(at - began, 1)
    return out


def totals(log):
    res = [m for m in lines(log) if m.get("type") == "result"]
    if not res:
        return {"result": None}
    r = res[-1]
    u = r.get("usage", {})
    return {"subtype": r.get("subtype"), "terminal_reason": r.get("terminal_reason"), "turns": r.get("num_turns"),
            "seconds": round(r.get("duration_ms", 0) / 1000), "input": u.get("input_tokens"), "output": u.get("output_tokens"),
            "cache_read": u.get("cache_read_input_tokens"), "cache_write": u.get("cache_creation_input_tokens"),
            "cost_usd": round(r.get("total_cost_usd", 0), 4), "result": r.get("result")}


def wire(path):
    body = lines(path)[-1]["body"]
    fleet = [t for t in body["tools"] if t["name"].startswith("mcp__fleet__")]
    return {"fleet_tools": sorted(t["name"].removeprefix("mcp__fleet__") for t in fleet),
            "deferred": [t["name"] for t in body["tools"] if t.get("defer_loading")],
            "fleet_tools_chars": len(json.dumps(fleet)), "all_tools_chars": len(json.dumps(body["tools"])),
            "first_message": json.dumps(body["messages"][0])}


def seen(path):
    out = []
    for m in lines(path)[-1]["body"]["messages"]:
        if isinstance(m["content"], list):
            for b in m["content"]:
                if b.get("type") == "tool_result":
                    out.append({"id": b["tool_use_id"], "is_error": b.get("is_error", False), "text": text_of(b.get("content"))})
    return out


cmd, arg = sys.argv[1], sys.argv[2]
if cmd == "stamp":
    stamp(arg)
elif cmd == "init":
    print(json.dumps(next(m for m in lines(arg) if m.get("subtype") == "init")))
else:
    print(json.dumps({"calls": calls, "totals": totals, "wire": wire, "seen": seen}[cmd](arg)))
