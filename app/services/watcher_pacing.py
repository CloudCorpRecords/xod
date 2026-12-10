"""
How often a card watcher may walk another app's accessibility tree.

2026-12-10: three watchers walked full trees on fixed short timers (Grok Bot
every 5s, Muse chat options every 5s, Muse cards in observer bursts that
could land every couple of seconds on a busy app), and with no autorelease
pool draining the calls (services/objc_pool.py) the backend leaked to a
40.3 GB footprint. The pool stops the leak; this stops the pointless work:
a tree walk is hundreds of cross-process calls, and doing one when nothing
changed buys nothing.

One Pacer per watcher: the operating system says when the target window
changed (note_event), a slow backstop covers a missed event, and a minimum
interval coalesces a storm of events into one walk. The trade is stated
plainly: a card that appears right after a walk waits out the minimum
interval (seconds), and a card no event ever announced waits for the
backstop (tens of seconds) instead of the old 5. In exchange an idle
machine walks each tree about once a minute instead of twelve times.

Round 2, same day: on a BUSY app "an event happened" is always true (the
Muse observer fired 11,245 times in the four-hour soak), so event pacing
alone still walked at the minimum interval all day. A pacer may now also
ask the tree to SETTLE: after an event, the walk waits for a quiet beat
with no new event, which is when a card or widget has finished rendering
anyway. A tree that never goes quiet is still walked once the first
unanswered event is max_event_delay_sec old, so nothing waits unbounded.
"""
import threading
import time
from typing import Optional


class Pacer:
    def __init__(self, backstop_sec: float, min_interval_sec: float,
                 settle_sec: float = 0.0, max_event_delay_sec: Optional[float] = None):
        self.backstop_sec = float(backstop_sec)
        self.min_interval_sec = float(min_interval_sec)
        self.settle_sec = float(settle_sec)
        self.max_event_delay_sec = (None if max_event_delay_sec is None
                                    else float(max_event_delay_sec))
        self._last_scan: Optional[float] = None
        self._event_at: Optional[float] = None
        self._first_event_at: Optional[float] = None
        self._lock = threading.Lock()

    def note_event(self, now: Optional[float] = None) -> None:
        """The target window changed (any thread: observers call this)."""
        with self._lock:
            self._event_at = time.time() if now is None else now
            if self._first_event_at is None:
                self._first_event_at = self._event_at

    def due(self, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            if self._last_scan is None:
                return True                       # never looked: look now
            since = now - self._last_scan
            if since >= self.backstop_sec:
                return True
            if (self._event_at is None or self._event_at <= self._last_scan
                    or since < self.min_interval_sec):
                return False
            if self.settle_sec and now - self._event_at < self.settle_sec:
                # Still changing. Wait for the quiet beat, unless the first
                # unanswered change has already waited its whole allowance.
                return (self.max_event_delay_sec is not None
                        and self._first_event_at is not None
                        and now - self._first_event_at >= self.max_event_delay_sec)
            return True

    def mark(self, now: Optional[float] = None) -> None:
        """A walk just started; events before it are answered by it."""
        with self._lock:
            self._last_scan = time.time() if now is None else now
            if self._event_at is not None and self._event_at <= self._last_scan:
                self._event_at = None
                self._first_event_at = None

    def last_scan(self) -> Optional[float]:
        with self._lock:
            return self._last_scan
