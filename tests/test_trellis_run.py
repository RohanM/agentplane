"""images/pi/trellis-run (ADR 0042), run natively against a fake trellis-pi: runs that survive their reader, start at
most once, report a lost runner, and can be cancelled."""
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from support import REPO, data_mkdtemp

SCRIPT = REPO / "images" / "pi" / "trellis-run"

# Stands in for pi --mode json: counts its starts, reads the task, prints FAKE_LINES events FAKE_SLEEP apart, and
# exits FAKE_EXIT. FAKE_HANG: ignores TERM (cancel's escalation).
FAKE_PI = r"""#!/usr/bin/env bash
echo "$$ $*" >>"$FAKE_PI_LOG"
[[ -z "${FAKE_HANG:-}" ]] || trap '' TERM
task=$(cat)
printf '{"type":"session","task":%s}\n' "$(printf '%s' "$task" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')"
for (( i = 1; i <= ${FAKE_LINES:-5}; i++ )); do
  printf '{"type":"message_update","i":%d}\n' "$i"
  sleep "${FAKE_SLEEP:-0.05}"
done
exit "${FAKE_EXIT:-0}"
"""


class TrellisRun(unittest.TestCase):
    def setUp(self):
        self.bin = Path(tempfile.mkdtemp(prefix="tr-run-bin-"))
        self.data = data_mkdtemp("tr-run-")
        self.addCleanup(shutil.rmtree, self.bin, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        (self.bin / "trellis-pi").write_text(FAKE_PI)
        (self.bin / "trellis-pi").chmod(0o755)
        self.runs = self.data / "runs"
        self.addCleanup(self.kill_runners)

    def kill_runners(self):
        for pid in self.runs.glob("*/pid"):
            try:
                os.killpg(int(pid.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass

    def env(self, **fake):
        return {"PATH": f"{self.bin}:/usr/bin:/bin", "TRELLIS_RUNS_DIR": str(self.runs),
                "FAKE_PI_LOG": str(self.data / "pi.log"), **{f"FAKE_{k.upper()}": str(v) for k, v in fake.items()}}

    def attach(self, run="r1", line=1, task="the task", agent="td-g1-s1", **fake):
        p = subprocess.run([str(SCRIPT), "attach", run, str(line), agent], input=task, capture_output=True,
                           text=True, env=self.env(**fake), timeout=60)
        return p.returncode, p.stdout.splitlines(), p.stderr

    def starts(self):
        log = self.data / "pi.log"
        return log.read_text().splitlines() if log.exists() else []

    def events(self, run="r1"):
        return (self.runs / run / "events.jsonl").read_text().splitlines()

    def test_a_run_from_start_to_end(self):
        rc, lines, err = self.attach()
        self.assertEqual(rc, 0, err)
        first, last = json.loads(lines[0]), json.loads(lines[-1])
        self.assertEqual({k: first[k] for k in ("type", "format", "run", "agent")},
                         {"type": "trellis_run", "format": "pi-json", "run": "r1", "agent": "td-g1-s1"})
        self.assertEqual((last["type"], last["code"], last["cancelled"]), ("trellis_exit", 0, False))
        self.assertEqual(json.loads(lines[1]), {"type": "session", "task": "the task"})
        self.assertEqual(len(lines), 1 + 1 + 5 + 1)
        self.assertEqual(lines, self.events())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.starts()[0].split()[1:], ["--mode", "json"])
        # attaching again replays it, starts nothing, and ignores stdin
        rc, again, _ = self.attach(task="another task")
        self.assertEqual((rc, again), (0, lines))
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual((self.runs / "r1" / "task.md").read_text(), "the task")
        self.assertEqual(self.attach(line=len(lines))[1], [lines[-1]])

    def test_a_reader_that_dies_loses_nothing(self):
        p = subprocess.Popen([str(SCRIPT), "attach", "r1", "1", "td-g1"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, env=self.env(lines=20, sleep=0.1))
        p.stdin.write("task")
        p.stdin.close()
        got = [p.stdout.readline().rstrip("\n") for _ in range(4)]
        p.kill()
        p.wait()
        rc, rest, err = self.attach("r1", line=5, task="ignored")
        self.assertEqual(rc, 0, err)
        self.assertEqual(got + rest, self.events())               # no gap, no line twice
        self.assertEqual(len(got + rest), 1 + 1 + 20 + 1)
        self.assertEqual(len(self.starts()), 1)                   # pi started once

    def test_two_attaches_start_a_run_once(self):
        out = []
        ts = [threading.Thread(target=lambda: out.append(self.attach(lines=3))) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual([rc for rc, _, _ in out], [0] * 4)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual({tuple(lines) for _, lines, _ in out}, {tuple(self.events())})

    def test_a_failed_pi_exits_5(self):
        rc, lines, _ = self.attach(exit=3)
        self.assertEqual(rc, 5)
        self.assertEqual(json.loads(lines[-1])["code"], 3)

    def test_a_lost_run_exits_4(self):
        # The container restarting kills the runner and pi at once: no exit record, and no lock holder
        p = subprocess.Popen([str(SCRIPT), "attach", "r1", "1", "td-g1"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=self.env(lines=50, sleep=0.1))
        p.stdin.write("task")
        p.stdin.close()
        p.stdout.readline()
        os.killpg(int((self.runs / "r1" / "pid").read_text()), signal.SIGKILL)
        self.assertEqual(p.wait(10), 4)
        rc, lines, err = self.attach()
        self.assertEqual(rc, 4)
        self.assertIn("run r1 is lost", err)
        self.assertNotEqual(json.loads(lines[-1])["type"], "trellis_exit")
        self.assertEqual(len(self.starts()), 1)                   # a lost run is never started again

    def cancel(self, run="r1"):
        return subprocess.run([str(SCRIPT), "cancel", run], capture_output=True, text=True, env=self.env(),
                              timeout=60)

    def start_long(self, **fake):
        p = subprocess.Popen([str(SCRIPT), "attach", "r1", "1", "td-g1"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, env=self.env(lines=600, sleep=0.1, **fake))
        p.stdin.write("task")
        p.stdin.close()
        p.stdout.readline()
        return p

    def test_cancel(self):
        p = self.start_long()
        self.assertEqual(self.cancel().returncode, 0)
        self.assertEqual(p.wait(15), 5)
        last = json.loads(self.events()[-1])
        self.assertEqual((last["type"], last["cancelled"]), ("trellis_exit", True))
        self.assertEqual(self.cancel().returncode, 0)                    # already ended: left as it is
        self.assertEqual(self.events()[-1], json.dumps(last, separators=(",", ":")))
        self.assertEqual(self.cancel("nope").returncode, 1)

    def test_cancel_escalates(self):
        p = self.start_long(hang=1)
        t0 = time.monotonic()
        self.assertEqual(self.cancel().returncode, 0)
        self.assertEqual(p.wait(30), 5)
        self.assertGreater(time.monotonic() - t0, 9)
        self.assertTrue(json.loads(self.events()[-1])["cancelled"])

    def test_old_runs_are_pruned(self):
        self.assertEqual(self.attach("old", lines=1)[0], 0)
        old = self.runs / "old"
        week_ago = time.time() - 8 * 86400
        os.utime(old, (week_ago, week_ago))
        self.assertEqual(self.attach("new", lines=1)[0], 0)
        self.assertFalse(old.exists())
        self.assertTrue((self.runs / "new").exists())

    def test_refusals(self):
        for args in (["attach", "R1", "1", "a"], ["attach", "r1", "0", "a"], ["attach", "r1", "x", "a"],
                     ["attach", "r1", "1", "A"], ["attach", "r1", "1"], ["attach", "../x", "1", "a"],
                     ["attach", "a" * 33, "1", "a"], ["cancel"], ["cancel", "../x"], ["frob"], []):
            with self.subTest(args=args):
                p = subprocess.run([str(SCRIPT), *args], input="", capture_output=True, text=True, env=self.env(),
                                   timeout=30)
                self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(self.starts(), [])


if __name__ == "__main__":
    unittest.main()
