#!/usr/bin/env python3
"""Run the GC unit suite in reproducible orders and detect process-state leaks."""

import argparse
import faulthandler
import os
from pathlib import Path
import random
import signal
import sys
import unittest


# The slowest single test needs about 45 s on a hosted runner, 65 s on a busy Mac.
TEST_LIMIT_S = 150


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def process_state():
    # Read the umask without retaining a changed value. No environment values
    # enter diagnostics, even on a failure.
    mask = os.umask(0)
    os.umask(mask)
    return (dict(os.environ), os.getcwd(), mask,
            {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGALRM, signal.SIGINT, signal.SIGHUP)})


class StateCheckedResult(unittest.TextTestResult):
    def startTest(self, test):
        self.before = process_state()
        super().startTest(test)
        # A C thread, so it also ends a test that blocks in a system call or
        # holds the interpreter lock, and it leaves SIGALRM to the tests. It
        # prints every stack, which names the test, and exits with status 1.
        faulthandler.dump_traceback_later(TEST_LIMIT_S, exit=True)

    def stopTest(self, test):
        faulthandler.cancel_dump_traceback_later()
        if process_state() != self.before:
            try:
                raise AssertionError("test leaked environment, cwd, umask or signal handlers")
            except AssertionError:
                self.addFailure(test, sys.exc_info())
        super().stopTest(test)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--order", choices=("discovery", "random", "reverse"), required=True)
    parser.add_argument("--seed", type=int, default=32706, help="PRNG seed; only the random order uses it")
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent), pattern="test_docker_image_gc.py")
    tests = list(flatten(suite))
    if args.order == "random":
        random.Random(args.seed).shuffle(tests)
    elif args.order == "reverse":
        tests.reverse()
    print(f"order={args.order} seed={args.seed} tests={len(tests)}", flush=True)
    result = unittest.TextTestRunner(resultclass=StateCheckedResult, verbosity=2, durations=10).run(unittest.TestSuite(tests))
    return int(not result.wasSuccessful())


if __name__ == "__main__":
    sys.exit(main())
