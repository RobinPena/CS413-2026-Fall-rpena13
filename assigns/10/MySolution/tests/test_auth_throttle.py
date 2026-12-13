"""The sliding-window throttle (auth/throttle.py): limits, how a lock ends,
and why hammering on a locked key cannot extend it. A hand-moved clock
crosses the windows; nothing sleeps.
"""
from __future__ import annotations

import threading
import unittest

from MySolution.auth.throttle import Rule, Throttle

from .auth_support import FakeClock

FIVE_PER_QUARTER_HOUR = Rule(5, 900)


class ThrottleTestCase(unittest.TestCase):

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.throttle = Throttle(clock=self.clock)

    def admit(self, key: str = "k", rule: Rule = FIVE_PER_QUARTER_HOUR) -> float:
        return self.throttle.admit([(key, rule)])


class WindowTests(ThrottleTestCase):

    def test_the_limit_is_admitted_and_the_next_is_refused(self):
        self.assertEqual([self.admit() for _ in range(5)], [0.0] * 5)
        self.assertEqual(self.admit(), 900)

    def test_the_wait_is_until_the_oldest_event_leaves_the_window(self):
        for _ in range(5):
            self.admit()
            self.clock.advance(60)                 # events at 0, 60, 120, 180, 240 s
        self.assertEqual(self.admit(), 600)        # now 300 s: the first event leaves at 900 s
        self.clock.advance(599)
        self.assertEqual(self.admit(), 1)
        self.clock.advance(1)
        self.assertEqual(self.admit(), 0.0)        # one slot opened
        self.assertEqual(self.admit(), 60)         # the next opens when the second event leaves

    def test_keys_are_independent(self):
        for _ in range(5):
            self.admit("a")
        self.assertGreater(self.admit("a"), 0)
        self.assertEqual(self.admit("b"), 0.0)

    def test_wait_reports_without_counting(self):
        for _ in range(4):
            self.admit()
        for _ in range(10):
            self.assertEqual(self.throttle.wait([("k", FIVE_PER_QUARTER_HOUR)]), 0.0)
        self.assertEqual(self.admit(), 0.0)
        self.assertEqual(self.throttle.wait([("k", FIVE_PER_QUARTER_HOUR)]), 900)


    def test_events_outside_the_window_are_forgotten(self):
        # A key remembers only its recent events: an old burst leaves nothing
        # behind, neither a number to wait nor a key held in memory.
        limits = [("k", FIVE_PER_QUARTER_HOUR)]
        for _ in range(5):
            self.admit()
        self.assertEqual(self.throttle.key_count(), 1)
        self.clock.advance(901)                    # the whole burst is now outside the window
        self.assertEqual(self.throttle.wait(limits), 0.0)      # nothing to wait, and never less than nothing
        self.assertEqual(self.throttle.key_count(), 0)
        # The key starts over: a full limit is admitted again, then the next is refused.
        self.assertEqual([self.admit() for _ in range(5)], [0.0] * 5)
        self.assertEqual(self.admit(), 900)
        # A busy key holds one window's worth of events, however long it has been in use.
        for _ in range(50):
            self.clock.advance(901)
            self.assertEqual([self.admit() for _ in range(5)], [0.0] * 5)
        self.assertEqual(len(self.throttle._events["k"]), 5)


class LockCannotBeExtendedTests(ThrottleTestCase):

    def test_refused_requests_are_not_counted(self):
        for _ in range(5):
            self.admit()
        # An attacker hammers on the locked key for the whole window.
        for _ in range(900):
            self.assertGreater(self.admit(), 0)
            self.clock.advance(1)
        # The lock ended exactly one window after the last admitted event.
        self.assertEqual(self.admit(), 0.0)

    def test_the_longest_possible_lock_is_one_window(self):
        for _ in range(5):
            self.admit()
        waits = []
        for _ in range(2000):
            waits.append(self.admit())
            self.clock.advance(0.5)
        self.assertLessEqual(max(waits), 900)
        self.assertEqual(waits[0], 900)
        self.assertIn(0.0, waits)                  # and it did end while being hammered


class AllOrNothingTests(ThrottleTestCase):

    def test_nothing_is_counted_when_any_key_refuses(self):
        tight, loose = Rule(1, 900), Rule(100, 900)
        self.assertEqual(self.throttle.admit([("tight", tight), ("loose", loose)]), 0.0)
        for _ in range(50):
            self.assertEqual(self.throttle.admit([("tight", tight), ("loose", loose)]), 900)
        # "loose" was counted once, not 51 times: 99 more are admitted.
        self.assertEqual([self.throttle.admit([("loose", loose)]) for _ in range(99)], [0.0] * 99)
        self.assertGreater(self.throttle.admit([("loose", loose)]), 0)

    def test_the_wait_is_the_longest_of_the_refusing_keys(self):
        short, long = Rule(1, 60), Rule(1, 3600)
        self.throttle.admit([("short", short), ("long", long)])
        self.assertEqual(self.throttle.admit([("short", short), ("long", long)]), 3600)

    def test_forgive_takes_back_exactly_the_last_event(self):
        limits = [("pair", FIVE_PER_QUARTER_HOUR), ("account", Rule(100, 3600))]
        for _ in range(4):
            self.throttle.admit(limits)            # four failures
        for _ in range(20):                        # twenty successes: counted, then forgiven
            self.assertEqual(self.throttle.admit(limits), 0.0)
            self.throttle.forgive(limits)
        self.assertEqual(self.throttle.admit(limits), 0.0)      # the fifth failure
        self.assertGreater(self.throttle.admit(limits), 0)


class ParallelTests(ThrottleTestCase):

    def test_requests_sent_together_cannot_all_pass_the_check(self):
        barrier = threading.Barrier(50)
        admitted = []

        def attempt():
            barrier.wait()
            admitted.append(self.admit() == 0.0)

        threads = [threading.Thread(target=attempt) for _ in range(50)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(sum(admitted), 5)


class MemoryBoundTests(unittest.TestCase):

    def test_stale_keys_are_dropped_first_then_the_least_recently_used(self):
        clock = FakeClock()
        throttle = Throttle(max_keys=100, clock=clock)
        rule = Rule(5, 900)
        for number in range(100):
            throttle.admit([(f"old-{number}", rule)])
        clock.advance(901)                         # every one of them is now outside its window
        throttle.admit([("new", rule)])
        self.assertEqual(throttle.key_count(), 1)
        for number in range(500):                  # a flood of fresh keys stays bounded
            throttle.admit([(f"flood-{number}", rule)])
        self.assertEqual(throttle.key_count(), 100)


if __name__ == "__main__":
    unittest.main()
