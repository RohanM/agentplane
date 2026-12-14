"""orchestration/bin/orchestrate (ADR 0026, 0028) with the stub sudo running a fake agentctl (agentctl-fake,
next to this file), real git,
and the real pinned bd in a scratch tracker. The tracker tests skip without a verified bd (tests/run.sh
fetches it into tmp/test-cache/, or set BD_TEST_BIN)."""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from support import REPO, STUB_PATH, data_mkdtemp  # noqa: E402

FAKE_AGENTCTL = Path(__file__).resolve().parent / "agentctl-fake"

BD_BIN = os.environ.get("BD_TEST_BIN", "")
BD_VERSION = next(l.split("=", 1)[1] for l in (REPO / "versions.env").read_text().splitlines()
                  if l.startswith("BD_VERSION=")).lstrip("v")
EVIL = "$(touch pwned) `id` \x1b[31mred\x1b[0m"


def template_tracker(env):
    """The cached empty tracker: tmp/test-cache/orch-tracker-<hash>/{tasks,home}. Built under a lock."""
    h = hashlib.sha256()
    for rel in ("orchestration/bin/tasks-setup", "orchestration/bin/tasks", "orchestration/lib/common.sh",
                "versions.env"):
        h.update((REPO / rel).read_bytes())
    h.update(BD_BIN.encode())
    cache = REPO / "tmp" / "test-cache"
    cache.mkdir(parents=True, exist_ok=True)
    tpl = cache / f"orch-tracker-{h.hexdigest()[:12]}"
    with open(cache / "orch-tracker.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if tpl.exists():
            return tpl
        work = Path(tempfile.mkdtemp(prefix="orch-tracker.", dir=cache))
        try:
            bindir = work / "tasks" / "bin"
            bindir.mkdir(parents=True)
            (bindir / f"bd-{BD_VERSION}").symlink_to(BD_BIN)
            (work / "home").mkdir()
            (work / "stub").mkdir()
            e = {**env, "HOME": str(work / "home"), "AGENTPLANE_TASKS_HOME": str(work / "tasks"),
                 "STUB_STATE": str(work / "stub")}
            p = subprocess.run([str(REPO / "orchestration" / "bin" / "tasks-setup")], env=e, capture_output=True,
                               text=True, timeout=300, cwd=work)
            if p.returncode != 0:
                raise AssertionError("tasks-setup failed:\n" + p.stdout + p.stderr)
            # the backup destination is an absolute path inside the Dolt database: drop it here, and each copy
            # registers its own (setUp)
            p = subprocess.run([str(REPO / "orchestration" / "bin" / "tasks"), "backup", "remove"], env=e,
                               capture_output=True, text=True, timeout=60, cwd=work)
            if p.returncode != 0:
                raise AssertionError("bd backup remove failed:\n" + p.stdout + p.stderr)
            shutil.rmtree(work / "stub")
            shutil.rmtree(work / "tasks" / "backup", ignore_errors=True)
            work.rename(tpl)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return tpl


class OrchestrateBase(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("orchestrate refuses to run as root")
        self.tmp = Path(tempfile.mkdtemp(prefix="ap-orch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stub = self.tmp / "stub"
        self.stub.mkdir()
        self.runs = self.tmp / "runs"
        self.env = {"PATH": STUB_PATH, "HOME": str(self.tmp), "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "op", "GIT_AUTHOR_EMAIL": "op@example.invalid",
                    "GIT_COMMITTER_NAME": "op", "GIT_COMMITTER_EMAIL": "op@example.invalid",
                    "STUB_STATE": str(self.stub), "STUB_USER": "operator", "DO_NOT_TRACK": "1",
                    "STUB_AGENTCTL": str(FAKE_AGENTCTL),
                    "AGENTPLANE_TASKS_HOME": str(self.tmp / "tasks"), "AGENTPLANE_RUNS_HOME": str(self.runs)}
        # The operator's clone: a scratch repo with the scripts orchestrate uses (it works on the repo it's in).
        self.op = self.tmp / "op"
        # No profiles/: orchestrate asks agentctl which profiles exist (ADR 0028).
        for rel in ("orchestration", "bin/agent-fetch", "versions.env"):
            src, dst = REPO / rel, self.op / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, dst)
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.base = self.git("rev-parse", "main").stdout.strip()

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.op), *args], env=self.env, capture_output=True, text=True,
                              check=check)

    def orch(self, *args, timeout=60, env=None):
        return subprocess.run([str(self.op / "orchestration" / "bin" / "orchestrate"), *args],
                              env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=timeout)

    def sudo_calls(self):
        d = self.stub / "calls"
        out = []
        for f in sorted(d.glob("*.argv")) if d.exists() else []:
            argv = [a.decode() for a in f.read_bytes().split(b"\0")[:-1]]
            if argv[0] == "sudo":
                out.append(argv[1:])
        return out

    def agentctl_calls(self):
        """The agentctl subcommands run through sudo, as argv lists (without `-u agentplane agentctl`)."""
        out = []
        for a in self.sudo_calls():
            n = a[1:] if a[:1] == ["-n"] else a
            self.assertEqual(n[:3], ["-u", "agentplane", "agentctl"], a)
            out.append(n[3:])
        return out

    def set(self, name, value=""):
        (self.stub / name).write_text(value)

    def config(self, template=None, **fields):
        """A project config of our own (ORCHESTRATE_CONFIG): the default one with FIELDS changed (None drops
        one), and the prompt template TEMPLATE (default: the real one); returns the env to run orchestrate with."""
        d = self.tmp / "conf"
        d.mkdir(exist_ok=True)
        conf = json.loads((REPO / "orchestration" / "project.json").read_text())
        for k, v in fields.items():
            if v is None:
                conf.pop(k, None)
            else:
                conf[k] = v
        (d / "project.json").write_text(json.dumps(conf))
        if template is not None:
            (d / conf.get("prompt", "prompt.md")).write_text(template)
        else:
            shutil.copy2(REPO / "orchestration" / "prompt.md", d / conf.get("prompt", "prompt.md"))
        if conf.get("review_prompt"):
            shutil.copy2(REPO / "orchestration" / "review-prompt.md", d / conf["review_prompt"])
        return {"ORCHESTRATE_CONFIG": str(d / "project.json")}


class Arguments(OrchestrateBase):
    """Refused before anything is read or run: no tracker needed."""

    def test_refusals(self):
        for args, msg in ((["--issue", "-x"], "invalid issue id"), (["--issue", "a;b"], "invalid issue id"),
                          (["--issue", "a b"], "invalid issue id"), (["--profile", "../x"], "invalid profile"),
                          (["--timeout", "1d"], "invalid --timeout"),
                          (["--timeout", "-5"], "invalid --timeout"), (["--base", "-x"], "invalid base"),
                          (["--base", "a..b"], "invalid base"), (["--base", "nosuch"], "no branch nosuch"),
                          (["--keep-agent", "--keep-workspace"], "give one of them"),
                          (["--bogus"], "unknown argument"), (["--issue"], "usage")):
            with self.subTest(args=args):
                p = self.orch(*args)
                self.assertIn(p.returncode, (1, 2), p.stderr)
                self.assertIn(msg, p.stderr)
        self.assertEqual(self.sudo_calls(), [])
        self.assertFalse(self.runs.exists())

    def test_config_refusals(self):
        for fields, msg in (({"checks": None}, '"checks" is missing or not a string'),
                            ({"repo": 7}, '"repo" is missing or not a string'),
                            ({"repo": "../x"}, "invalid repo name: ../x"),
                            ({"prompt": "nosuch.md"}, "no prompt template"),
                            ({"_prompt": "Hi {{ID}} {{NOPE}}\n"}, "unknown placeholder {{NOPE}}")):
            with self.subTest(msg=msg):
                template = fields.pop("_prompt", None)
                env = self.config(template=template, **fields)
                if "prompt" in fields:
                    (self.tmp / "conf" / fields["prompt"]).unlink()
                p = self.orch(env=env)
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertIn(msg, p.stderr)
        p = self.orch(env={"ORCHESTRATE_CONFIG": str(self.tmp / "nosuch.json")})
        self.assertIn("no orchestration config", p.stderr)
        (self.tmp / "conf" / "project.json").write_text("{not json")
        p = self.orch(env={"ORCHESTRATE_CONFIG": str(self.tmp / "conf" / "project.json")})
        self.assertIn('"repo" is missing', p.stderr)
        self.assertEqual(self.sudo_calls(), [])

    def test_agentctl_decides_profiles_and_names(self):
        """The profile and the repo name are checked against agentctl status --json, before the tracker."""
        p = self.orch("--profile", "nosuch")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("no such profile: nosuch (installed: pi-claude pi-dev pi-web)", p.stderr)
        p = self.orch(env=self.config(repo="Agent_Plane"))
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("repo name Agent_Plane isn't a name agentctl takes", p.stderr)
        self.assertEqual(self.agentctl_calls(), [["status", "--json"]] * 2)


@unittest.skipUnless(BD_BIN, "no verified bd binary (tests/run.sh fetches it; offline or --offline: skipped)")
class Orchestrate(OrchestrateBase):
    def setUp(self):
        super().setUp()
        # An empty tracker made by tasks-setup, copied in: setup takes ~10 s of bd calls, so it's made once
        # (per version of the setup scripts and bd) in tmp/test-cache/ and reused, without its backup
        # destination; the copy gets its own, as tasks-setup would register it.
        tpl = template_tracker(self.env)
        # The tracker (bd writes and fsyncs its database on every call) lives in a data directory (a tmpfs in
        # an agent's container, tests/support.py), linked from here. Nothing in it is run but bd, through
        # the symlink in its bin/ to the binary in tmp/test-cache.
        data = data_mkdtemp("ap-orch-tasks-")
        self.addCleanup(shutil.rmtree, data, True)
        shutil.copytree(tpl / "tasks", data / "tasks", symlinks=True)
        (self.tmp / "tasks").symlink_to(data / "tasks")
        shutil.copytree(tpl / "home" / ".config", self.tmp / ".config")
        (self.tmp / "tasks" / "backup" / "dolt").mkdir(parents=True)
        self.tasks("backup", "init", str(self.tmp / "tasks" / "backup" / "dolt"))

    def tasks(self, *args, actor="operator"):
        p = subprocess.run([str(self.op / "orchestration" / "bin" / "tasks"), *args],
                           env={**self.env, "BEADS_ACTOR": actor}, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def new(self, title="Do the thing", labels=("agent",), priority="2"):
        out = self.tasks("create", title, "-t", "task", "-p", priority, "-d", f"Description {EVIL}",
                         "--acceptance", "it works", *[x for l in labels for x in ("-l", l)], "--json")
        return json.loads(out)["id"]

    def show(self, i):
        return json.loads(self.tasks("show", i, "--json"))[0]

    def comments(self, i):
        return json.loads(self.tasks("comments", i, "--json") or "[]")

    def agents(self):
        d = self.stub / "agents"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []

    def run_dir(self):
        dirs = [d for d in self.runs.iterdir() if d.is_dir()]
        self.assertEqual(len(dirs), 1, dirs)
        return dirs[0]

    def notifications(self):
        """The messages orchestrate sent with agentctl notify, in order."""
        return [f.read_text() for f in sorted(self.stub.glob("notify.*"), key=lambda f: int(f.suffix[1:]))]

    def assert_notified(self, i, outcome, commits=None):
        want = f"agentplane orchestrator\nissue: {i}\noutcome: {outcome}\n"
        if commits:
            want += f"commits: {commits[0][:12]}..{commits[1][:12]}\n"
        self.assertEqual(self.notifications()[-1], want)

    def head(self, ref):
        return self.git("rev-parse", ref).stdout.strip()

    def assert_held(self, i, p, code):
        """Not merged: the issue waits for the operator; main untouched; the operator notified."""
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        s = self.show(i)
        self.assertEqual(s["status"], "in_progress")
        self.assertEqual(s["assignee"], "operator")
        self.assertIn("awaiting-review", s["labels"])
        self.assertEqual(s["metadata"]["outcome"], f"held:{code}")
        self.assertEqual(self.head("main"), self.base)
        self.assertEqual((self.run_dir() / "status").read_text().strip(), "held")
        self.assertIn("NOT MERGED, awaiting your review", self.comments(i)[-1]["text"])
        self.assertEqual(self.notifications()[-1].splitlines()[2], f"outcome: held: {code}")
        self.assertEqual(self.agents(), [])

    def without(self, calls, *names):
        return [c for c in calls if c[0] not in names]

    def assert_failed(self, i, p, step):
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f"FAILED at step: {step}", p.stderr)
        s = self.show(i)
        self.assertEqual(s["status"], "open")
        self.assertFalse(s.get("assignee"))
        self.assertIn("failed", s["labels"])
        self.assertIn(f"FAILED at step: {step}", self.comments(i)[-1]["text"])
        self.assertEqual((self.run_dir() / "status").read_text().strip(), "failed")
        self.assert_notified(i, "failed")

    def assert_no_issue_text_in_argv(self):
        for c in self.sudo_calls():
            joined = " ".join(c)
            self.assertNotIn("Description", joined)
            self.assertNotIn("touch pwned", joined)

    # ------------------------------------------------------------ the whole loop
    def test_claims_next_ready_runs_and_records(self):
        # --no-review: ADR 0026's flow, the work waits for the operator
        self.new("operator only", labels=("agent", "operator"), priority="0")
        self.new("not for agents", labels=(), priority="0")
        i = self.new()
        p = self.orch("--no-review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        agent = f"t-{i}"
        self.assertEqual(self.agentctl_calls(), [
            ["status", "--json"], ["spawn", "pi-dev", agent], ["bundle-in", agent, "agentplane"], ["status"],
            ["run", agent, "--in", "agentplane"], ["bundle-out", agent, "agentplane"], ["destroy", agent],
            ["notify"]])
        self.assert_notified(i, "held: not-reviewed", (self.base, self.head(f"refs/agents/{agent}/task/{i}")))
        self.assertIn(["-n", "-u", "agentplane", "agentctl", "run", agent, "--in", "agentplane"], self.sudo_calls())
        self.assert_no_issue_text_in_argv()
        # the prompt: fixed instructions and the issue, on stdin; also saved in the run directory
        rd = self.run_dir()
        prompt = (self.stub / "prompt.received").read_text()
        self.assertEqual(prompt, (rd / "prompt.md").read_text())
        for s in (f"issue {i}.", "/workspace/agentplane", "CLAUDE.md", "docs/sandbox-dev.md", f"task/{i}",
                  "tests/run.sh", f"commit {self.base}", f"Description {EVIL}", "it works",
                  f"===== BEGIN ISSUE {i} =====", f"===== END ISSUE {i} ====="):
            self.assertIn(s, prompt)
        # the issue: awaiting review, assigned to the operator, metadata, a comment; not closed
        s = self.show(i)
        self.assertEqual(s["status"], "in_progress")
        self.assertEqual(s["assignee"], "operator")
        self.assertIn("awaiting-review", s["labels"])
        self.assertEqual(s["metadata"]["bundle_ref"], f"refs/agents/{agent}/task/{i}")
        self.assertEqual(s["metadata"]["base"], self.base)
        self.assertEqual(s["metadata"]["run_dir"], str(rd))
        note = self.comments(i)[-1]
        self.assertEqual(note["author"], "orchestrator")
        text = note["text"]
        self.assertIn("awaiting your review: --no-review", text)
        self.assertIn(f"refs/agents/{agent}/task/{i} (1 commits over base)", text)
        self.assertIn("refs/agents/" + agent + "/extra", text)
        self.assertIn("Summary: changed f.", text)
        self.assertIn("agent: destroyed", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertNotIn("\x1b", p.stderr)
        # the commits, quarantined in the operator's repo; main untouched; the agent gone
        self.assertEqual(self.git("rev-list", "--count", f"main..refs/agents/{agent}/task/{i}").stdout.strip(), "1")
        self.assertEqual(self.git("rev-parse", "main").stdout.strip(), self.base)
        self.assertEqual(self.agents(), [])
        self.assertFalse((self.op / "pwned").exists())
        self.assertFalse((rd / "in.bundle").exists())
        self.assertEqual(rd.stat().st_mode & 0o777, 0o700)
        for f in ("issue.json", "prompt.md", "run.log", "run.err", "orchestrate.log", "comment.txt", "status"):
            self.assertTrue((rd / f).exists(), f)
        # the tracker was backed up (ADR 0025: after each task), into its own destination
        self.assertTrue(list((self.tmp / "tasks" / "backup" / "dolt").iterdir()))
        self.assertEqual(s["metadata"]["outcome"], "held:not-reviewed")
        # it doesn't take it again
        self.assertEqual(self.orch().returncode, 3)

    def test_review_and_merge(self):
        i = self.new()
        # the operator's hooks are kept out of the merge: a post-merge hook would run the agents' tree
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        (hooks / "post-merge").write_text(f"#!/bin/sh\ntouch {self.tmp}/hook-ran\n")
        (hooks / "post-merge").chmod(0o755)
        self.git("config", "core.hooksPath", str(hooks))
        p = self.orch()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        agent, rev = f"t-{i}", f"r-{i}"
        self.assertEqual(self.agentctl_calls(), [
            ["status", "--json"], ["spawn", "pi-dev", agent], ["bundle-in", agent, "agentplane"], ["status"],
            ["run", agent, "--in", "agentplane"], ["bundle-out", agent, "agentplane"], ["destroy", agent],
            ["status", "--json"], ["spawn", "pi-claude", rev], ["bundle-in", rev, "agentplane"], ["status"],
            ["run", rev, "--in", "agentplane"], ["bundle-out", rev, "agentplane"], ["destroy", rev],
            ["status", "--json"], ["notify"]])
        self.assert_no_issue_text_in_argv()
        impl, reviewed = self.head(f"refs/agents/{agent}/task/{i}"), self.head(f"refs/agents/{rev}/task/{i}")
        # main fast-forwarded to the reviewed branch: the implementer's commit and the reviewer's fix
        self.assertEqual(self.head("main"), reviewed)
        self.assertEqual(self.head(f"{reviewed}~1"), impl)
        self.assertEqual(self.head(f"{impl}~1"), self.base)
        self.assertTrue((self.op / "f").exists() and (self.op / "g").exists())
        self.assertEqual(self.git("status", "--porcelain").stdout, "")
        self.assertFalse((self.tmp / "hook-ran").exists())
        self.assertFalse((self.op / "pwned").exists())
        rd = self.run_dir()
        self.assertEqual((rd / "status").read_text().strip(), "merged")
        # the reviewer's prompt: fixed instructions, its nonce, the issue and the implementer's output as data
        prompt = (self.stub / "review-prompt.received").read_text()
        self.assertEqual(prompt, (rd / "review-prompt.md").read_text())
        nonce = prompt.split("===== VERDICT ", 1)[1].split(" ", 1)[0]
        self.assertRegex(nonce, r"^[0-9a-f]{16}$")
        for x in (f"issue {i}.", f"git switch task/{i}", f"{self.base}..task/{i}", "untrusted", "CLAUDE.md",
                  f"===== BEGIN ISSUE {i} =====", f"Description {EVIL}",
                  f"===== BEGIN IMPLEMENTER OUTPUT {nonce} =====\nSummary: changed f.\n]0;evil-titleTests: pass",
                  f"===== END IMPLEMENTER OUTPUT {nonce} ====="):
            self.assertIn(x, prompt)
        self.assertNotIn("\x1b", prompt.split("===== BEGIN IMPLEMENTER OUTPUT", 1)[1])   # cleaned
        # the issue: closed, with the metadata, the comment and the reviewer's note (cleaned) in its notes
        s = self.show(i)
        self.assertEqual(s["status"], "closed")
        self.assertIn(f"merged into main ({self.base[:12]}..{reviewed[:12]})", s["close_reason"])
        self.assertEqual(s["metadata"]["merged"], reviewed)
        self.assertEqual(s["metadata"]["outcome"], "merged")
        self.assertEqual(s["metadata"]["reviewer"], rev)
        self.assertEqual(s["notes"].strip(), "Reviewer's note (run " + rd.name.split("-", 2)[-1]
                         + "):\nWatch the [31mtests[0m.\n$(touch pwned)")
        text = self.comments(i)[-1]["text"]
        self.assertIn("merged into main", text)
        self.assertIn("review: verdict approve, checks pass", text)
        self.assertIn(f"reviewed branch: refs/agents/{rev}/task/{i} (1 commits by the reviewer)", text)
        self.assertIn("agent: destroyed", text)
        self.assertIn(f"reviewer: {rev} (profile pi-claude), destroyed", text)
        self.assertNotIn("\x1b", text)
        # the notification: the id, the outcome and the range, nothing an agent wrote
        self.assert_notified(i, "merged", (self.base, reviewed))
        self.assertEqual(self.agents(), [])

    def test_review_profile_and_note_limit(self):
        self.set("fake-review", "bignote")
        i = self.new()
        p = self.orch("--review-profile", "pi-dev", "--review-timeout", "5m")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(["spawn", "pi-dev", f"r-{i}"], self.agentctl_calls())
        self.assertEqual(self.show(i)["status"], "closed")
        self.assertFalse(self.show(i).get("notes"))     # a note over the limit is dropped, the verdict stands
        self.assertIn("note is over 1500 bytes", p.stderr)

    # Anything but a clean approve with passing checks goes to the operator (ADR 0030: fail closed). One test
    # per case (below the class), so the parallel runner spreads them.
    def check_review_holds(self, mode, code, note):
        self.set("fake-review", mode)
        i = self.new()
        p = self.orch()
        self.assert_held(i, p, code)
        self.assertEqual(bool(self.show(i).get("notes")), note)
        if mode == "fail":
            self.assertIn("the review failed at step review-run (agentctl run exited 5)", p.stderr)

    def check_merge_precondition(self, code):
        i = self.new()
        if code == "dirty-tree":
            (self.op / "scratch.txt").write_text("x")
        elif code == "not-on-base":
            self.git("switch", "-q", "-c", "other")
        else:
            self.set("fake-op-commit", str(self.op))   # the operator commits on main during the review
        p = self.orch()
        self.assertEqual(p.returncode, 0, p.stderr)
        s = self.show(i)
        self.assertEqual(s["metadata"]["outcome"], f"held:{code}")
        self.assertIn("awaiting-review", s["labels"])
        self.assertEqual(self.notifications()[-1].splitlines()[2], f"outcome: held: {code}")
        self.assertNotEqual(self.head("refs/heads/main"), self.head(f"refs/agents/r-{i}/task/{i}"))
        self.assertTrue(self.head(f"refs/agents/r-{i}/task/{i}"))

    def test_review_timeout(self):
        self.set("fake-review", "sleep")
        i = self.new()
        p = self.orch("--review-timeout", "2s")
        self.assert_held(i, p, "review-failed")
        self.assertIn("timed out after 2s", self.comments(i)[-1]["text"])
        pid = int((self.stub / "run.pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_terminated_during_review(self):
        self.set("fake-review", "sleep")
        i = self.new()
        proc = subprocess.Popen([str(self.op / "orchestration" / "bin" / "orchestrate")], env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        for _ in range(300):
            if (self.stub / "review-prompt.received").exists():
                break
            time.sleep(0.1)
        time.sleep(0.5)
        proc.terminate()
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 1, err)
        s = self.show(i)
        self.assertEqual(s["metadata"]["outcome"], "held:review-failed")   # the work is kept, for the operator
        self.assertIn("awaiting-review", s["labels"])
        self.assertIn("the review failed at step review-run (interrupted)", self.comments(i)[-1]["text"])
        self.assertEqual(self.agents(), [])
        self.assertEqual(self.head("main"), self.base)

    def test_notify_failure_is_only_a_warning(self):
        self.set("fake-notify", "fail")
        i = self.new()
        p = self.orch()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.show(i)["status"], "closed")
        self.assertIn("WARNING: agentctl notify failed", p.stderr)

    def test_issue_profile_base_keep_workspace(self):
        i = self.new()
        self.git("branch", "dev")
        p = self.orch("--issue", i, "--profile", "pi-claude", "--base", "dev", "--keep-workspace")
        self.assertEqual(p.returncode, 0, p.stderr)
        calls = self.without(self.agentctl_calls(), "status", "notify")
        self.assertIn(["spawn", "pi-claude", f"t-{i}"], calls)
        self.assertIn(["destroy", f"t-{i}", "--keep-workspace"], calls)
        self.assertEqual(calls[-1], ["destroy", f"r-{i}", "--keep-workspace"])
        self.assertTrue((self.stub / "kept" / f"t-{i}" / "agentplane").is_dir())
        self.assertTrue((self.stub / "kept" / f"r-{i}" / "agentplane").is_dir())
        self.assertIn("`dev`", (self.stub / "prompt.received").read_text())
        # the clone is on main, not dev: reviewed, but not merged
        self.assertEqual(self.show(i)["metadata"]["outcome"], "held:not-on-base")
        self.assertEqual(self.head("dev"), self.base)

    def test_project_config(self):
        """Another project: its repo name, profile, base, checks and prompt come from the config."""
        i = self.new()
        self.git("branch", "dev")
        env = self.config(repo="proj", profile="pi-claude", base="dev", checks="make check && make lint",
                          template="You are an agent working on one task from agentplane's tracker: issue {{ID}}.\n"
                                   "Repo /workspace/{{REPO}} at {{BASE}} ({{BASE_SHA}}), branch {{BRANCH}}.\n"
                                   "Checks: {{CHECKS}}.\n")
        p = self.orch("--no-review", env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        agent = f"t-{i}"
        self.assertEqual(self.agentctl_calls(), [
            ["status", "--json"], ["spawn", "pi-claude", agent], ["bundle-in", agent, "proj"], ["status"],
            ["run", agent, "--in", "proj"], ["bundle-out", agent, "proj"], ["destroy", agent], ["notify"]])
        prompt = (self.stub / "prompt.received").read_text()
        self.assertTrue(prompt.startswith(
            f"You are an agent working on one task from agentplane's tracker: issue {i}.\n"
            f"Repo /workspace/proj at dev ({self.base}), branch task/{i}.\n"
            "Checks: make check && make lint.\n\n"
            f"===== BEGIN ISSUE {i} =====\n"), prompt)
        self.assertIn("awaiting-review", self.show(i)["labels"])

    def test_dry_run_changes_nothing(self):
        i = self.new()
        before = self.show(i)
        for args in ([], ["--issue", i]):
            with self.subTest(args=args):
                p = self.orch("--dry-run", *args)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(f"agent:    t-{i} (profile pi-dev)", p.stdout)
                self.assertIn(f"review:   r-{i} (profile pi-claude), timeout 60m", p.stdout)
                self.assertIn(f"===== BEGIN ISSUE {i} =====", p.stdout)
                self.assertIn("Description $(touch pwned) `id` [31mred", p.stdout)
                self.assertNotIn("\x1b", p.stdout)
        self.assertEqual(self.sudo_calls(), [])
        self.assertFalse(self.runs.exists())
        self.assertEqual(self.show(i)["status"], before["status"])
        self.assertFalse(self.show(i).get("assignee"))

    def test_nothing_ready(self):
        self.new(labels=("operator",))
        for args in ([], ["--dry-run"]):
            p = self.orch(*args)
            self.assertEqual(p.returncode, 3, p.stderr)
            self.assertIn("nothing ready", p.stderr)
        self.assertEqual(self.agentctl_calls(), [["status", "--json"]])

    def test_issue_refusals(self):
        plain = self.new(labels=())
        op = self.new(labels=("agent", "operator"))
        failed = self.new(labels=("agent", "failed"))
        closed = self.new()
        self.tasks("close", closed, "--reason", "done")
        for i, msg in ((plain, "isn't labelled agent"), (op, "is labelled operator"),
                       (failed, "bin/tasks label remove"), (closed, "isn't open"), ("ap-zzzz", "failed")):
            with self.subTest(issue=i):
                p = self.orch("--issue", i)
                self.assertEqual(p.returncode, 1)
                self.assertIn(msg, p.stderr)
                self.assertNotIn("FAILED at step", p.stderr)
        self.assertEqual([c for c in self.agentctl_calls() if c[0] != "status"], [])
        self.assertFalse(self.show(plain).get("assignee"))

    def test_no_commits_goes_to_the_operator(self):
        self.set("fake-run", "nocommit")
        i = self.new()
        p = self.orch()
        self.assert_held(i, p, "no-commits")
        self.assertIn("NOT FOUND", self.comments(i)[-1]["text"])
        self.assertNotIn("spawn", [c[0] for c in self.agentctl_calls()][2:])   # no reviewer
        self.assert_notified(i, "held: no-commits")

    def test_long_output_is_truncated_on_the_issue(self):
        self.set("fake-run", "big")
        i = self.new()
        self.assertEqual(self.orch("--no-review").returncode, 0)
        text = self.comments(i)[-1]["text"]
        self.assertIn("truncated; full output in", text)
        self.assertIn("FINAL LINE", text)
        self.assertLess(len(text), 6000)
        self.assertGreater((self.run_dir() / "run.log").stat().st_size, 20000)

    # ------------------------------------------------------------ failures
    def test_run_fails(self):
        self.set("fake-run", "fail")
        i = self.new()
        p = self.orch()
        self.assert_failed(i, p, "run")
        self.assertIn("agentctl run exited 5", p.stderr)
        self.assertEqual(self.agentctl_calls()[-2:], [["destroy", f"t-{i}"], ["notify"]])
        self.assertEqual(self.agents(), [])
        self.assertIn("pi crashed", (self.run_dir() / "run.err").read_text())
        # not taken again until the label goes
        self.assertEqual(self.orch().returncode, 3)
        self.tasks("label", "remove", i, "failed")
        self.set("fake-run", "ok")
        self.assertEqual(self.orch().returncode, 0)

    def test_timeout_leaves_nothing_behind(self):
        self.set("fake-run", "sleep")
        i = self.new()
        start = time.monotonic()
        p = self.orch("--timeout", "2s")
        self.assertLess(time.monotonic() - start, 40)
        self.assert_failed(i, p, "run")
        self.assertIn("timed out after 2s", p.stderr)
        self.assertEqual(self.agents(), [])
        self.assertEqual(self.agentctl_calls()[-2], ["destroy", f"t-{i}"])
        # the fake's sleep (pi's process, in real life) was stopped
        pid = int((self.stub / "run.pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_keep_agent_on_failure(self):
        self.set("fake-run", "fail")
        i = self.new()
        p = self.orch("--keep-agent")
        self.assert_failed(i, p, "run")
        self.assertNotIn("destroy", [c[0] for c in self.agentctl_calls()])
        self.assertEqual(self.agents(), [f"t-{i}"])
        self.assertIn(f"kept (--keep-agent): destroy it with sudo -u agentplane agentctl destroy t-{i}",
                      self.comments(i)[-1]["text"])

    def test_spawn_fails_part_way(self):
        self.set("fake-fail", "spawn")
        i = self.new()
        p = self.orch()
        self.assert_failed(i, p, "spawn")
        self.assertEqual(self.agentctl_calls()[-2], ["destroy", f"t-{i}"])
        self.assertEqual(self.agents(), [])

    def test_destroy_fails(self):
        self.set("fake-fail", "destroy")
        i = self.new()
        p = self.orch()
        self.assertEqual(p.returncode, 0, p.stderr)   # the work is done and recorded; the leftover is reported
        text = self.comments(i)[-1]["text"]
        self.assertIn(f"DESTROY FAILED: run sudo -u agentplane agentctl destroy t-{i}", text)
        self.assertIn(f"DESTROY FAILED: run sudo -u agentplane agentctl destroy r-{i}", text)
        self.assertEqual(self.show(i)["status"], "closed")   # a leftover agent doesn't stop the merge
        self.assertIn("warning: an agent wasn't destroyed", self.notifications()[-1])

    def test_kill_switch_refuses_before_claiming(self):
        self.set("fake-killed", "1")
        i = self.new()
        p = self.orch()
        self.assertEqual(p.returncode, 1)
        self.assertIn("kill switch", p.stderr)
        self.assertEqual(self.show(i)["status"], "open")
        self.assertEqual(self.agentctl_calls(), [["status", "--json"]])

    def test_existing_agent_is_left_alone(self):
        i = self.new()
        (self.stub / "agents" / f"t-{i}").mkdir(parents=True)
        p = self.orch("--issue", i)          # refused before the claim
        self.assertEqual(p.returncode, 1)
        self.assertIn("already exists", p.stderr)
        self.assertFalse(self.show(i).get("assignee"))
        p = self.orch()                      # claimed, then released: not the task's fault, so no failed label
        self.assertEqual(p.returncode, 1)
        s = self.show(i)
        self.assertEqual(s["status"], "open")
        self.assertNotIn("failed", s["labels"])
        self.assertNotIn("destroy", [c[0] for c in self.agentctl_calls()])
        self.assertEqual(self.agents(), [f"t-{i}"])

    def test_one_at_a_time(self):
        i = self.new()
        self.runs.mkdir(mode=0o700)
        with open(self.runs / ".lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            p = self.orch()
        self.assertEqual(p.returncode, 1)
        self.assertIn("another orchestrate is running", p.stderr)
        self.assertEqual(self.sudo_calls(), [])
        self.assertFalse(self.show(i).get("assignee"))

    def test_terminated_mid_run(self):
        self.set("fake-run", "sleep")
        i = self.new()
        proc = subprocess.Popen([str(self.op / "orchestration" / "bin" / "orchestrate")], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(300):
            if (self.stub / "prompt.received").exists():
                break
            time.sleep(0.1)
        time.sleep(0.5)
        proc.terminate()
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 1, err)
        self.assertIn("(interrupted)", err)
        self.assert_failed(i, subprocess.CompletedProcess([], 1, out, err), "run")
        self.assertEqual(self.agents(), [])


for _mode, _code, _note in (("reject", "rejected", True), ("checksfail", "checks-failed", True),
                            ("noverdict", "no-verdict", False), ("trailing", "no-verdict", False),
                            ("twice", "no-verdict", False), ("wrongnonce", "no-verdict", False),
                            ("rewrite", "rewritten", True), ("nobranch", "review-failed", True),
                            ("fail", "review-failed", False), ("kill", "killed", True)):
    setattr(Orchestrate, f"test_review_holds_{_mode}",
            lambda self, m=_mode, c=_code, n=_note: self.check_review_holds(m, c, n))
for _code in ("dirty-tree", "not-on-base", "not-fast-forward"):
    setattr(Orchestrate, f"test_merge_needs_{_code.replace('-', '_')}",
            lambda self, c=_code: self.check_merge_precondition(c))


if __name__ == "__main__":
    unittest.main()
