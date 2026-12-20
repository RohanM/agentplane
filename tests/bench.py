#!/usr/bin/env python3
"""Time trellis's hot commands under the stub harness (tests/support.py).

  python3 tests/bench.py [-n N]

Each run creates a new TrellisEnv, then times: setup (the test copy), up (first), up (again), status,
spawn pi-web, recreate, reload and destroy. Prints the median and range of N runs per command. This is a
local profiling aid, not a test; tests/runner.py ignores it.
"""
import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import TrellisEnv  # noqa: E402


def timed(fn, times, name):
    t = time.perf_counter()
    fn()
    times[name].append((time.perf_counter() - t) * 1000)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=5)
    args = ap.parse_args()
    names = ["setup", "up (first)", "up (again)", "status", "spawn pi-web", "recreate", "reload", "destroy"]
    times = {n: [] for n in names}
    for _ in range(args.n):
        env = None
        t = time.perf_counter()
        try:
            env = TrellisEnv()
            times["setup"].append((time.perf_counter() - t) * 1000)
            timed(lambda: env.run("up", check=True), times, "up (first)")
            timed(lambda: env.run("up", check=True), times, "up (again)")
            timed(lambda: env.run("status", check=True), times, "status")
            timed(lambda: env.run("spawn", "pi-web", "a", check=True), times, "spawn pi-web")
            timed(lambda: env.run("recreate", "a", check=True), times, "recreate")
            timed(lambda: env.run("reload", check=True), times, "reload")
            timed(lambda: env.run("destroy", "a", check=True), times, "destroy")
        finally:
            if env:
                env.cleanup()
    print(f"{'command':14} {'median':>9} {'min':>9} {'max':>9}")
    for n in names:
        xs = times[n]
        print(f"{n:14} {statistics.median(xs):8.1f}ms {min(xs):8.1f}ms {max(xs):8.1f}ms")


if __name__ == "__main__":
    main()
