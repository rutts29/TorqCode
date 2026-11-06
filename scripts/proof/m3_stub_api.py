#!/usr/bin/env python3
"""A local stand-in for the Messages API, for zero-token proof steps: the real
Claude Code CLI runs against it with its model turns scripted, so its hook, MCP
and permission plumbing are exercised for free and the requests show exactly
what a model would see.

usage: m3_stub_api.py PORT SCRIPT.json REQUESTS.jsonl
SCRIPT is a list of assistant turns, each a list of content blocks. A request
with no tools (a side request such as a title) gets a text reply and does not
use up a turn. Every request body goes to REQUESTS.
"""
import http.server
import json
import sys
import threading

port, script_path, requests_path = int(sys.argv[1]), sys.argv[2], sys.argv[3]
script = json.load(open(script_path))
requests = open(requests_path, "a")
lock = threading.Lock()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, code, body):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200, b"{}")

    do_HEAD = do_GET

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if "count_tokens" in self.path:
            self.reply(200, b'{"input_tokens":10}')
            return
        with lock:
            requests.write(json.dumps({"path": self.path, "body": body}) + "\n")
            requests.flush()
            turn = script.pop(0) if script and body.get("tools") else [{"type": "text", "text": "done"}]
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def event(name, data):
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        usage = {"input_tokens": 1, "output_tokens": 1}
        event("message_start", {"type": "message_start", "message": {
            "id": "msg_stub", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": usage}})
        for i, block in enumerate(turn):
            if block["type"] == "text":
                start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": block["text"]}
            else:
                start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
                delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
            event("content_block_start", {"type": "content_block_start", "index": i, "content_block": start})
            event("content_block_delta", {"type": "content_block_delta", "index": i, "delta": delta})
            event("content_block_stop", {"type": "content_block_stop", "index": i})
        stop = "tool_use" if any(b["type"] == "tool_use" for b in turn) else "end_turn"
        event("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}})
        event("message_stop", {"type": "message_stop"})
        self.close_connection = True


http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
