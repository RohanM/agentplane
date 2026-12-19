#!/usr/bin/env python3
"""Run the unittest suites in tests/test_*.py and orchestration/tests/test_*.py in parallel, one test per job (ADR 0022).

  python3 tests/runner.py [-v] [-j N] [--strict] [PATTERN...]   PATTERN: substring of a test id, e.g. agentctl.Spawn
    -j N       N tests at a time (default: AP_TEST_JOBS, else the number of CPUs, at most 8)
    --strict   a skipped test is a failure (CI: a missing binary or tool must not pass unseen)

Prints one line per test class (its time is the sum of its tests'), then the failures in full. Exits 1 if anything failed or nothing ran.
Longest first: each test's time is kept in tmp/test-cache/durations.json (gitignored), and the slowest start
first, so a long test doesn't start last and leave the other workers idle. Tests with no time recorded
(a new test, or a fresh checkout) start before them, last file first (the orchestrator's tests, the slowest,
are in the last files). The order changes only when tests run, never what they check.
"""
import io
import json
import os
import sys
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parent
DURATIONS = TESTS.parent / "tmp" / "test-cache" / "durations.json"
# agentplane's tests, then orchestration's (ADR 0028), which use the same support module and stubs.
TEST_DIRS = [TESTS, TESTS.parent / "orchestration" / "tests"]
for d in reversed(TEST_DIRS):
    sys.path.insert(0, str(d))


def test_ids():
    """[(class id, test id)] for every test, in file order."""
    loader = unittest.TestLoader()
    out = []

    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                out.append((f"{type(t).__module__}.{type(t).__qualname__}", t.id()))
    for f in [f for d in TEST_DIRS for f in sorted(d.glob("test_*.py"))]:
        walk(loader.loadTestsFromName(f.stem))
    return out


def run_test(tid):
    start = time.monotonic()
    buf = io.StringIO()
    r = unittest.TextTestRunner(stream=buf, verbosity=0).run(unittest.TestLoader().loadTestsFromName(tid))
    return {"run": r.testsRun, "ok": r.wasSuccessful(), "skipped": [why for _, why in r.skipped],
            "xfail": len(r.expectedFailures), "detail": buf.getvalue(), "secs": time.monotonic() - start}


def merge(cid, results):
    return {"id": cid, "run": sum(r["run"] for r in results), "ok": all(r["ok"] for r in results),
            "skipped": [w for r in results for w in r["skipped"]], "xfail": sum(r["xfail"] for r in results),
            "detail": "".join(r["detail"] for r in results if not r["ok"]),
            "secs": sum(r["secs"] for r in results)}


def load_durations():
    try:
        d = json.loads(DURATIONS.read_text())
        return {k: float(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_durations(old, tests, per_test):
    new = {**old, **{t: round(r["secs"], 3) for (_, t), r in zip(tests, per_test) if r["run"]}}
    try:
        DURATIONS.parent.mkdir(parents=True, exist_ok=True)
        tmp = DURATIONS.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(new, indent=0, sort_keys=True))
        tmp.replace(DURATIONS)
    except OSError:
        pass   # only an optimisation


def schedule(tests, durations):
    """The order to start TESTS in: unknown durations first (last file first), then slowest first."""
    n = len(tests)
    return sorted(range(n), key=lambda i: (tests[i][1] in durations, -durations.get(tests[i][1], 0), n - i))


def main(argv):
    verbose = "-v" in argv
    strict = "--strict" in argv
    argv = [a for a in argv if a not in ("-v", "--strict")]
    jobs = os.environ.get("AP_TEST_JOBS", "")
    if "-j" in argv:
        i = argv.index("-j")
        jobs = argv[i + 1] if i + 1 < len(argv) else ""
        del argv[i:i + 2]
    if jobs and not (jobs.isdigit() and int(jobs) > 0):
        print("runner: -j and AP_TEST_JOBS take a positive number")
        return 1
    patterns = argv
    tests = [(c, t) for c, t in test_ids() if not patterns or any(p in t for p in patterns)]
    if not tests:
        print("no tests match", patterns)
        return 1
    workers = min(len(tests), int(jobs) if jobs else min(os.cpu_count() or 2, 8))
    durations = load_durations()
    order = schedule(tests, durations)
    per_test = [None] * len(tests)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for i, r in zip(order, ex.map(run_test, [tests[i][1] for i in order])):
            per_test[i] = r
    save_durations(durations, tests, per_test)
    by_class = {}
    for (cid, _), r in zip(tests, per_test):
        by_class.setdefault(cid, []).append(r)
    results = [merge(cid, rs) for cid, rs in by_class.items()]
    failed = [r for r in results if not r["ok"] or (strict and r["skipped"])]
    total = sum(r["run"] for r in results)
    for r in results:
        status = "FAIL" if r in failed else "ok  "
        extra = ""
        if r["skipped"]:
            extra += f", {len(r['skipped'])} skipped: {r['skipped'][0]}"
        if r["xfail"]:
            extra += f", {r['xfail']} known bug(s) (expected failure)"
        print(f"  {status} {r['id']} ({r['run']} tests, {r['secs']:.1f}s{extra})")
        if verbose and r["ok"]:
            print(r["detail"])
    for r in failed:
        print(f"\n======== {r['id']}\n{r['detail'] or 'skipped (--strict): ' + '; '.join(dict.fromkeys(r['skipped']))}")
    print(f"  {total} tests in {len(results)} classes; {len(failed)} class(es) failed")
    return 1 if failed or total == 0 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
