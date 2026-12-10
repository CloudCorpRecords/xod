"""
One autorelease pool per batch of macOS calls, drained when the batch ends.

Why this exists (2026-12-10): the backend had no autorelease pool anywhere.
PyObjC worker threads calling Accessibility / AppKit / Quartz without a pool
leak every autoreleased CF/NS object those calls return. With the Grok Bot
watcher walking a full accessibility tree every 5 seconds and the Muse
watcher bursting on window changes, the backend reached a 40.3 GB physical
footprint (146 million live allocations, 38 GB swapped) in 17.6 hours on a
16 GB machine, and a fresh launch re-grew at about 52 MB a minute. The same
work inside a pool is flat: measured on that machine, ten batches of
NSWorkspace + CGWindowList work grew 33.2 -> 52.3 MB with no pool and stayed
at 33.1 MB with one (tests/smoke/run_leak_fix_test.py keeps that regression).

The contract: every entry point that touches PyObjC in a batch -- a watcher
scan, a desktop tree walk, a clipboard read, a run-loop turn -- runs inside
autorelease_pool(), usually via the @pooled decorator. Values a batch returns
are safe: PyObjC retains the objects it hands to Python, so draining the pool
releases only the temporaries the frameworks autoreleased along the way
(verified live with real AX elements, arrays and titles used after a drain).

Off macOS, or when PyObjC is missing, this is a no-op context manager, so the
same code runs unchanged on Windows and Linux. Sync functions only: a pool
must never be held across an await, because the event loop thread would drain
temporaries belonging to whatever else ran meanwhile.
"""
import contextlib
import functools
import sys

_objc = None
_tried = False


def _load():
    global _objc, _tried
    if not _tried:
        _tried = True
        if sys.platform == "darwin":
            try:
                import objc
                _objc = objc
            except Exception:
                _objc = None
    return _objc


@contextlib.contextmanager
def autorelease_pool():
    """Drain one batch's autoreleased macOS objects when the batch ends."""
    objc = _load()
    if objc is None:
        yield
        return
    with objc.autorelease_pool():
        yield


def pooled(fn):
    """Run a sync function inside one autorelease pool (see module docstring)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with autorelease_pool():
            return fn(*args, **kwargs)
    return wrapper
