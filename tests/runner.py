#!/usr/bin/env python3
"""Run the unittest suites in tests/test_*.py and orchestration/tests/test_*.py in parallel, one test per job (ADR 0022).

  python3 tests/runner.py [-v] [PATTERN...]   PATTERN: substring of a test id, e.g. agentctl.Spawn

Prints one line per test class (its time is the sum of its tests'), then the failures in full. Exits 1 if anything failed or nothing ran.
"""
import io
import os
import sys
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parent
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


def main(argv):
    verbose = "-v" in argv
    patterns = [a for a in argv if a != "-v"]
    tests = [(c, t) for c, t in test_ids() if not patterns or any(p in t for p in patterns)]
    if not tests:
        print("no tests match", patterns)
        return 1
    workers = min(len(tests), os.cpu_count() or 2, 8)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        per_test = list(ex.map(run_test, [t for _, t in tests]))
    by_class = {}
    for (cid, _), r in zip(tests, per_test):
        by_class.setdefault(cid, []).append(r)
    results = [merge(cid, rs) for cid, rs in by_class.items()]
    failed = [r for r in results if not r["ok"]]
    total = sum(r["run"] for r in results)
    for r in results:
        status = "ok  " if r["ok"] else "FAIL"
        extra = ""
        if r["skipped"]:
            extra += f", {len(r['skipped'])} skipped: {r['skipped'][0]}"
        if r["xfail"]:
            extra += f", {r['xfail']} known bug(s) (expected failure)"
        print(f"  {status} {r['id']} ({r['run']} tests, {r['secs']:.1f}s{extra})")
        if verbose and r["ok"]:
            print(r["detail"])
    for r in failed:
        print(f"\n======== {r['id']}\n{r['detail']}")
    print(f"  {total} tests in {len(results)} classes; {len(failed)} class(es) failed")
    return 1 if failed or total == 0 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
