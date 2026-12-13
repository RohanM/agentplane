#!/usr/bin/env python3
"""Mock Telegram Bot API on 127.0.0.1:9103. Valid token is $MOCK_TG_TOKEN (default 123456:REAL-FAKE-TOKEN).
Logs every request path (token shown as received) to argv[1]. POST /_inject {json update} queues an update."""
import json, os, sys, time, threading, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
TOKEN = os.environ.get("MOCK_TG_TOKEN", "123456:REAL-FAKE-TOKEN")
LOG = open(sys.argv[1] if len(sys.argv) > 1 else "tg.log", "a", buffering=1)
Q, CV, UID = [], threading.Condition(), [1000]
def mkupd(msg):
    UID[0] += 1
    return {"update_id": UID[0], "message": {"message_id": UID[0], "date": int(time.time()),
            "chat": {"id": 111111111, "type": "private", "first_name": "Tester"},
            "from": {"id": 111111111, "is_bot": False, "first_name": "Tester", "username": "tester"}, **msg}}
INIT = os.environ.get("MOCK_TG_INIT", "text,photo").split(",")
if "text" in INIT: Q.append(mkupd({"text": "hello from fake user"}))
if "bind" in INIT: Q.append(mkupd({"text": "/bind 123456"}))
if "photo" in INIT: Q.append(mkupd({"photo": [{"file_id": "FILEID1", "file_unique_id": "u1", "width": 10, "height": 10, "file_size": 11}], "caption": "a picture"}))
if "doc" in INIT: Q.append(mkupd({"document": {"file_id": "FILEID2", "file_unique_id": "u2", "file_name": "notes.txt", "mime_type": "text/plain", "file_size": 11}, "caption": "a doc"}))
if "voice" in INIT: Q.append(mkupd({"voice": {"file_id": "FILEID3", "file_unique_id": "u3", "duration": 2, "mime_type": "audio/ogg", "file_size": 11}}))
def log(h, code, extra=""):
    LOG.write(json.dumps({"t": time.strftime("%H:%M:%S"), "method": h.command, "path": h.path, "status": code, "ua": h.headers.get("User-Agent"), "host": h.headers.get("Host"), "extra": extra}) + "\n")
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def send(self, code, obj, ctype="application/json"):
        b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n = int(self.headers.get("Content-Length", 0)); raw = self.rfile.read(n) if n else b""
        try: return json.loads(raw) if raw else {}
        except Exception:
            return {k: v[0] for k, v in parse_qs(raw.decode(errors="ignore")).items()}
    def handle_any(self):
        u = urlparse(self.path); b = self.body() if self.command == "POST" else {}
        q = {k: v[0] for k, v in parse_qs(u.query).items()}; b = {**q, **(b if isinstance(b, dict) else {})}
        if u.path == "/_inject":
            with CV: Q.append(mkupd(b)); CV.notify_all()
            log(self, 200); return self.send(200, {"ok": True})
        m = re.match(r"^/file/bot([^/]+)/(.+)$", u.path)
        if m:
            if m.group(1) != TOKEN: log(self, 404, "badtoken"); return self.send(404, {"ok": False, "error_code": 404, "description": "Not Found"})
            log(self, 200, "filedl"); return self.send(200, b"FAKEFILEDATA", "application/octet-stream")
        m = re.match(r"^/bot([^/]+)/([A-Za-z]+)$", u.path)
        if not m: log(self, 404, "nomatch"); return self.send(404, {"ok": False, "error_code": 404, "description": "Not Found"})
        tok, meth = m.groups()
        if tok != TOKEN: log(self, 401, "badtoken"); return self.send(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
        res = True
        if meth == "getMe": res = {"id": 123456, "is_bot": True, "first_name": "MockBot", "username": "mock_bot", "can_join_groups": True}
        elif meth == "getUpdates":
            off, to = int(b.get("offset", 0) or 0), min(int(b.get("timeout", 0) or 0), 30)
            end = time.time() + to
            with CV:
                while True:
                    res = [x for x in Q if x["update_id"] >= off]
                    if res or time.time() >= end: break
                    CV.wait(timeout=max(0.05, min(1, end - time.time())))
            log(self, 200, f"getUpdates off={off} timeout={to} n={len(res)}"); return self.send(200, {"ok": True, "result": res})
        elif meth == "getFile": res = {"file_id": b.get("file_id"), "file_unique_id": "u", "file_size": 12, "file_path": "photos/file_1.jpg"}
        elif meth in ("sendMessage", "editMessageText"): res = {"message_id": 5000, "date": int(time.time()), "chat": {"id": int(b.get("chat_id", 0) or 0), "type": "private"}, "text": b.get("text", "")}
        log(self, 200, (meth + " " + json.dumps(b)[:200]) if meth != "getUpdates" else ""); self.send(200, {"ok": True, "result": res})
    do_GET = do_POST = handle_any
ThreadingHTTPServer.daemon_threads = True
srv = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("MOCK_TG_PORT", "9103"))), H)
if os.environ.get("MOCK_TG_TLS"):  # "cert.pem,key.pem" -> serve HTTPS (self-signed) to emulate api.telegram.org
    import ssl; c, k = os.environ["MOCK_TG_TLS"].split(","); ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(c, k); srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
srv.serve_forever()
