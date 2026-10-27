"""Shared conversion between the host monotonic clock and epoch time."""

import threading
import time


class EpochClock:
    """A process-lifetime mapping from monotonic nanoseconds to epoch ns."""

    def __init__(self) -> None:
        before = time.monotonic_ns()
        epoch_ns = time.time_ns()
        after = time.monotonic_ns()
        self._monotonic_anchor_ns = (before + after) // 2
        self._epoch_anchor_ns = epoch_ns

    @property
    def monotonic_anchor_ns(self) -> int:
        return self._monotonic_anchor_ns

    @property
    def epoch_anchor_ns(self) -> int:
        return self._epoch_anchor_ns

    @property
    def offset_ns(self) -> int:
        return self._epoch_anchor_ns - self._monotonic_anchor_ns

    def to_epoch_ns(self, monotonic_ns: int) -> int:
        return monotonic_ns + self.offset_ns


_epoch_clock: EpochClock | None = None
_epoch_clock_lock = threading.Lock()


def get_epoch_clock() -> EpochClock:
    """Return the shared clock, anchoring it on the first capture source."""
    global _epoch_clock
    if _epoch_clock is None:
        with _epoch_clock_lock:
            if _epoch_clock is None:
                _epoch_clock = EpochClock()
    return _epoch_clock
