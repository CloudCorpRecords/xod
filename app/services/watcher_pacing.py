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
"""
import threading
import time
from typing import Optional


class Pacer:
    def __init__(self, backstop_sec: float, min_interval_sec: float):
        self.backstop_sec = float(backstop_sec)
        self.min_interval_sec = float(min_interval_sec)
        self._last_scan: Optional[float] = None
        self._event_at: Optional[float] = None
        self._lock = threading.Lock()

    def note_event(self, now: Optional[float] = None) -> None:
        """The target window changed (any thread: observers call this)."""
        with self._lock:
            self._event_at = time.time() if now is None else now

    def due(self, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            if self._last_scan is None:
                return True                       # never looked: look now
            since = now - self._last_scan
            if since >= self.backstop_sec:
                return True
            return (self._event_at is not None and self._event_at > self._last_scan
                    and since >= self.min_interval_sec)

    def mark(self, now: Optional[float] = None) -> None:
        """A walk just started; events before it are answered by it."""
        with self._lock:
            self._last_scan = time.time() if now is None else now
            if self._event_at is not None and self._event_at <= self._last_scan:
                self._event_at = None

    def last_scan(self) -> Optional[float]:
        with self._lock:
            return self._last_scan
