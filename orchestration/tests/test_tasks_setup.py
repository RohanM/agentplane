"""orchestration/bin/tasks-setup --check and orchestration/bin/tasks, offline (ADR 0025, 0022). The real setup
downloads bd: not run."""
import os
import platform
import shutil
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from support import REPO, STUB_PATH  # noqa: E402


@unittest.skipUnless(platform.machine() == "x86_64", "versions.env pins bd for linux amd64")
@unittest.skipUnless(all(shutil.which(c, path="/usr/bin:/bin") for c in ("jq", "tar", "sha256sum")),
                     "tasks-setup needs jq, tar and sha256sum")
class TasksSetup(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("tasks-setup refuses to run as root")
        self.tmp = Path(tempfile.mkdtemp(prefix="ap-tasks-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "stub").mkdir()
        self.home = self.tmp / "tasks"
        # curl is the stub: any download attempt fails and is recorded
        self.env = {"PATH": STUB_PATH, "HOME": str(self.tmp), "LANG": "C.UTF-8",
                    "AGENTPLANE_TASKS_HOME": str(self.home), "STUB_STATE": str(self.tmp / "stub")}

    def run_(self, prog, *args):
        return subprocess.run([str(REPO / "orchestration" / "bin" / prog), *args], env=self.env, capture_output=True,
                              text=True, timeout=30)

    def changed(self):
        """Files created anywhere under the temporary HOME, except the stubs' own log."""
        return sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*")
                      if not str(p.relative_to(self.tmp)).startswith("stub"))

    def test_check_changes_nothing_and_downloads_nothing(self):
        for args in (["--check"], ["--check", "--seed"]):
            with self.subTest(args=args):
                p = self.run_("tasks-setup", *args)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn("would: fetch_bd", p.stdout)
                self.assertIn("check mode: nothing changed", p.stdout)
                self.assertEqual(self.changed(), [])
                self.assertFalse((self.tmp / "stub" / "calls").exists(), "--check ran curl")

    def test_refuses_a_bd_that_does_not_match_the_pin(self):
        bindir = self.home / "bin"
        bindir.mkdir(parents=True)
        ver = next(l.split("=", 1)[1] for l in (REPO / "versions.env").read_text().splitlines()
                   if l.startswith("BD_VERSION="))
        fake = bindir / f"bd-{ver.lstrip('v')}"
        fake.write_text("#!/bin/sh\necho hijacked\n")
        fake.chmod(0o755)
        p = self.run_("tasks-setup", "--check")
        self.assertEqual(p.returncode, 1)
        self.assertIn("doesn't match BD_BIN_SHA256", p.stderr)

    def test_usage_and_tasks_without_setup(self):
        p = self.run_("tasks-setup", "--bogus")
        self.assertEqual(p.returncode, 2)
        p = self.run_("tasks", "ready")
        self.assertEqual(p.returncode, 1)
        self.assertIn("run orchestration/bin/tasks-setup", p.stderr)


if __name__ == "__main__":
    unittest.main()
