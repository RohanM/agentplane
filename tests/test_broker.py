"""bin/broker.py (ADR 0032): the MCP tools against a stub agentctl, run jobs, refusals, identity from the gateway's
header alone, argv never through a shell. The broker runs in this process, on 127.0.0.1; no root, docker or network."""
import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from support import REPO, data_mkdtemp

# A stand-in for `sudo -n -u agentplane agentctl`. Its first argument is its state directory (the test's prefix
# adds it); the rest is what agentctl would get. It records each call, with its stdin and its parent's pid, and
# answers from responses.json, keyed by subcommand: stdout, stdout_file, stderr, rc, and wait_for (a file the
# test creates to let the call finish).
STUB = r'''#!/usr/bin/env python3
import hashlib, json, os, sys, time
state, argv = sys.argv[1], sys.argv[2:]
data = sys.stdin.buffer.read()
with open(os.path.join(state, "calls", f"{time.time_ns()}-{os.getpid()}.json"), "w") as f:
    json.dump({"argv": argv, "stdin": data.decode("utf-8", "replace") if len(data) < 65536 else None,
               "stdin_sha256": hashlib.sha256(data).hexdigest(), "parent": os.getppid()}, f)
with open(os.path.join(state, "responses.json")) as f:
    r = json.load(f).get(argv[2] if len(argv) > 2 else "", {})
if "wait_for" in r:
    for _ in range(600):
        if os.path.exists(os.path.join(state, r["wait_for"])):
            break
        time.sleep(0.05)
if "stdout_file" in r:
    with open(os.path.join(state, r["stdout_file"]), "rb") as f:
        sys.stdout.buffer.write(f.read())
sys.stdout.write(r.get("stdout", ""))
sys.stderr.write(r.get("stderr", ""))
sys.exit(r.get("rc", 0))
'''
REFUSED = "agentctl: refused: alice may not destroy bob (not owned, no control grant)\n"


def load_broker():
    """A fresh bin/broker.py module, so no test sees another's state."""
    spec = importlib.util.spec_from_file_location("broker", REPO / "bin" / "broker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BrokerCase(unittest.TestCase):
    def setUp(self):
        self.bin = Path(tempfile.mkdtemp(prefix="ap-broker-"))      # the stub is run from here
        self.data = data_mkdtemp("ap-broker-data-")
        self.addCleanup(shutil.rmtree, self.bin, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        (self.data / "calls").mkdir()
        self.respond({})
        stub = self.bin / "agentctl"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.prefix = (str(stub), str(self.data))
        self.logs = []
        self.mod = load_broker()
        self.start()

    def start(self):
        """A broker (again, as after a restart) on the same database, served on a free port."""
        self.broker = self.mod.Broker(str(self.data / "broker.db"), agentctl=self.prefix,
                                      log=lambda **f: self.logs.append(f))
        server = self.mod.Server(("127.0.0.1", 0), self.broker)
        self.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def respond(self, responses):
        (self.data / "responses.json").write_text(json.dumps(responses))

    def release(self, name="release"):
        (self.data / name).touch()

    def calls(self, sub=None):
        out = [json.loads(p.read_text()) for p in sorted((self.data / "calls").glob("*.json"))]
        return [c for c in out if sub is None or c["argv"][2:3] == [sub]]

    def post(self, body, headers=(("x-agentplane-agent", "alice"),), path="/mcp", method="POST", length=None):
        """(status, body) of one HTTP request; headers may repeat a name. length: the Content-Length to claim."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            conn.putrequest(method, path)
            for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(data) if length is None else length)), *headers):
                conn.putheader(k, v)
            conn.endheaders()
            conn.send(data)
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def rpc(self, method, params=None, caller="alice"):
        status, data = self.post({"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}},
                                 headers=(("x-agentplane-agent", caller),))
        self.assertEqual(status, 200, data)
        msg = json.loads(data)
        self.assertEqual((msg["jsonrpc"], msg["id"]), ("2.0", 7))
        return msg

    def tool(self, name, args=None, caller="alice"):
        """(isError, text) of tools/call."""
        r = self.rpc("tools/call", {"name": name, "arguments": {} if args is None else args}, caller)["result"]
        self.assertEqual([c["type"] for c in r["content"]], ["text"])
        return r["isError"], r["content"][0]["text"]

    def result(self, job, caller="alice", until=None):
        """result(job) as a dict, polled until its state isn't `until`."""
        for _ in range(200):
            err, out = self.tool("result", {"job": job}, caller)
            r = json.loads(out)
            if r["state"] != until:
                return err, r
            time.sleep(0.05)
        self.fail(f"job {job} stayed {until}")

    def start_job(self, args, caller="alice"):
        err, out = self.tool("run", args, caller)
        self.assertFalse(err, out)
        r = json.loads(out)
        self.assertEqual((r["agent"], r["state"]), (args["agent"], "running"))
        return r["job"]

    def exercise(self):
        """Every tool, every argument form; returns the job id."""
        self.respond({"bundle-out": {"stdout": "b"}})
        self.tool("spawn", {"profile": "pi-dev", "suffix": "impl"})
        self.tool("status")
        self.tool("destroy", {"agent": "alice-impl"})
        self.tool("notify", {"message": "hello"})
        self.tool("send-in", {"agent": "alice-impl", "repo": "proj"})
        self.tool("fetch-out", {"agent": "alice-impl", "repo": "proj"})
        jobs = [self.start_job(a) for a in ({"agent": "a1", "input": "x"}, {"agent": "a2", "input": "x", "json": True},
                                            {"agent": "a3", "input": "x", "repo": "proj"},
                                            {"agent": "a4", "input": "x", "json": False, "repo": "proj"})]
        for j in jobs:
            self.result(j, until="running")
        return jobs[0]


class Protocol(BrokerCase):
    def test_initialize_and_tools_list(self):
        r = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "0"}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["capabilities"])
        r = self.rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertEqual(self.rpc("ping")["result"], {})
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["spawn", "run", "result", "status", "destroy", "send-in", "fetch-out", "notify"])
        for t in tools:
            s = t["inputSchema"]
            self.assertEqual((s["type"], s["additionalProperties"]), ("object", False), t["name"])
            self.assertLessEqual(set(s["required"]), set(s["properties"]), t["name"])
        run = next(t for t in tools if t["name"] == "run")["inputSchema"]
        self.assertEqual(sorted(run["required"]), ["agent", "input"])
        self.assertEqual(self.calls(), [])

    def test_notification_is_accepted_without_a_body(self):
        status, data = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, data), (202, b""))

    def test_http_and_json_rpc_errors(self):
        self.assertEqual(self.post(b"", method="GET")[0], 405)
        self.assertEqual(self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, path="/other")[0], 404)
        self.assertEqual(self.post(b"", length=self.mod.MAX_BODY + 1)[0], 413)     # refused before it's read
        for body, code in ((b"{not json", -32700), ([{"jsonrpc": "2.0", "id": 1, "method": "ping"}], -32600),
                           ({"jsonrpc": "2.0", "id": 1, "method": "resources/list"}, -32601),
                           ({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "kill-all"}},
                            -32602)):
            with self.subTest(body=body):
                status, data = self.post(body)
                self.assertEqual((status, json.loads(data)["error"]["code"]), (200, code))
        self.assertEqual(self.calls(), [])


class Identity(BrokerCase):
    def test_a_missing_or_invalid_identity_is_refused(self):
        for headers in ((), (("x-agentplane-agent", ""),), (("x-agentplane-agent", "Alice"),),
                        (("x-agentplane-agent", "a b"),), (("x-agentplane-agent", "-x"),),
                        (("x-agentplane-agent", "bob;id"),), (("x-agentplane-agent", "a" * 32),),
                        (("x-agentplane-agent", "operator"),),
                        (("x-agentplane-agent", "alice"), ("X-Agentplane-Agent", "bob"))):
            with self.subTest(headers=headers):
                status, _ = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": "status", "arguments": {}}}, headers=headers)
                self.assertEqual(status, 403)
        self.assertEqual(self.calls(), [])
        self.assertTrue(all(r["event"] == "refused" for r in self.logs), self.logs)

    def test_the_caller_is_the_header_and_nothing_else(self):
        self.rpc("tools/call", {"name": "status", "arguments": {}, "_meta": {"agent": "bob", "caller": "bob"}})
        err, out = self.tool("status", {"as": "bob"})
        self.assertTrue(err)
        self.assertIn("unknown arguments: as", out)
        self.tool("status", caller="bob")
        self.assertEqual([c["argv"][:2] for c in self.calls()], [["--as", "alice"], ["--as", "bob"]])


class Tools(BrokerCase):
    def test_spawn_returns_the_new_name(self):
        self.respond({"spawn": {"stdout": "alice-impl\n"}})
        self.assertEqual(self.tool("spawn", {"profile": "pi-dev", "suffix": "impl"}), (False, "alice-impl"))
        self.assertEqual(self.tool("spawn", {"profile": "pi-dev", "suffix": "2nd"}), (False, "alice-impl"))
        c = self.calls()
        self.assertEqual([x["argv"] for x in c], [["--as", "alice", "spawn", "pi-dev", "impl"],
                                                  ["--as", "alice", "spawn", "pi-dev", "2nd"]])
        self.assertEqual(c[0]["stdin"], "")

    def test_status_destroy_and_notify(self):
        status = {"schema": 1, "agents": [{"name": "alice", "owner": "operator"}]}
        self.respond({"status": {"stdout": json.dumps(status) + "\n"},
                      "destroy": {"stdout": "agentctl: destroyed alice-impl\n"}, "notify": {}})
        err, out = self.tool("status")
        self.assertEqual((err, json.loads(out)), (False, status))
        self.assertEqual(self.tool("destroy", {"agent": "alice-impl"}), (False, "agentctl: destroyed alice-impl"))
        message = "done: 3 tests failed\n`rm -rf /` $(id) ünïcode"
        self.assertEqual(self.tool("notify", {"message": message}), (False, "ok"))
        self.assertEqual([c["argv"] for c in self.calls()], [["--as", "alice", "status", "--json"],
                                                             ["--as", "alice", "destroy", "alice-impl"],
                                                             ["--as", "alice", "notify"]])
        self.assertEqual(self.calls("notify")[0]["stdin"], message)

    def test_refusals_and_failures_are_tool_errors(self):
        self.respond({"destroy": {"rc": 3, "stderr": REFUSED},
                      "spawn": {"rc": 1, "stderr": "agentctl: building agentplane/pi failed\n"}})
        self.assertEqual(self.tool("destroy", {"agent": "bob"}), (True, REFUSED.strip()))
        self.assertEqual(self.tool("spawn", {"profile": "pi-dev", "suffix": "x"}),
                         (True, "agentctl: building agentplane/pi failed"))
        self.assertEqual([r["outcome"] for r in self.logs], ["refused", "error"])

    def test_invalid_arguments_never_reach_agentctl(self):
        for name, args in (("spawn", {"profile": "Pi-Dev", "suffix": "x"}), ("spawn", {"profile": "pi", "suffix": "-x"}),
                           ("spawn", {"profile": "pi", "suffix": "a b"}), ("spawn", {"profile": "pi"}),
                           ("destroy", {"agent": "x;rm -rf /"}), ("destroy", {"agent": "--keep-workspace"}),
                           ("destroy", {"agent": 7}), ("destroy", {}), ("destroy", {"agent": "x", "y": 1}),
                           ("destroy", {"agent": "x\n"}), ("destroy", []),
                           ("run", {"agent": "x", "input": "a" * (self.mod.MAX_INPUT + 1)}),
                           ("run", {"agent": "x", "input": "go", "json": "yes"}),
                           ("run", {"agent": "x", "input": "go", "repo": "../etc"}),
                           ("send-in", {"agent": "x", "repo": "a/b"}), ("result", {"job": "../../x"}),
                           ("notify", {"message": None})):
            with self.subTest(name=name, args=args):
                err, out = self.tool(name, args)
                self.assertTrue(err, out)
        self.assertEqual(self.calls(), [])
        self.assertEqual({r["outcome"] for r in self.logs}, {"invalid"})

    def test_send_in_pipes_the_bundle_between_two_agentctl_calls(self):
        bundle = os.urandom(3 << 20)
        (self.data / "bundle").write_bytes(bundle)
        self.respond({"bundle-out": {"stdout_file": "bundle"},
                      "bundle-in": {"stdout": "cloned into /workspace/proj, on main\n"}})
        self.assertEqual(self.tool("send-in", {"agent": "alice-impl", "repo": "proj"}),
                         (False, "cloned into /workspace/proj, on main"))
        out, = self.calls("bundle-out")
        into, = self.calls("bundle-in")
        self.assertEqual(out["argv"], ["--as", "alice", "bundle-out", "alice", "proj"])
        self.assertEqual(into["argv"], ["--as", "alice", "bundle-in", "alice-impl", "proj"])
        self.assertEqual(into["stdin_sha256"], hashlib.sha256(bundle).hexdigest())

    def test_fetch_out_pipes_the_bundle_back_to_the_caller(self):
        (self.data / "bundle").write_bytes(b"a bundle")
        self.respond({"bundle-out": {"stdout_file": "bundle"}, "bundle-in": {"stdout": "updated /workspace/proj\n"}})
        self.assertEqual(self.tool("fetch-out", {"agent": "alice-impl", "repo": "proj"}),
                         (False, "updated /workspace/proj"))
        self.assertEqual(self.calls("bundle-out")[0]["argv"], ["--as", "alice", "bundle-out", "alice-impl", "proj"])
        into, = self.calls("bundle-in")
        self.assertEqual(into["argv"], ["--as", "alice", "bundle-in", "alice", "proj"])
        self.assertEqual(into["stdin"], "a bundle")

    def test_a_refused_bundle_out_is_the_error_reported(self):
        self.respond({"bundle-out": {"rc": 3, "stderr": "agentctl: refused: alice doesn't control bob\n"},
                      "bundle-in": {"rc": 1, "stderr": "empty bundle on stdin\n"}})
        self.assertEqual(self.tool("fetch-out", {"agent": "bob", "repo": "proj"}),
                         (True, "agentctl: refused: alice doesn't control bob"))

    def test_a_refused_bundle_in_is_the_error_reported(self):
        # bundle-in refuses before it reads, so bundle-out fails too, writing to a closed pipe.
        self.respond({"bundle-out": {"rc": 1, "stderr": "error: write failed: Broken pipe\n"},
                      "bundle-in": {"rc": 3, "stderr": "agentctl: refused: alice doesn't control bob\n"}})
        self.assertEqual(self.tool("send-in", {"agent": "bob", "repo": "proj"}),
                         (True, "agentctl: refused: alice doesn't control bob"))
        self.assertEqual(self.logs[-1]["outcome"], "refused")

    def test_send_in_keeps_only_the_end_of_long_output(self):
        (self.data / "out").write_bytes(b"x" * (4 << 20) + b"the end\n")
        self.respond({"bundle-out": {"stdout": "b", "stderr": "e" * (4 << 20)}, "bundle-in": {"stdout_file": "out"}})
        err, out = self.tool("send-in", {"agent": "alice-impl", "repo": "proj"})
        self.assertFalse(err)
        self.assertLessEqual(len(out), self.mod.MAX_OUTPUT)
        self.assertTrue(out.endswith("the end"))
        self.respond({"bundle-out": {"rc": 1, "stderr": "e" * (4 << 20) + "the end\n"}, "bundle-in": {"rc": 1}})
        err, out = self.tool("send-in", {"agent": "alice-impl", "repo": "proj"})
        self.assertTrue(err)
        self.assertLessEqual(len(out), self.mod.MAX_STDERR)
        self.assertTrue(out.endswith("the end"))

    def test_the_broker_writes_no_temporary_files(self):
        # The unit's PrivateTmp is a second line: child output, however long, never reaches the disk.
        tempfile.tempdir = str(self.data / "no-such-directory")
        self.addCleanup(setattr, tempfile, "tempdir", None)
        self.respond({"bundle-out": {"stdout": "b", "stderr": "warning\n"}, "bundle-in": {"stdout": "updated\n"},
                      "run": {"stdout": "the answer\n", "stderr": "e" * (1 << 20) + "the end\n"}})
        self.assertEqual(self.tool("send-in", {"agent": "alice-impl", "repo": "proj"}), (False, "updated"))
        _, r = self.result(self.start_job({"agent": "alice-impl", "input": "go"}), until="running")
        self.assertEqual((r["state"], r["output"]), ("done", "the answer\n"))
        self.assertLessEqual(len(r["stderr"]), self.mod.MAX_STDERR)
        self.assertTrue(r["stderr"].endswith("the end"))


class Jobs(BrokerCase):
    def test_run_returns_a_job_and_result_gives_its_outcome(self):
        self.respond({"run": {"wait_for": "release", "stdout": "the answer\n"}})
        task = "fix it: $(touch PWNED); rm -rf ~ `id` 'quoted' \"double\"\n"
        job = self.start_job({"agent": "alice-impl", "input": task, "repo": "proj", "json": True})
        err, r = self.result(job)
        self.assertEqual((err, r["state"]), (False, "running"))
        err, out = self.tool("run", {"agent": "alice-impl", "input": "again"})
        self.assertTrue(err)
        self.assertIn("a running job on alice-impl", out)
        other = self.start_job({"agent": "alice-review", "input": "review"})
        self.release()
        for j in (job, other):
            err, r = self.result(j, until="running")
            self.assertEqual((err, r["state"], r["exit_code"], r["output"], r["output_truncated"]),
                             (False, "done", 0, "the answer\n", False))
        runs = self.calls("run")
        self.assertEqual(sorted(c["argv"] for c in runs),
                         [["--as", "alice", "run", "alice-impl", "--json", "--in", "proj"],
                          ["--as", "alice", "run", "alice-review"]])
        self.assertEqual(next(c for c in runs if "alice-impl" in c["argv"])["stdin"], task)
        self.start_job({"agent": "alice-impl", "input": "a new task"})      # the agent is free again

    def test_a_refused_caller_cant_hold_another_callers_run(self):
        self.respond({"run": {"wait_for": "release", "rc": 3, "stderr": "agentctl: refused: bob may not run alice-impl\n"}})
        refused = self.start_job({"agent": "alice-impl", "input": "go"}, caller="bob")
        self.start_job({"agent": "alice-impl", "input": "go"})
        err, out = self.tool("run", {"agent": "alice-impl", "input": "again"})
        self.assertTrue(err)
        self.assertIn("a running job on alice-impl", out)
        self.release()
        _, r = self.result(refused, caller="bob", until="running")
        self.assertEqual((r["state"], r["exit_code"]), ("failed", 3))

    def test_a_run_that_fails_to_start_frees_its_agent(self):
        # A lone surrogate is valid JSON but no UTF-8: refused before any job exists.
        msg = self.rpc("tools/call", {"name": "run", "arguments": {"agent": "alice-impl", "input": "go \ud800"}})
        self.assertTrue(msg["result"]["isError"], msg)
        self.assertIn("input", msg["result"]["content"][0]["text"])
        real = self.mod.threading

        class NoThreads:
            def __getattr__(self, name):
                return getattr(real, name)

            def Thread(self, *a, **k):
                raise RuntimeError("can't start new thread")

        self.mod.threading = NoThreads()
        self.assertEqual(self.rpc("tools/call", {"name": "run", "arguments": {"agent": "alice-impl", "input": "go"}})
                         ["error"]["code"], -32603)
        self.mod.threading = real
        self.respond({"run": {}})
        self.result(self.start_job({"agent": "alice-impl", "input": "go"}), until="running")
        self.assertEqual(len(self.calls("run")), 1)

    def test_running_jobs_are_capped(self):
        self.mod.MAX_JOBS, self.mod.MAX_CALLER_JOBS = 3, 2
        self.start()
        self.respond({"run": {"wait_for": "release"}})
        jobs = [self.start_job({"agent": a, "input": "go"}) for a in ("a1", "a2")]
        err, out = self.tool("run", {"agent": "a3", "input": "go"})
        self.assertTrue(err)
        self.assertTrue(out.startswith("broker: busy:"), out)
        jobs.append(self.start_job({"agent": "a1", "input": "go"}, caller="bob"))
        self.assertTrue(self.tool("run", {"agent": "c1", "input": "go"}, caller="carol")[0])
        self.assertEqual(self.logs[-1]["outcome"], "busy")
        self.release()
        for j, caller in zip(jobs, ("alice", "alice", "bob")):
            self.assertEqual(self.result(j, caller, until="running")[1]["state"], "done")
        self.result(self.start_job({"agent": "a3", "input": "go"}), until="running")
        self.assertEqual(len(self.calls("run")), 4)

    def test_finished_jobs_are_kept_one_day(self):
        self.respond({"run": {}})
        old, new = (self.start_job({"agent": a, "input": "go"}) for a in ("a1", "a2"))
        for j in (old, new):
            self.result(j, until="running")
        with sqlite3.connect(self.data / "broker.db") as c:
            for j, hours in ((old, 25), (new, 23)):
                when = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
                c.execute("UPDATE jobs SET finished = ? WHERE id = ?", (when, j))
        self.start_job({"agent": "a3", "input": "go"})      # each run clears out the expired jobs
        self.assertEqual(self.tool("result", {"job": old}), (True, f"no job {old} of yours"))
        self.assertEqual(self.result(new)[1]["state"], "done")

    def test_a_refused_run_ends_its_job_with_the_refusal(self):
        self.respond({"run": {"rc": 3, "stderr": "agentctl: refused: alice may not run bob\n"}})
        job = self.start_job({"agent": "bob", "input": "go"})
        err, r = self.result(job, until="running")
        self.assertEqual((err, r["state"], r["exit_code"], r["stderr"]),
                         (True, "failed", 3, "agentctl: refused: alice may not run bob"))
        self.start_job({"agent": "bob", "input": "go"})

    def test_result_keeps_the_last_of_a_long_output(self):
        cap = self.mod.MAX_OUTPUT
        out = b"".join(b"line %07d\n" % i for i in range(3 * cap // 13 + 1))
        (self.data / "out").write_bytes(out)
        self.respond({"run": {"stdout_file": "out"}})
        _, r = self.result(self.start_job({"agent": "alice-impl", "input": "go"}), until="running")
        self.assertTrue(r["output_truncated"])
        self.assertEqual(r["output"].encode(), out[-cap:])

    def test_jobs_are_their_callers_own(self):
        self.respond({"run": {}})
        job = self.start_job({"agent": "alice-impl", "input": "go"})
        self.result(job, until="running")
        err, out = self.tool("result", {"job": job}, caller="bob")
        self.assertEqual((err, out), (True, f"no job {job} of yours"))
        self.assertTrue(self.tool("result", {"job": "0123456789ab"})[0])

    def test_a_restart_marks_running_jobs_lost(self):
        self.respond({"run": {"wait_for": "release"}})
        job = self.start_job({"agent": "alice-impl", "input": "go"})
        self.start()
        err, r = self.result(job)
        self.assertEqual((err, r["state"]), (True, "lost"))
        self.assertIn("restarted", r["stderr"])
        self.release()
        self.start_job({"agent": "alice-impl", "input": "go"})
        self.assertEqual(self.result(job)[1]["state"], "lost")   # the old run ending doesn't revive it


class Limits(BrokerCase):
    def test_agentctl_calls_in_flight_are_capped(self):
        self.mod.MAX_CALLS, self.mod.MAX_CALLER_CALLS = 3, 2
        self.start()
        self.respond({"status": {"wait_for": "release", "stdout": "{}"}})
        answers = []

        def status(caller):
            t = threading.Thread(target=lambda: answers.append(self.tool("status", caller=caller)))
            t.start()
            return t

        def in_flight(n):
            for _ in range(200):
                if len(self.calls("status")) == n:
                    return
                time.sleep(0.05)
            self.fail(f"{len(self.calls('status'))} calls in flight, not {n}")

        waiting = [status("alice"), status("alice")]
        in_flight(2)
        err, out = self.tool("status")
        self.assertTrue(err)
        self.assertTrue(out.startswith("broker: busy:"), out)
        waiting.append(status("bob"))
        in_flight(3)
        self.assertTrue(self.tool("status", caller="carol")[0])
        self.assertEqual(self.logs[-1]["outcome"], "busy")
        self.release()
        for t in waiting:
            t.join(30)
        self.assertEqual(answers, [(False, "{}")] * 3)
        self.assertEqual(self.tool("status"), (False, "{}"))
        self.assertEqual(len(self.calls("status")), 4)


class CallsAndLogs(BrokerCase):
    def test_agentctl_is_run_directly_never_through_a_shell(self):
        self.exercise()
        calls = self.calls()
        self.assertEqual(len(calls), 12)
        self.assertEqual({c["parent"] for c in calls}, {os.getpid()})

    def test_every_tool_call_is_logged(self):
        job = self.exercise()
        tools = [r for r in self.logs if "tool" in r]
        self.assertEqual([r["tool"] for r in tools],
                         ["spawn", "status", "destroy", "notify", "send-in", "fetch-out", "run", "run", "run", "run"]
                         + ["result"] * (len(tools) - 10))
        self.assertTrue(all(r["caller"] == "alice" and r["outcome"] == "ok" for r in tools), tools)
        self.assertEqual(tools[0]["args"], {"profile": "pi-dev", "suffix": "impl"})
        self.assertEqual(tools[3]["args"], {"message": "<5 characters>"})
        self.assertEqual(tools[6]["args"], {"agent": "a1", "input": "<1 characters>"})
        ends = [r for r in self.logs if r.get("event") == "job-end"]
        self.assertIn({"event": "job-end", "job": job, "caller": "alice", "agent": "a1", "state": "done",
                       "exit_code": 0}, ends)

    def test_production_prefix_and_address(self):
        self.assertEqual(self.mod.AGENTCTL, ("/usr/bin/sudo", "-n", "-u", "agentplane", "/usr/local/sbin/agentctl"))
        self.assertEqual(self.mod.listen_addr("172.30.30.0/24"), ("172.30.30.1", 3100))
        self.assertEqual(self.mod.listen_addr("10.9.0.0/16"), ("10.9.0.1", 3100))
        for bad in ("172.30.30.1/24", "172.30.30.0/31", "172.30.30.0", "fd00::/64", "x", ""):
            with self.subTest(subnet=bad):
                with self.assertRaises(ValueError):
                    self.mod.listen_addr(bad)


def broker_sudoers():
    """host/sudoers.d/agentplane's rule for the broker: (runas, program, compiled argument regex)."""
    rules = [l for l in (REPO / "host" / "sudoers.d" / "agentplane").read_text().splitlines()
             if l.startswith("agentplane-broker ")]
    assert len(rules) == 1, rules
    m = re.fullmatch(r"agentplane-broker ALL=\((\w+)\) NOPASSWD: (\S+) (\^.*\$)", rules[0])
    assert m, rules[0]
    return m.group(1), m.group(2), m.group(3)


class Sudoers(BrokerCase):
    """The broker's sudoers rule (sudo >= 1.9.10 matches the arguments, joined by spaces, against an anchored
    POSIX extended regex; these patterns mean the same in Python's re)."""

    def test_the_rule_allows_every_command_the_broker_runs(self):
        runas, prog, args = broker_sudoers()
        self.assertEqual(self.mod.AGENTCTL, ("/usr/bin/sudo", "-n", "-u", runas, prog))
        self.assertEqual((runas, prog), ("agentplane", "/usr/local/sbin/agentctl"))
        self.assertNotRegex(args, r"[,:=\\]")      # each would need a backslash in sudoers
        self.exercise()
        calls = self.calls()
        self.assertEqual(len(calls), 12)
        for c in calls:
            with self.subTest(argv=c["argv"]):
                self.assertRegex(" ".join(c["argv"]), re.compile(args))

    def test_the_rule_refuses_anything_else(self):
        rule = re.compile(broker_sudoers()[2])
        for line in ("--as aa spawn pi-dev impl", "--as aa spawn pi-dev 2nd", "--as aa status --json",
                     "--as aa run aa-impl", "--as aa run aa-impl --json", "--as aa run aa-impl --in proj",
                     "--as aa run aa-impl --json --in proj", "--as aa destroy aa-impl", "--as aa notify",
                     "--as aa bundle-out aa proj", "--as aa bundle-in aa-impl proj"):
            with self.subTest(allowed=line):
                self.assertTrue(rule.fullmatch(line))
        for line in ("status --json", "--as aa status", "--as aa recreate aa-impl", "--as aa reload",
                     "--as aa destroy aa-impl --keep-workspace", "--as aa run aa-impl --in proj --json",
                     "--as aa run aa-impl --json --json", "--as aa run aa-impl --in", "--as aa run aa-impl --in ../x",
                     "--as aa spawn pi-dev", "--as aa spawn pi-dev impl extra", "--as Aa status --json",
                     "--as aa  status --json", "--as aa status --json ", "--as aa status --json; id",
                     "--as aa status --json\n", "--as -x status --json", "--as aa notify hello",
                     "--as aa bundle-in aa-impl", "--as aa bundle-in aa-impl /etc", "--as aa logs aa-impl",
                     "--as aa --as bb status --json", "--as aa destroy *", "--as aa up gateway"):
            with self.subTest(refused=line):
                self.assertIsNone(rule.fullmatch(line))

    @unittest.skipUnless(shutil.which("visudo") or os.path.exists("/usr/sbin/visudo"), "no visudo")
    def test_visudo_parses_the_file(self):
        # Syntax only: visudo doesn't check a regex (an unbalanced one passes), hence the tests above.
        f = self.data / "sudoers"
        f.write_text((REPO / "host" / "sudoers.d" / "agentplane").read_text().replace("@OPERATOR@", "nobody"))
        p = subprocess.run([shutil.which("visudo") or "/usr/sbin/visudo", "-c", "-f", str(f)],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
