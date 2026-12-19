"""Shared helpers for the agentplane test suite (ADR 0022). stdlib + PyYAML only; never needs docker or sudo."""
import contextlib
import importlib.util
import io
import os
import pty
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STUBS = REPO / "tests" / "stubs"
PROFILES = REPO / "profiles"
# A PATH with the stubs first and only the system directories after them, so a real docker, sudo or claude
# elsewhere on the caller's PATH can never be reached.
STUB_PATH = f"{STUBS}:/usr/bin:/bin"
# Scratch space for files nothing is run from: AP_TEST_DATA_TMPDIR, else TMPDIR. In an agent's container
# /tmp is a noexec tmpfs, so tests/run.sh points TMPDIR at tmp/scratch on the (slower) workspace disk and
# leaves /tmp here: the busiest directories (agentctl's state and the stub call logs, the tracker's
# database, which fsyncs) go to memory, while copies of scripts that get run stay in TMPDIR. Never put a
# script or hook in a data directory, also not one a test checks is NOT run: noexec would make that pass.
DATA_TMPDIR = os.environ.get("AP_TEST_DATA_TMPDIR") or None


def data_mkdtemp(prefix):
    """A new temporary directory for data only: don't run anything from it (it may be mounted noexec)."""
    return Path(tempfile.mkdtemp(prefix=prefix, dir=DATA_TMPDIR))


def load_render():
    """bin/render.py as a module (it has no .py-importable name of its own)."""
    spec = importlib.util.spec_from_file_location("render", REPO / "bin" / "render.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def token(n=None):
    """An agent gateway token: 64 lowercase hex."""
    return f"{n:064x}" if n is not None else secrets.token_hex(32)


def claude_token():
    return "sk-ant-oat01-" + secrets.token_urlsafe(48)[:60]


class RenderCase(unittest.TestCase):
    """Calls render.py functions in-process; a RenderError (exit 1 from the command line) is a checked failure."""

    @classmethod
    def setUpClass(cls):
        cls.render = load_render()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ap-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def call(self, fn, *args, stdin=None):
        """Run fn(*args); return its stdout. Fails the test if it raises."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if stdin is not None:
                with _stdin(stdin):
                    fn(*args)
            else:
                fn(*args)
        return out.getvalue()

    def dies(self, fn, *args, match=None, stdin=None):
        """Assert fn(*args) raises RenderError (render: <message> on stderr, exit 1, from the command line);
        return the message."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(self.render.RenderError) as cm:
                if stdin is not None:
                    with _stdin(stdin):
                        fn(*args)
                else:
                    fn(*args)
        msg = str(cm.exception)
        if match:
            self.assertRegex(msg, match)
        return msg

    def write(self, name, text):
        p = self.tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p


@contextlib.contextmanager
def _stdin(text):
    old = sys.stdin
    sys.stdin = io.StringIO(text)
    try:
        yield
    finally:
        sys.stdin = old


def run_pty(argv, env, stdin_tty=True, stdout_tty=True, feed=None, timeout=20, cwd=None):
    """Run argv with stdin and/or stdout on a pseudo-terminal. Returns (rc, tty output, stderr)."""
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(argv, env=env, cwd=cwd,
                             stdin=slave if stdin_tty else subprocess.DEVNULL,
                             stdout=slave if stdout_tty else subprocess.PIPE,
                             stderr=subprocess.PIPE)
    finally:
        os.close(slave)
    if feed is not None:
        os.write(master, feed.encode())
    out = b""
    try:
        _, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        _, err = p.communicate()
        raise
    finally:
        while True:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        os.close(master)
    return p.returncode, out.decode(errors="replace"), err.decode(errors="replace")


# ---------------------------------------------------------------- agentctl under stubs

# The hard-coded paths at the top of bin/agentctl, replaced in the test copy (never made overridable:
# agentctl runs through sudo, and must not be pointable at other code).
AGENTCTL_PATHS = ("AP_OPT", "AP_HOME", "AP_ETC", "AP_LOG")

SITE_ENV = """TELEGRAM_USER_ID=123456789
NET_WEB_SUBNET=172.30.10.0/24
NET_SEALED_SUBNET=172.30.20.0/24
NET_MCP_SUBNET=172.30.30.0/24
NET_EGRESS_SUBNET=172.30.40.0/24
NET_WEB_DYNAMIC_RANGE=172.30.10.128/25
NET_SEALED_DYNAMIC_RANGE=172.30.20.128/25
AP_WEB_GATEWAY_IP=172.30.10.2
AP_WEB_RESOLVER_IP=172.30.10.3
AP_SEALED_GATEWAY_IP=172.30.20.2
GITHUB_REPOS="agentplane=acme/agentplane"
"""


class Call:
    def __init__(self, seq, argv, env):
        self.seq, self.argv, self.env = seq, argv, env

    @property
    def prog(self):
        return self.argv[0]

    @property
    def args(self):
        return self.argv[1:]

    def __repr__(self):
        return f"Call({self.seq}, {self.argv!r})"


class AgentctlEnv:
    """A private copy of the tree with agentctl's paths pointed into a temporary directory, run with stub
    docker, systemctl, sudo, id and sleep on PATH. Nothing outside its two temporary directories is touched."""

    def __init__(self):
        # The tree that runs (opt) in TMPDIR, everything else in the data directory (see DATA_TMPDIR).
        self.root = data_mkdtemp("ap-agentctl-")
        self.opt_root = Path(tempfile.mkdtemp(prefix="ap-agentctl-opt-"))
        self.opt, self.home = self.opt_root / "opt", self.root / "home"
        self.etc, self.log, self.state = self.root / "etc", self.root / "log", self.root / "stub"
        shutil.copytree(REPO, self.opt, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "tmp", "site", "tests", "docs", "__pycache__"))
        ctl = self.opt / "bin" / "agentctl"
        text = ctl.read_text()
        for var, path in zip(AGENTCTL_PATHS, (self.opt, self.home, self.etc, self.log)):
            text, n = re.subn(rf"^{var}=/\S+$", f"{var}={path}", text, flags=re.M)
            if n != 1:
                raise AssertionError(f"bin/agentctl: expected one {var}=/... line, found {n}")
        ctl.write_text(text)
        for d in (self.home / "agents", self.log, self.state, self.etc / "secrets" / "claude"):
            d.mkdir(parents=True, exist_ok=True)
        (self.etc / "site.env").write_text(SITE_ENV)
        self.secrets = {
            "opencode_go_api_key": "OPENCODE-SECRET-" + secrets.token_hex(12),
            "telegram_bot_token": "123456:TELEGRAM-SECRET-" + secrets.token_hex(12),
        }
        for k, v in self.secrets.items():
            (self.etc / "secrets" / k).write_text(v + "\n")
        self.claude = claude_token()
        self.set_claude_token(self.claude)
        self.tokens_seen = set()

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.opt_root, ignore_errors=True)

    @property
    def gw_dir(self):
        return self.home / "gateway"

    @property
    def agents(self):
        return self.home / "agents"

    def set_claude_token(self, value):
        (self.etc / "secrets" / "claude" / "operator.oauth_token").write_text(value + "\n")

    def env(self, **extra):
        e = {"PATH": STUB_PATH, "HOME": str(self.root), "LANG": "C.UTF-8",
             "STUB_STATE": str(self.state), "STUB_GW_DIR": str(self.gw_dir)}
        e.update(extra)
        return e

    def run(self, *args, stdin=b"", user=None, check=None):
        """agentctl ARGS; returns CompletedProcess (text). check=True/False asserts success/failure."""
        extra = {"STUB_USER": user} if user else {}
        p = subprocess.run([str(self.opt / "bin" / "agentctl"), *args], input=stdin, env=self.env(**extra),
                           capture_output=True, timeout=60)
        p.stdout, p.stderr = p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace")
        self._collect_tokens()
        if check is True and p.returncode != 0:
            raise AssertionError(f"agentctl {' '.join(args)} failed ({p.returncode}):\n{p.stdout}{p.stderr}")
        if check is False and p.returncode == 0:
            raise AssertionError(f"agentctl {' '.join(args)} succeeded, expected a refusal:\n{p.stdout}")
        return p

    def _collect_tokens(self):
        for t in list(self.agents.glob("*/token")) + list(self.agents.glob("*/token.new")):
            try:
                self.tokens_seen.add(t.read_text().strip())
            except OSError:
                pass
        for f in ("session_key", "notify_key"):
            sk = self.gw_dir / f
            if sk.exists():
                self.tokens_seen.add(sk.read_text().strip())

    def secret_values(self):
        return [v for v in [*self.secrets.values(), self.claude, *self.tokens_seen] if v]

    # stub state
    def flag(self, name, on=True):
        p = self.state / name
        if on:
            p.write_text("")
        elif p.exists():
            p.unlink()

    def set_container(self, name, running=True):
        (self.state / "containers").mkdir(exist_ok=True)
        (self.state / "containers" / name).write_text("true\n" if running else "false\n")

    def containers(self):
        d = self.state / "containers"
        return {p.name: p.read_text().strip() for p in d.iterdir()} if d.exists() else {}

    def units(self):
        d = self.state / "units"
        return {p.name for p in d.iterdir()} if d.exists() else set()

    def calls(self, since=0):
        out = []
        d = self.state / "calls"
        if not d.exists():
            return out
        for f in sorted(d.glob("*.argv")):
            seq = int(f.stem)
            if seq <= since:
                continue
            argv = f.read_bytes().split(b"\0")[:-1]
            envb = f.with_suffix(".env").read_bytes().split(b"\0")[:-1]
            env = dict(x.decode().split("=", 1) for x in envb)
            out.append(Call(seq, [a.decode() for a in argv], env))
        return out

    def mark(self):
        """The sequence number of the latest call so far: pass to calls(since=...)."""
        c = self.calls()
        return c[-1].seq if c else 0

    def docker(self, verb=None, since=0):
        return [c for c in self.calls(since) if c.prog == "docker" and (verb is None or c.args[:1] == [verb])]
