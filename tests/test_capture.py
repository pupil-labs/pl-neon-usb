"""Capture lifecycle and data delivery without a writer or physical hardware."""

import queue
import subprocess
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from pupil_labs.neon_usb import AudioBlock, Capture, Frame


class Source:
    def __init__(self, *events):
        self.events = queue.Queue()
        for event in events:
            self.events.put(event)

    def read(self, **kwargs):
        try:
            event = self.events.get(timeout=0.2)
        except queue.Empty:
            raise TimeoutError("Fake source stalled") from None
        if isinstance(event, BaseException):
            raise event
        return event


def make_device(*, audio=True):
    frame = Frame(np.zeros((8, 8, 3), dtype=np.uint8), 2_000_000_000, 0)
    block = AudioBlock(
        samples=np.ones((480, 1), dtype=np.float32),
        time=1_995_000_000,
        sample_rate=48_000,
        index=0,
        sample_index=0,
        dropped_sample_frames=12,
        unknown_loss=True,
    )
    scene = Source(frame)
    microphone = Source(block) if audio else Source()
    device = SimpleNamespace(
        scene=SimpleNamespace(get_frame=scene.read),
        microphone=SimpleNamespace(get_audio_block=microphone.read),
    )
    return device, scene, microphone, frame, block


def assert_no_workers():
    assert not any(
        thread.name in {"neon-scene-capture", "neon-audio-capture"}
        for thread in threading.enumerate()
    )


def test_native_data_and_common_origin_survive_stop_and_drain():
    device, _, _, frame, block = make_device()
    with Capture(device) as capture:
        assert capture.origin_ns == frame.time
        capture.stop()
        events = list(capture)
    assert len(events) == 2
    assert any(event is frame for event in events)
    assert any(event is block for event in events)
    assert block.time - capture.origin_ns == -5_000_000
    assert block.dropped_sample_frames == 12 and block.unknown_loss
    assert_no_workers()


def test_early_exit_joins_workers_and_leaves_device_usable():
    device, scene, _, frame, _ = make_device()
    with Capture(device) as capture:
        next(capture)
    assert_no_workers()
    scene.events.put(frame)
    assert device.scene.get_frame() is frame
    assert list(capture) == []
    capture.close()
    with pytest.raises(RuntimeError, match="cannot be reused"):
        with capture:
            pass


def test_startup_timeout_cleans_up():
    device, *_ = make_device(audio=False)
    with pytest.raises(TimeoutError, match="both start"):
        with Capture(device, startup_timeout=0.01):
            pass
    assert_no_workers()


def test_capture_failure_delivers_queued_events_then_raises():
    device, _, microphone, _, _ = make_device()
    with Capture(device) as capture:
        microphone.events.put(OSError("Disconnected"))
        events = [next(capture), next(capture)]
        assert {type(event) for event in events} == {Frame, AudioBlock}
        with pytest.raises(OSError, match="Disconnected"):
            next(capture)
    assert_no_workers()


def test_full_queue_reports_overflow():
    device, scene, _, frame, _ = make_device()
    with Capture(device, queue_size=2) as capture:
        # Both initial events fill the queue before another frame arrives.
        scene.events.put(frame)
        assert capture._stop.wait(1)
        next(capture)
        next(capture)
        with pytest.raises(BufferError, match="queue full"):
            next(capture)
    assert_no_workers()


def test_consumer_error_cleans_up():
    device, *_ = make_device()
    with pytest.raises(ValueError, match="consumer"), Capture(device) as capture:
        next(capture)
        raise ValueError("consumer")
    assert_no_workers()


def test_capture_adds_no_encoding_imports():
    code = '''
import importlib
import sys
# Base package calibration currently imports neon-recording, which itself
# imports pl-video. Verify that the new capture layer adds no encoding imports.
import pupil_labs.neon_usb.capture as capture
sys.modules["av"] = None
sys.modules["pupil_labs.video"] = None
importlib.reload(capture)
assert "pupil_labs.neon_usb.recording" not in sys.modules
'''
    subprocess.run([sys.executable, "-c", code], check=True)
