"""The orchestrate skill's scripts (images/pi/skills/orchestrate/scripts, ADR 0032 step 5), against stand-ins:
verdict on its own; wait-job against the real broker (bin/broker.py, a stub trellis); land against a local bare
repo standing in for github.com (git's own config sends the push there, as trellis's does to the gateway) and a
fake `gh` that answers the REST calls it makes. test_gateway_validate.py (GitHubRoute.test_land) runs land through
the gateway's GitHub route instead, with the pinned gh and trellis's environment (ADR 0032 step 4). The skill's
prose is checked on the host (ADR 0032, step 5)."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from support import REPO, data_mkdtemp

import test_broker

SCRIPTS = REPO / "images" / "pi" / "skills" / "orchestrate" / "scripts"
NONCE = "0123456789abcdef"
SHA_RE = r"^[0-9a-f]{40}$"


def verdict_block(v="approve", c="pass", nonce=NONCE):
    return f"===== VERDICT {nonce} =====\nverdict: {v}\nchecks: {c}\n===== END VERDICT {nonce} =====\n"


def note_block(text, nonce=NONCE):
    return f"===== NOTE {nonce} =====\n{text}\n===== END NOTE {nonce} =====\n"


class Verdict(unittest.TestCase):
    def setUp(self):
        self.tmp = data_mkdtemp("tr-verdict-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def verdict(self, text, nonce=NONCE):
        (self.tmp / "out").write_text(text)
        return subprocess.run([str(SCRIPTS / "verdict"), str(self.tmp / "out"), nonce, str(self.tmp / "note")],
                              capture_output=True, text=True)

    def test_well_formed(self):
        for text, want, note in (
                ("I reviewed it.\n" + verdict_block(), "approve pass", ""),
                ("x\n" + verdict_block("reject", "fail") + "\n\n  \n", "reject fail", ""),
                ("x\r\n" + verdict_block("approve", "fail").replace("\n", "  \r\n"), "approve fail", ""),
                ("x\n" + note_block("fix the test\nand the docs") + "\n" + verdict_block("reject"), "reject pass",
                 "fix the test\nand the docs\n")):
            with self.subTest(text=text):
                r = self.verdict(text)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, want), r.stderr)
                self.assertEqual((self.tmp / "note").read_text(), note)

    def test_anything_else_is_no_verdict(self):
        for why, text in (
                ("missing", "looks good to me\n"),
                ("text after it", verdict_block() + "PS: thanks\n"),
                ("doubled", verdict_block() + verdict_block()),
                ("another nonce", verdict_block(nonce="fedcba9876543210")),
                ("nonce elsewhere", f"quoting {NONCE}\n" + verdict_block()),
                ("a fifth line", verdict_block().replace("checks: pass\n", "checks: pass\nreally\n")),
                ("loose words", verdict_block("approved")),
                ("indented", verdict_block().replace("verdict:", " verdict:")),
                ("note after", verdict_block() + note_block("n")),
                ("text between", note_block("n") + "and\n" + verdict_block()),
                ("two notes", note_block("a") + note_block("b") + verdict_block()),
                ("half a note", f"===== NOTE {NONCE} =====\nn\n" + verdict_block())):
            with self.subTest(why=why):
                r = self.verdict(text)
                self.assertEqual((r.returncode, r.stdout), (1, ""), why)
                self.assertIn("verdict: none:", r.stderr)

    def test_usage(self):
        for nonce in ("short", NONCE.upper(), NONCE + "0"):
            with self.subTest(nonce=nonce):
                self.assertNotEqual(self.verdict(verdict_block(nonce=nonce), nonce).returncode, 0)


class Prefixer(BaseHTTPRequestHandler):
    """Stands in for the gateway's prefixMode always (ADR 0039): a tools/call for broker_<tool> goes to the broker
    as <tool>. Everything else passes through unchanged."""

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if body.get("method") == "tools/call":
            body["params"]["name"] = body["params"]["name"].removeprefix("broker_")
        data = json.dumps(body).encode()
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
        req = urllib.request.Request(self.server.upstream, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                status, out, rh = r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            status, out, rh = e.code, e.read(), e.headers
        self.send_response(status)
        for k, v in rh.items():
            if k.lower() in ("content-type", "mcp-session-id"):
                self.send_header(k, v)
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class WaitJob(test_broker.BrokerCase):
    """wait-job against the broker served by BrokerCase (stub trellis), with an mcp.json pointing at it through
    Prefixer."""

    def setUp(self):
        super().setUp()
        self.agent_dir = self.data / "pi-agent"
        self.agent_dir.mkdir()
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), Prefixer)
        proxy.upstream = f"http://127.0.0.1:{self.port}/mcp"
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        # The gateway sets x-trellis-agent from the key; with the broker served directly, mcp.json sends it.
        (self.agent_dir / "mcp.json").write_text(json.dumps({"mcpServers": {"trellis": {
            "url": f"http://127.0.0.1:{proxy.server_address[1]}/mcp", "exposure": "direct", "timeout": 900,
            "headers": {"Authorization": "Bearer " + "a" * 64, "x-trellis-agent": "lead"}}}}))

    def wait_job(self, job, *opts, env_dir=None):
        env = {"PATH": "/usr/bin:/bin", "PI_CODING_AGENT_DIR": str(env_dir or self.agent_dir)}
        p = subprocess.run([str(SCRIPTS / "wait-job"), job, str(self.data / "job.out"), "--every", "0.05", *opts],
                           capture_output=True, text=True, env=env, timeout=60)
        return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None), p.stderr

    def start_job(self, caller="lead", **run):
        ok, text = self.broker.tool(caller, "run", {"agent": f"{caller}-impl", "input": "the task", **run})
        self.assertTrue(ok, text)
        return json.loads(text)["job"]

    def test_waits_for_the_job_and_writes_its_output(self):
        self.respond({"run": {"stdout": "line 1\nthe summary\n", "wait_for": "go"}})
        job = self.start_job(repo="web")
        threading.Timer(0.5, lambda: (self.data / "go").touch()).start()
        rc, out, err = self.wait_job(job)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["exit_code"], 0)
        self.assertEqual(out["agent"], "lead-impl")
        self.assertEqual((self.data / "job.out").read_text(), "line 1\nthe summary\n")
        self.assertEqual(out["output_bytes"], len("line 1\nthe summary\n"))

    def test_failed_job(self):
        self.respond({"run": {"stdout": "half done\n", "stderr": "pi: crashed\n", "rc": 1}})
        rc, out, _ = self.wait_job(self.start_job())
        self.assertEqual(rc, 1)
        self.assertEqual((out["state"], out["exit_code"]), ("failed", 1))
        self.assertIn("pi: crashed", out["stderr"])
        self.assertEqual((self.data / "job.out").read_text(), "half done\n")

    def test_still_running_exits_3_and_writes_nothing(self):
        self.respond({"run": {"wait_for": "never"}})
        rc, out, _ = self.wait_job(self.start_job(), "--max", "0.2")
        self.assertEqual(rc, 3)
        self.assertEqual(out["state"], "running")
        self.assertFalse((self.data / "job.out").exists())
        (self.data / "never").touch()

    def test_only_its_own_jobs(self):
        self.respond({"run": {"stdout": "theirs\n"}})
        job = self.start_job(caller="other")
        rc, out, _ = self.wait_job(job)
        self.assertEqual(rc, 1)
        self.assertIn(f"no job {job} of yours", out["error"])
        self.assertFalse((self.data / "job.out").exists())

    def test_needs_the_trellis_server(self):
        empty = self.data / "empty"
        empty.mkdir()
        (empty / "mcp.json").write_text('{"mcpServers": {}}\n')
        rc, _, err = self.wait_job("0" * 12, env_dir=empty)
        self.assertEqual(rc, 1)
        self.assertIn("no trellis server", err)
        rc, _, _ = self.wait_job("not-a-job")
        self.assertEqual(rc, 2)


# A stand-in for `gh api -X METHOD PATH [--input -]` against GitHub's REST API, for the calls land makes. State in
# $FAKE_GH/state.json: the owner/repo, the default branch, the bare repo standing in for GitHub (a pull request's
# head is that repo's branch, read live), the pull requests, and the mergeable_state values GET pulls/N returns in
# turn (the last one stays). Each call is appended to $FAKE_GH/calls.jsonl.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, urllib.parse
d = os.environ["FAKE_GH"]
st_path = os.path.join(d, "state.json")
st = json.load(open(st_path))
a = sys.argv[1:]
assert a[:2] == ["api", "-X"], a
method, path = a[2], a[3]
body = json.loads(sys.stdin.read() or "null") if "--input" in a else None
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"method": method, "path": path, "body": body}) + "\n")
def out(code, data):
    print(json.dumps(data))
    json.dump(st, open(st_path, "w"))
    if code >= 400:
        print(f"gh: {data.get('message')} (HTTP {code})", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
def head(ref):
    p = subprocess.run(["git", "-C", st["remote"], "rev-parse", "-q", "--verify", f"refs/heads/{ref}"],
                       capture_output=True, text=True)
    return p.stdout.strip() or None
def view(pr):
    sha = pr.get("merged_sha") or head(pr["ref"])
    return {"number": pr["number"], "html_url": f"https://github.com/{st['repo']}/pull/{pr['number']}",
            "state": pr["state"], "merged": pr["merged"], "merged_at": "t" if pr["merged"] else None,
            "head": {"ref": pr["ref"], "sha": sha}, "mergeable_state": pr.get("mergeable_state"),
            "merge_commit_sha": "m" * 40 if pr["merged"] else None}
base = f"repos/{st['repo']}"
p, _, q = path.partition("?")
if method == "GET" and p == base:
    out(200, {"default_branch": st["default_branch"]})
if method == "GET" and p == base + "/pulls":
    want = urllib.parse.parse_qs(q)["head"][0]
    out(200, [view(pr) for pr in reversed(st["pulls"])
              if st.get("ignore_head_filter") or f"{st['repo'].split('/')[0]}:{pr['ref']}" == want])
if method == "POST" and p == base + "/pulls":
    if st.get("refuse_create"):
        out(422, {"message": "Validation Failed"})
    pr = {"number": len(st["pulls"]) + 1, "ref": body["head"], "base": body["base"], "title": body["title"],
          "body": body["body"], "state": "open", "merged": False}
    st["pulls"].append(pr)
    out(201, view(pr))
for pr in st["pulls"]:
    if p == f"{base}/pulls/{pr['number']}" and method == "GET":
        if st.get("move_to"):   # someone else pushes to the branch now
            subprocess.run(["git", "-C", st["remote"], "update-ref", f"refs/heads/{pr['ref']}", st.pop("move_to")],
                           check=True)
        seq = st.get("mergeable", ["clean"])
        pr["mergeable_state"] = seq.pop(0) if len(seq) > 1 else seq[0]
        v = view(pr)
        if st.get("stale_heads"):   # GitHub hasn't seen the latest push yet
            v["head"]["sha"] = st["stale_heads"].pop(0)
        out(200, v)
    if p == f"{base}/pulls/{pr['number']}/merge" and method == "PUT":
        if body.get("sha") != head(pr["ref"]):
            out(409, {"message": "Head branch was modified. Review and try the merge again."})
        if st.get("refuse_merges", 0) > 0:
            st["refuse_merges"] -= 1
            out(405, {"message": "Required status check \"tests\" is expected."})
        pr.update(state="closed", merged=True, merged_sha=body["sha"])
        out(200, {"merged": True, "sha": "m" * 40, "message": "Pull Request successfully merged"})
out(404, {"message": "Not Found"})
'''


class Land(unittest.TestCase):
    REPO_NAME = "acme/web"
    BRANCH = "agents/lead/fix-the-thing"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tr-land-"))           # fake gh is run from here
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.remote = self.tmp / "github.git"
        self.work = self.tmp / "work"
        self.env = {"PATH": f"{self.tmp / 'bin'}:/usr/bin:/bin", "HOME": str(self.tmp), "FAKE_GH": str(self.tmp),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
                    # As trellis's git config does for the gateway (ADR 0032 step 4): github.com goes elsewhere.
                    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
                    "GIT_CONFIG_VALUE_0": f"https://github.com/{self.REPO_NAME}"}
        self.git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.tmp)
        self.git("clone", "-q", f"https://github.com/{self.REPO_NAME}", str(self.work), cwd=self.tmp)
        self.base = self.commit("base")
        self.git("push", "-q", "origin", "HEAD:refs/heads/main")
        self.reviewed = self.commit("the change")
        self.state({"repo": self.REPO_NAME, "default_branch": "main", "remote": str(self.remote), "pulls": [],
                    "mergeable": ["blocked", "unknown", "clean"]})
        (self.tmp / "title.txt").write_text("Fix the thing\n")
        (self.tmp / "body.md").write_text("    the issue\n\nReviewed commit: x\n")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.work, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, msg):
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def state(self, st=None):
        if st is not None:
            (self.tmp / "state.json").write_text(json.dumps(st))
        return json.loads((self.tmp / "state.json").read_text())

    def calls(self):
        f = self.tmp / "calls.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def remote_head(self, branch=BRANCH):
        p = subprocess.run(["git", "-C", str(self.remote), "rev-parse", "-q", "--verify", f"refs/heads/{branch}"],
                           capture_output=True, text=True)
        return p.stdout.strip() or None

    def land(self, *args, every="0", wait="5"):
        p = subprocess.run([str(SCRIPTS / "land"), *args, "--every", every, "--max", wait], cwd=self.work,
                           env=self.env, capture_output=True, text=True, timeout=60)
        return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None), p.stderr

    def merge(self, sha=None, branch=BRANCH, **kw):
        return self.land("merge", self.REPO_NAME, branch, sha or self.reviewed, str(self.tmp / "title.txt"),
                         str(self.tmp / "body.md"), **kw)

    def test_merges_the_reviewed_commit_once_mergeable(self):
        rc, out, err = self.merge()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, {"outcome": "merged", "pr": 1, "url": f"https://github.com/{self.REPO_NAME}/pull/1",
                               "merge_commit": "m" * 40})
        self.assertEqual(self.remote_head(), self.reviewed)
        pr, = self.state()["pulls"]
        self.assertEqual((pr["ref"], pr["base"], pr["title"]), (self.BRANCH, "main", "Fix the thing"))
        self.assertEqual(pr["body"], "    the issue\n\nReviewed commit: x\n")
        merges = [c for c in self.calls() if c["method"] == "PUT"]
        self.assertEqual(merges, [{"method": "PUT", "path": f"repos/{self.REPO_NAME}/pulls/1/merge",
                                   "body": {"sha": self.reviewed}}])
        # merged only after GitHub reported it mergeable: blocked, unknown, then clean
        gets = [c for c in self.calls() if c["path"] == f"repos/{self.REPO_NAME}/pulls/1"]
        self.assertEqual(len(gets), 3)
        self.assertEqual(self.remote_head("main"), self.base)   # the fake doesn't move main; nothing else did

    def test_again_after_a_merge_reuses_the_pull_request(self):
        self.assertEqual(self.merge()[0], 0)
        rc, out, _ = self.merge()
        self.assertEqual((rc, out["outcome"], out["pr"]), (0, "merged", 1))
        self.assertEqual(len(self.state()["pulls"]), 1)
        self.assertEqual(len([c for c in self.calls() if c["method"] == "POST"]), 1)

    def test_still_waiting_exits_3_and_then_continues(self):
        st = self.state()
        st["mergeable"] = ["blocked"]
        self.state(st)
        rc, out, _ = self.merge(every="0.05", wait="0.3")
        self.assertEqual((rc, out["outcome"], out["pr"]), (3, "waiting", 1))
        self.assertIn("blocked", out["detail"])
        self.assertFalse([c for c in self.calls() if c["method"] == "PUT"])
        st = self.state()
        st["mergeable"] = ["clean"]
        self.state(st)
        self.assertEqual(self.merge()[:2], (0, {"outcome": "merged", "pr": 1,
                                                "url": f"https://github.com/{self.REPO_NAME}/pull/1",
                                                "merge_commit": "m" * 40}))
        self.assertEqual(len(self.state()["pulls"]), 1)

    def test_a_refused_merge_is_tried_again(self):
        st = self.state()
        st.update(mergeable=["clean"], refuse_merges=1)
        self.state(st)
        rc, out, _ = self.merge()
        self.assertEqual((rc, out["outcome"]), (0, "merged"))
        self.assertEqual(len([c for c in self.calls() if c["method"] == "PUT"]), 2)

    def test_a_branch_moved_after_the_push_is_not_merged(self):
        # Another agent with push on the repo moves the branch between the push and the merge (ADR 0032:
        # per-agent prefixes aren't enforced; merging only the reviewed sha keeps that off main).
        sneaky = self.commit("sneaky")
        self.git("push", "-q", "origin", f"{sneaky}:refs/heads/sneaky")
        st = self.state()
        st.update(mergeable=["clean"], move_to=sneaky)
        self.state(st)
        rc, out, _ = self.merge()
        self.assertEqual((rc, out["outcome"], out["reason"]), (1, "not-merged", "moved"))
        self.assertIn(sneaky, out["detail"])
        self.assertFalse([c for c in self.calls() if c["method"] == "PUT"])

    def test_waits_for_github_to_see_the_push(self):
        # A pull request reused from an earlier attempt still shows its old head (an ancestor) for a moment.
        st = self.state()
        st.update(mergeable=["clean"], stale_heads=[self.base, self.base])
        self.state(st)
        rc, out, _ = self.merge()
        self.assertEqual((rc, out["outcome"]), (0, "merged"))
        self.assertEqual(len([c for c in self.calls() if c["path"] == f"repos/{self.REPO_NAME}/pulls/1"]), 3)

    def test_stops_on_conflicts(self):
        for state, reason in (("dirty", "conflict"), ("behind", "behind"), ("draft", "draft")):
            with self.subTest(state=state):
                st = self.state()
                st.update(mergeable=[state], pulls=[])
                self.state(st)
                rc, out, _ = self.merge()
                self.assertEqual((rc, out["outcome"], out["reason"]), (1, "not-merged", reason))
        self.assertFalse([c for c in self.calls() if c["method"] == "PUT"])

    def test_merges_only_a_pull_request_from_its_branch(self):
        # GitHub ignores a head filter it can't parse and lists every pull request. One from another branch, at
        # the reviewed commit and mergeable, is not land's to merge: its head isn't agents/<lead>/<slug>.
        self.git("push", "-q", "origin", f"{self.reviewed}:refs/heads/feature-x")
        st = self.state()
        st.update(mergeable=["clean"], ignore_head_filter=True,
                  pulls=[{"number": 1, "ref": "feature-x", "base": "main", "title": "t", "body": "",
                          "state": "open", "merged": False}])
        self.state(st)
        rc, out, err = self.merge()
        self.assertEqual((rc, out["outcome"], out["pr"]), (0, "merged", 2), err)
        self.assertEqual([c["path"] for c in self.calls() if c["method"] == "PUT"],
                         [f"repos/{self.REPO_NAME}/pulls/2/merge"])
        first, second = self.state()["pulls"]
        self.assertEqual((first["merged"], second["ref"]), (False, self.BRANCH))

    def test_push_only(self):
        rc, out, err = self.land("push", self.REPO_NAME, self.BRANCH, self.reviewed)
        self.assertEqual((rc, out), (0, {"outcome": "pushed", "branch": self.BRANCH, "sha": self.reviewed}), err)
        self.assertEqual(self.remote_head(), self.reviewed)
        self.assertEqual(self.calls(), [])   # no pull request

    def test_never_force_pushes(self):
        self.assertEqual(self.land("push", self.REPO_NAME, self.BRANCH, self.reviewed)[0], 0)
        rc, out, _ = self.land("push", self.REPO_NAME, self.BRANCH, self.base)   # not a fast-forward
        self.assertEqual((rc, out["reason"]), (1, "push-rejected"))
        self.assertEqual(self.remote_head(), self.reviewed)

    def test_push_runs_no_hooks(self):
        hooks = self.work / ".git" / "hooks"
        (hooks / "pre-push").write_text("#!/bin/sh\ntouch \"$FAKE_GH/hook-ran\"\n")
        (hooks / "pre-push").chmod(0o755)
        self.assertEqual(self.land("push", self.REPO_NAME, self.BRANCH, self.reviewed)[0], 0)
        self.assertFalse((self.tmp / "hook-ran").exists())

    def test_refuses_bad_arguments(self):
        good = [self.REPO_NAME, self.BRANCH, self.reviewed]
        for i, bad in ((0, "acme"), (0, "-x/web"), (1, "main"), (1, "agents/lead"), (1, "agents/Lead/x"),
                       (1, "refs/heads/agents/lead/x"), (2, "HEAD"), (2, self.reviewed[:12])):
            with self.subTest(bad=bad):
                args = list(good)
                args[i] = bad
                self.assertEqual(self.land("push", *args)[0], 2)
        self.assertEqual(self.land("push", *good, "extra")[0], 2)
        self.assertIsNone(self.remote_head())
        rc, out, _ = self.land("push", self.REPO_NAME, self.BRANCH, "f" * 40)
        self.assertEqual((rc, out["reason"]), (2, "no-commit"))


if __name__ == "__main__":
    unittest.main()
