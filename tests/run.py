"""Runs every test in its own process, many at a time. They mostly wait, so this is quick and fair.

    python tests/run.py                  all tests
    python tests/run.py Resume Limit     only tests with "Resume" or "Limit" in their full name
"""
import os
import subprocess
import sys
import time
import unittest
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent


def every_test(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from every_test(item)
        else:
            yield item.id()


def run(test):
    began = time.time()
    try:
        done = subprocess.run([sys.executable, "-m", "unittest", test], cwd=HOME, capture_output=True, text=True, timeout=60)
        return test, done.returncode == 0, done.stderr, time.time() - began
    except subprocess.TimeoutExpired:
        return test, False, "still running after 60 seconds", 60


def main():
    sys.path.insert(0, str(HOME))
    from twolane import windows

    setting = windows.read()            # no test may change it
    wanted = sys.argv[1:] or [""]
    tests = [test for test in every_test(unittest.defaultTestLoader.discover(str(HOME / "tests"), top_level_dir=str(HOME))) if any(word in test for word in wanted)]
    groups, failures = defaultdict(list), []
    with ThreadPoolExecutor(min(12, os.cpu_count() or 4)) as pool:
        for test, passed, output, seconds in pool.map(run, tests):
            groups[test.split(".")[-2]].append((seconds, test.split(".")[-1], passed))
            if not passed:
                failures.append((test, output))
    for group, results in groups.items():
        slowest = max(results)
        print(f"{group:18} {sum(r[2] for r in results):3} of {len(results):3} passed   slowest {slowest[0]:4.1f} s  {slowest[1]}")
    for test, output in failures:
        print(f"\nFAILED {test}\n{output}")
    print(f"{len(tests) - len(failures)} of {len(tests)} tests passed.")
    if windows.read() != setting:
        print(f"The proxy setting of Windows has changed meanwhile, from {setting} to {windows.read()}.")
        return True
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
