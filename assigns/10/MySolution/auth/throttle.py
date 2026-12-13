"""Sliding-window limits on attempts and failures.

    wait = throttle.admit([(key, rule), ...])     0.0: admitted, and counted under every key
                                                  > 0: refused; seconds until it would be admitted
    throttle.forgive([(key, rule), ...])          take back the event just counted

A Rule allows `limit` events per `window_seconds` for one key. A key is any
string, such as "signin:client:203.0.113.9". Each key remembers only the
times of its recent events.

Three properties matter for sign-in protection:

- A refused request is not counted. Hammering on a locked key therefore
  cannot extend the lock: it ends, at the latest, one window after the last
  admitted event, whatever arrives in between.
- `admit` checks and counts in one step, under one lock. Requests sent in
  parallel cannot all slip past the check before any of them is counted.
- A failure is counted before the password is checked and forgiven if the
  check succeeds, so the limit holds even for attempts in flight together.

Counters live only in this process and are bounded: keys with no recent
events are dropped, and past `max_keys` the keys unused for longest go first.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    limit: int
    window_seconds: float


Limits = Sequence[tuple[str, Rule]]


class Throttle:

    def __init__(self, *, max_keys: int = 100_000, clock: Callable[[], float] = time.time) -> None:
        self._max_keys = max_keys
        self._clock = clock
        self._lock = threading.Lock()
        self._events: OrderedDict[str, deque[float]] = OrderedDict()    # least recently counted first
        self._longest_window = 0.0

    def admit(self, limits: Limits) -> float:
        """Count one event under every key if every rule allows it; else count nothing."""
        with self._lock:
            now = self._clock()
            wait = max((self._wait(key, rule, now) for key, rule in limits), default=0.0)
            if wait > 0:
                return wait
            for key, rule in limits:
                self._events.setdefault(key, deque()).append(now)
                self._events.move_to_end(key)
                self._longest_window = max(self._longest_window, rule.window_seconds)
            self._bound(now)
            return 0.0

    def forgive(self, limits: Limits) -> None:
        """Remove the newest event of each key (the one `admit` just counted)."""
        with self._lock:
            for key, _rule in limits:
                events = self._events.get(key)
                if events:
                    events.pop()
                    if not events:
                        del self._events[key]

    def wait(self, limits: Limits) -> float:
        """Seconds until `admit` would succeed, without counting anything."""
        with self._lock:
            now = self._clock()
            return max((self._wait(key, rule, now) for key, rule in limits), default=0.0)

    def key_count(self) -> int:
        with self._lock:
            return len(self._events)

    def _wait(self, key: str, rule: Rule, now: float) -> float:
        events = self._events.get(key)
        if not events:
            return 0.0
        while events and now - events[0] >= rule.window_seconds:
            events.popleft()                      # outside the window: no longer counted
        if not events:
            del self._events[key]
            return 0.0
        if len(events) < rule.limit:
            return 0.0
        # Admitted again once enough of the oldest events leave the window.
        return events[len(events) - rule.limit] + rule.window_seconds - now

    def _bound(self, now: float) -> None:
        if len(self._events) <= self._max_keys:
            return
        stale = [key for key, events in self._events.items() if now - events[-1] >= self._longest_window]
        for key in stale:
            del self._events[key]
        while len(self._events) > self._max_keys:
            self._events.popitem(last=False)
