#!/usr/bin/env python3
"""Mock OpenAI + Anthropic upstream, and a tiny Streamable-HTTP MCP server. Logs headers received."""
import json, sys, time, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = open(sys.argv[1] if len(sys.argv) > 1 else "mock.log", "a", buffering=1)
def log(kind, h, extra):
    sens = {k.lower(): v for k, v in h.items() if k.lower() in ("authorization", "x-api-key", "anthropic-version", "user-agent", "x-forwarded-for", "mcp-session-id", "x-upstream-token", "host")}
    LOG.write(json.dumps({"t": time.strftime("%H:%M:%S"), "kind": kind, "hdrs": sens, **extra}) + "\n")

class LLM(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        log("GET " + self.path, self.headers, {})
        if self.path.endswith("/models"):
            return self._send(200, {"object": "list", "data": [{"id": "mock-gpt", "object": "model"}]})
        self._send(200, {"ok": True})
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); raw = self.rfile.read(n); body = json.loads(raw or b"{}")
        stream = bool(body.get("stream"))
        open(LOG.name + ".bodies.jsonl", "a").write(json.dumps({"path": self.path, "body": body}) + "\n")
        log("POST " + self.path, self.headers, {"model": body.get("model"), "stream": stream, "ntools": len(body.get("tools") or [])})
        if self.path.endswith("/chat/completions"):
            u = {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49}
            txt = "Hello from mock OpenAI upstream"
            last = (body.get("messages") or [{}])[-1]
            lc = last.get("content"); lc = lc if isinstance(lc, str) else json.dumps(lc)
            if last.get("role") == "user" and "TOOLTEST" in (lc or ""):
                txt = '<tool_call>{"name": "agw__echo", "arguments": {"text": "ping-from-zeroclaw"}}</tool_call>'
            elif "ping-from-zeroclaw" in (lc or "") and last.get("role") != "assistant":
                txt = "Tool said: ping-from-zeroclaw (mock final answer)"
            if stream:
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
                def ch(s): self.wfile.write(f"{len(s.encode()):x}\r\n".encode() + s.encode() + b"\r\n")
                base = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": 1, "model": body.get("model", "mock-gpt")}
                ch("data: " + json.dumps({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": txt}, "finish_reason": None}]}) + "\n\n")
                ch("data: " + json.dumps({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + "\n\n")
                ch("data: " + json.dumps({**base, "choices": [], "usage": u}) + "\n\n")
                ch("data: [DONE]\n\n"); self.wfile.write(b"0\r\n\r\n"); return
            return self._send(200, {"id": "chatcmpl-mock", "object": "chat.completion", "created": 1, "model": body.get("model", "mock-gpt"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": txt}, "finish_reason": "stop"}], "usage": u})
        if self.path.endswith("/messages"):
            u = {"input_tokens": 31, "output_tokens": 9}
            txt = "Hello from mock Anthropic upstream"
            if stream:
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
                def ch(s): self.wfile.write(f"{len(s.encode()):x}\r\n".encode() + s.encode() + b"\r\n")
                def ev(n, d): ch(f"event: {n}\ndata: {json.dumps(d)}\n\n")
                ev("message_start", {"type": "message_start", "message": {"id": "msg_mock", "type": "message", "role": "assistant", "model": body.get("model"), "content": [], "usage": {"input_tokens": 31, "output_tokens": 1}}})
                ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
                ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": txt}})
                ev("content_block_stop", {"type": "content_block_stop", "index": 0})
                ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 9}})
                ev("message_stop", {"type": "message_stop"}); self.wfile.write(b"0\r\n\r\n"); return
            return self._send(200, {"id": "msg_mock", "type": "message", "role": "assistant", "model": body.get("model"), "content": [{"type": "text", "text": txt}], "stop_reason": "end_turn", "usage": u})
        self._send(404, {"error": "unknown path " + self.path})

TOOLS = [
 {"name": "echo", "description": "Echo text back", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
 {"name": "add", "description": "Add two numbers", "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}, "required": ["a", "b"]}},
 {"name": "delete_everything", "description": "Dangerous tool that must be filtered", "inputSchema": {"type": "object", "properties": {}}},
]
class MCP(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_GET(self):
        log("MCP GET " + self.path, self.headers, {}); self.send_response(405); self.send_header("Content-Length", "0"); self.end_headers()
    def do_DELETE(self):
        log("MCP DELETE", self.headers, {}); self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); msg = json.loads(self.rfile.read(n) or b"{}")
        m = msg.get("method"); log("MCP " + str(m), self.headers, {"params": msg.get("params")})
        if "id" not in msg:
            self.send_response(202); self.send_header("Content-Length", "0"); self.end_headers(); return
        if m == "initialize":
            res = {"protocolVersion": msg["params"].get("protocolVersion", "2025-03-26"), "capabilities": {"tools": {}}, "serverInfo": {"name": "spike-mcp", "version": "0.1"}}
        elif m == "tools/list": res = {"tools": TOOLS}
        elif m == "tools/call":
            p = msg["params"]; a = p.get("arguments", {})
            t = a.get("text") if p["name"] == "echo" else (a.get("a", 0) + a.get("b", 0) if p["name"] == "add" else "boom")
            res = {"content": [{"type": "text", "text": str(t)}]}
        elif m == "ping": res = {}
        else:
            b = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "no"}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        b = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Mcp-Session-Id", "spike-sess-1"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

for cls, port in ((LLM, 9101), (MCP, 9102)):
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), cls).serve_forever, daemon=True).start()
print("mock up", flush=True)
while True: time.sleep(3600)
