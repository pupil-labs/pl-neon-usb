from types import SimpleNamespace

import pytest

from pupil_labs.neon_usb.cameras.backend import (
    MAX_INVALID_UVC_STARTUP_FRAMES,
    UVCBackend,
)
from pupil_labs.neon_usb.clock import EpochClock


class FakeCapture:
    def __init__(self, timestamps: list[float]) -> None:
        self.timestamps = iter(timestamps)
        self.calls = 0

    def get_frame(self, timeout: float):
        self.calls += 1
        return SimpleNamespace(
            timestamp=next(self.timestamps),
            img=object(),
            index=self.calls,
        )


def make_backend(timestamps: list[float]) -> UVCBackend:
    backend = UVCBackend.__new__(UVCBackend)
    backend._uvc_capture = FakeCapture(timestamps)
    backend._epoch_clock = EpochClock()
    backend._has_valid_timestamp = False
    backend._invalid_startup_frames = 0
    return backend


def test_zero_uvc_warmup_frame_is_skipped() -> None:
    backend = make_backend([0.0, 12.5])

    frame = backend.get_frame()

    assert backend._uvc_capture.calls == 2
    assert frame.index == 2
    assert frame.time == backend._epoch_clock.to_epoch_ns(12_500_000_000)


def test_repeated_invalid_uvc_timestamps_fail_after_bounded_warmup() -> None:
    backend = make_backend([0.0] * (MAX_INVALID_UVC_STARTUP_FRAMES + 1))

    with pytest.raises(OSError, match="invalid timestamp"):
        backend.get_frame()

    assert backend._uvc_capture.calls == MAX_INVALID_UVC_STARTUP_FRAMES + 1
