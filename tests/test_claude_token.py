"""bin/claude-token with sudo, script and claude stubbed (ADR 0022): token extraction and refusals."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO, STUB_PATH, claude_token, run_pty

CT = str(REPO / "bin" / "claude-token")
DEST = "/etc/agentplane/secrets/claude/operator.oauth_token"


class ClaudeToken(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ap-ct-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = self.tmp / "stub"
        self.state.mkdir()
        self.typescript = self.tmp / "typescript"
        self.env = {"PATH": STUB_PATH, "HOME": str(self.tmp), "LANG": "C.UTF-8", "TERM": "xterm",
                    "STUB_STATE": str(self.state), "STUB_TYPESCRIPT": str(self.typescript)}
        if os.geteuid() == 0:
            self.skipTest("claude-token refuses to run as root")

    def calls(self, prog=None):
        d = self.state / "calls"
        out = []
        for f in sorted(d.glob("*.argv")) if d.exists() else []:
            argv = [a.decode() for a in f.read_bytes().split(b"\0")[:-1]]
            if prog is None or argv[0] == prog:
                out.append(argv)
        return out

    def stored(self):
        p = self.state / "tee.stdin"
        return p.read_text() if p.exists() else None

    def assert_stored(self, tok):
        self.assertEqual(self.stored(), tok)
        sudo = self.calls("sudo")
        self.assertEqual([a[1:] for a in sudo], [
            ["install", "-d", "-m", "0750", "-o", "root", "-g", "agentplane", os.path.dirname(DEST)],
            ["install", "-m", "0640", "-o", "root", "-g", "agentplane", "/dev/null", DEST + ".new"],
            ["tee", DEST + ".new"],
            ["mv", "-f", DEST + ".new", DEST]])
        for argv in self.calls():
            self.assertNotIn(tok, "\0".join(argv), f"the token appears in the argv of {argv[0]}")

    def assert_nothing_stored(self):
        self.assertEqual(self.calls("sudo"), [])
        self.assertIsNone(self.stored())

    def stdin_mode(self, data):
        return subprocess.run([CT, "--stdin"], input=data, env=self.env, capture_output=True, text=True, timeout=20)

    # ------------------------------------------------------------ --stdin
    def test_stdin_good(self):
        tok = claude_token()
        p = self.stdin_mode(f"  {tok} \n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assert_stored(tok)
        self.assertIn(f"…{tok[-4:]}", p.stderr)
        self.assertNotIn(tok, p.stderr + p.stdout)

    def test_stdin_bad_tokens_refused_before_sudo(self):
        for bad in ("", "sk-ant-api03-" + "a" * 40, "sk-ant-oat01-short", "sk-ant-oat01-" + "a" * 301,
                    "sk-ant-oat01-" + "a" * 30 + "$(id)", "x sk-ant-oat01-" + "a" * 30):
            with self.subTest(token=bad[:30]):
                p = self.stdin_mode(bad + "\n")
                self.assertEqual(p.returncode, 1)
                self.assertIn("nothing stored", p.stderr)
                self.assert_nothing_stored()

    def test_usage(self):
        for args in (["--bogus"], ["--stdin", "extra"]):
            with self.subTest(args=args):
                p = subprocess.run([CT, *args], input="", env=self.env, capture_output=True, text=True)
                self.assertEqual(p.returncode, 1)
                self.assertIn("usage", p.stderr)
        self.assert_nothing_stored()

    # ------------------------------------------------------------ claude setup-token, recorded
    def interactive(self, typescript, feed=None):
        self.typescript.write_bytes(typescript.encode())
        return run_pty([CT], self.env, feed=feed)

    def test_extracts_token_from_typescript(self):
        tok = claude_token()
        ts = ("\x1b[?25l\x1b]0;claude\x07Opening browser to sign in…\r\n"
              "\x1b[32m✓\x1b[39m Long-lived authentication token created successfully!\r\n\r\n"
              f"Your OAuth token (valid for 1 year):\r\n\r\n\x1b[1m{tok}\x1b[22m\r\n\r\n"
              f"Store this token securely. Use it as CLAUDE_CODE_OAUTH_TOKEN={tok}\r\n\x1b[?25h")
        rc, out, err = self.interactive(ts)
        self.assertEqual(rc, 0, err)
        self.assertIn("captured the token", err)
        self.assert_stored(tok)
        self.assertEqual(self.calls("script")[0][1:4], ["-q", "-e", "-c"])

    def test_ambiguous_typescript_asks_for_a_paste(self):
        a, b = claude_token(), claude_token()
        rc, out, err = self.interactive(f"{a}\r\n{b}\r\n", feed=f"{b}\n")
        self.assertEqual(rc, 0, err)
        self.assertIn("found 2", err)
        self.assert_stored(b)

    def test_no_token_and_bad_paste_refused(self):
        rc, out, err = self.interactive("Error: sign-in cancelled\r\n", feed="not-a-token\n")
        self.assertEqual(rc, 1)
        self.assertIn("found 0", err)
        self.assertIn("nothing stored", err)
        self.assert_nothing_stored()

    # BUG (ADR 0022, findings): if `claude setup-token` hard-wraps the token across lines (Ink wraps text to
    # the terminal width), the first fragment still matches the pattern, and a truncated token is stored
    # without a word. Unverified whether real output wraps: record `claude setup-token` in an 80-column
    # terminal to check. When fixed, drop expectedFailure (an unexpected success fails the suite).
    @unittest.expectedFailure
    def test_wrapped_token_is_not_truncated(self):
        tok = claude_token() + "abcdefghijklmnopqrstuvwxyz0123456789"
        rc, out, err = self.interactive(f"Your OAuth token:\r\n{tok[:60]}\r\n{tok[60:]}\r\n", feed=f"{tok}\n")
        self.assertNotEqual(self.stored(), tok[:60])
        self.assertEqual(self.stored(), tok)

    def test_setup_token_failure(self):
        self.env["STUB_SCRIPT_RC"] = "1"
        rc, out, err = self.interactive(claude_token())
        self.assertEqual(rc, 1)
        self.assertIn("claude setup-token failed", err)
        self.assert_nothing_stored()

    def test_needs_terminal(self):
        p = subprocess.run([CT], input="", env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("needs a terminal", p.stderr)
        self.assert_nothing_stored()


if __name__ == "__main__":
    unittest.main()
