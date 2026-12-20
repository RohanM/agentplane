"""Every pi agent's standard set on the real pi: pstack's skills, the todo tool, and pi's subagent extension as
images/pi/subagent.patch changes it, all started through images/pi/agentplane-pi.

tests/run.sh installs the pinned Node and pi (versions.env, images/pi/package-lock.json) and passes them in
PI_TEST_NODE_BIN and PI_TEST_MODULES; without them these tests skip. The model is a scripted stub of OpenCode
Go's chat completions API on 127.0.0.1, which records what each pi process sends.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from support import REPO

NODE_BIN = os.environ.get("PI_TEST_NODE_BIN")
MODULES = os.environ.get("PI_TEST_MODULES")
EXTENSIONS = "@earendil-works/pi-coding-agent/examples/extensions"
CHILD_SECONDS = 1.0     # each subagent's model call takes this long, so overlapping calls can be counted


def text_of(message):
    content = message.get("content")
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


class Model:
    """The stub's script. The parent's first call asks for `tasks` subagents in parallel, each subagent
    answers after CHILD_SECONDS, and the parent's next call ends the run. Records every call."""

    def __init__(self, tasks):
        self.tasks, self.calls, self.lock = tasks, [], threading.Lock()
        self.in_flight = self.max_in_flight = 0

    def answer(self, headers, body):
        messages = body.get("messages", [])
        users = [text_of(m) for m in messages if m.get("role") == "user"]
        child = any(u.startswith("Task: ") for u in users)
        call = {"session": headers.get("x-opencode-session"), "model": body.get("model"), "child": child,
                "tools": sorted(t["function"]["name"] for t in body.get("tools", [])),
                "system": " ".join(text_of(m) for m in messages if m.get("role") in ("system", "developer")),
                "user": users[0] if users else ""}
        with self.lock:
            self.calls.append(call)
        if child:
            with self.lock:
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
            time.sleep(CHILD_SECONDS)
            with self.lock:
                self.in_flight -= 1
            return {"content": f"done: {users[0][6:]}"}
        if self.tasks and not any(m.get("role") == "tool" for m in messages):
            args = {"tasks": [{"agent": "general-purpose", "task": f"job {i}"} for i in range(self.tasks)]}
            return {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                    "function": {"name": "subagent", "arguments": json.dumps(args)}}]}
        return {"content": "all done"}


def serve(model):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            out = model.answer(self.headers, body)
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for choice in ({"delta": {"role": "assistant", **out}, "finish_reason": None},
                           {"delta": {}, "finish_reason": "tool_calls" if "tool_calls" in out else "stop"}):
                chunk = {"id": "c", "object": "chat.completion.chunk", "model": body.get("model"),
                         "choices": [{"index": 0, **choice}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@unittest.skipUnless(NODE_BIN and MODULES, "no pinned Node and pi (tests/run.sh installs them)")
class StandardSet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="ap-pi-"))
        # The image's layout: pi's examples with the patch applied as the Dockerfile applies it.
        cls.mods = cls.tmp / "modules"
        ext = cls.mods / EXTENSIONS
        ext.mkdir(parents=True)
        shutil.copytree(Path(MODULES) / EXTENSIONS / "subagent", ext / "subagent")
        shutil.copy(Path(MODULES) / EXTENSIONS / "todo.ts", ext / "todo.ts")
        subprocess.run(["git", "-C", str(ext / "subagent"), "apply", "-p1", str(REPO / "images/pi/subagent.patch")],
                       check=True)
        cls.bin = cls.tmp / "bin"
        cls.bin.mkdir()
        shim = cls.bin / "agentplane-pi"          # the repo's copy isn't executable (the Dockerfile sets 0755)
        shim.write_text(f'#!/bin/sh\nexec bash {REPO / "images/pi/agentplane-pi"} "$@"\n')
        shim.chmod(0o755)
        (cls.bin / "pi").symlink_to(Path(MODULES) / ".bin/pi")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def run_pi(self, prompt, tasks=0, subagents=2, stdin=None):
        model = Model(tasks)
        server = serve(model)
        self.addCleanup(server.shutdown)
        agent = Path(tempfile.mkdtemp(dir=self.tmp))
        (agent / "home").mkdir()
        (agent / "models.json").write_text(json.dumps({"providers": {"opencode-go": {
            "baseUrl": f"http://127.0.0.1:{server.server_port}/v1", "apiKey": "0" * 64}}}))
        env = {"PATH": f"{self.bin}:{NODE_BIN}:/usr/bin:/bin", "HOME": str(agent / "home"),
               "PI_CODING_AGENT_DIR": str(agent), "PI_OFFLINE": "1", "PI_SKIP_VERSION_CHECK": "1",
               "AGENTPLANE_MODEL": "deepseek-v4.1-flash", "AGENTPLANE_SKILLS": "",
               "AGENTPLANE_SUBAGENTS": str(subagents), "AGENTPLANE_SUBAGENTS_DIR": str(REPO / "images/pi/subagents"),
               "AGENTPLANE_PSTACK_DIR": str(REPO / "images/pi/pstack"), "AGENTPLANE_PI_MODULES": str(self.mods)}
        # In -p mode pi reads piped stdin as the prompt and waits for its end: closed unless given.
        args = ["agentplane-pi", "-p", "--no-session"] + ([prompt] if prompt else [])
        r = subprocess.run(args, env=env, cwd=agent, input=stdin, stdin=None if stdin else subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return r, model

    def test_subagents_in_one_container(self):
        r, model = self.run_pi("start", tasks=3, subagents=2)
        self.assertIn("all done", r.stdout)
        parent = [c for c in model.calls if not c["child"]]
        children = [c for c in model.calls if c["child"]]
        self.assertEqual(len(parent), 2)
        self.assertEqual(sorted(c["user"] for c in children), ["Task: job 0", "Task: job 1", "Task: job 2"])
        # The standard set: the parent has subagent and todo; a subagent has todo but can't nest.
        for c in parent:
            self.assertTrue({"subagent", "todo"} <= set(c["tools"]), c["tools"])
        for c in children:
            self.assertIn("todo", c["tools"])
            self.assertNotIn("subagent", c["tools"])
        # OpenCode Go's x-opencode-session: one per conversation. The parent keeps its own; each subagent
        # sends a different one, so Go's routing and caching see four conversations, not one.
        sessions = [c["session"] for c in model.calls]
        self.assertTrue(all(sessions), sessions)
        self.assertEqual(parent[0]["session"], parent[1]["session"])
        self.assertEqual(len({c["session"] for c in children} | {parent[0]["session"]}), 4)
        # Subagents run on the parent's model, and the profile's subagents caps how many run at once.
        self.assertEqual({c["model"] for c in model.calls}, {"deepseek-v4.1-flash"})
        self.assertEqual(model.max_in_flight, 2)
        # Each subagent got the general-purpose agent's prompt from images/pi/subagents.
        for c in children:
            self.assertIn("You are a subagent of an agentplane pi agent", c["system"])

    def test_parallel_subagents_up_to_the_profile(self):
        _, model = self.run_pi("start", tasks=3, subagents=3)
        self.assertEqual(model.max_in_flight, 3)

    def test_pstack_skills_run_by_name(self):
        # unslop sets disable-model-invocation: pi keeps it out of the prompt, but /skill:unslop runs it.
        _, model = self.run_pi("/skill:unslop Tighten this sentence.")
        first = model.calls[0]
        unslop = (REPO / "images/pi/pstack/skills/unslop/SKILL.md").read_text().split("---\n", 2)[2]
        self.assertIn(unslop.strip().splitlines()[0], first["user"])
        self.assertIn("Tighten this sentence.", first["user"])
        # Every process is told where the pi adapter is, and the one skill without the flag is listed.
        self.assertIn("images/pi/pstack/docs/harness/pi.md, which maps them to pi", first["system"])
        self.assertIn("setup-pstack", first["system"])
        self.assertNotIn("<name>unslop</name>", first["system"])

    def test_a_task_on_stdin_runs_a_skill(self):
        # agentctl run pipes the task to agentplane-pi --print. pi expands /skill:<name> only when the
        # name is followed by a space: "/skill:unslop\n..." would reach the model as typed.
        _, model = self.run_pi(None, stdin="/skill:unslop Work on this issue.\n\n# Issue\n\nTighten it.\n")
        first = model.calls[0]["user"]
        self.assertNotIn("/skill:unslop", first)
        self.assertIn("Work on this issue.", first)
        self.assertIn("Tighten it.", first)


if __name__ == "__main__":
    unittest.main()
