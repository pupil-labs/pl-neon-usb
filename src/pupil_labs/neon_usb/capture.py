"""Managed, timestamped scene and microphone capture without encoding."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterator
from types import TracebackType

from typing_extensions import Self

from pupil_labs.neon_usb.audio import AudioBlock
from pupil_labs.neon_usb.device import Device
from pupil_labs.neon_usb.frame import Frame

CAPTURE_STALL_TIMEOUT_S = 2.0


class Capture(Iterator[Frame | AudioBlock]):
    """Yield native scene frames and audio blocks in arrival order.

    Use as a single-use context manager with one consumer. Entry waits for both
    sources and establishes ``origin_ns`` from the first video frame. Original
    epoch timestamps and PCM samples are preserved, including audio before the
    origin and audio loss metadata. Events are not sorted or paired: use their
    timestamps to align them. Playback scheduling is the consumer's responsibility.

    The caller owns the Device and must not read its scene or microphone during
    capture. A full bounded queue raises BufferError rather than silently dropping
    data. Source failures propagate after already queued events are delivered.
    ``stop()`` ends acquisition and allows queued events to drain; context exit
    joins workers and discards remaining events. Neither operation closes Device.
    """

    def __init__(
        self,
        device: Device,
        *,
        queue_size: int = 512,
        startup_timeout: float = 5.0,
    ) -> None:
        if queue_size < 2:
            raise ValueError("queue_size must be at least 2")
        if startup_timeout <= 0:
            raise ValueError("startup_timeout must be positive")
        self._device = device
        self._startup_timeout = startup_timeout
        self._events: queue.Queue[Frame | AudioBlock] = queue.Queue(maxsize=queue_size)
        self._failures: queue.Queue[BaseException] = queue.Queue()
        self._stop = threading.Event()
        self._ready = [threading.Event(), threading.Event()]
        self._threads: list[threading.Thread] = []
        self._entered = False
        self._closed = False
        self._origin_ns: int | None = None

    @property
    def origin_ns(self) -> int:
        """Epoch timestamp of the first video frame, available after entry."""
        if self._origin_ns is None:
            raise RuntimeError("Capture has not received its first video frame")
        return self._origin_ns

    def __enter__(self) -> Self:
        if self._entered:
            raise RuntimeError("Capture cannot be reused")
        self._entered = True
        try:
            scene = self._device.scene
            microphone = self._device.microphone
            readers: tuple[Callable[[], Frame | AudioBlock], ...] = (
                scene.get_frame,
                lambda: microphone.get_audio_block(timeout=CAPTURE_STALL_TIMEOUT_S),
            )
            for index, read in enumerate(readers):
                thread = threading.Thread(
                    target=self._capture,
                    args=(index, read),
                    name=("neon-scene-capture", "neon-audio-capture")[index],
                )
                thread.start()
                self._threads.append(thread)
            deadline = time.monotonic() + self._startup_timeout
            while not all(ready.is_set() for ready in self._ready):
                self._raise_failure()
                if self._stop.is_set():
                    raise RuntimeError("Capture stopped during startup")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Camera and microphone did not both start in time")
                self._stop.wait(0.01)
            self._raise_failure()
            return self
        except BaseException:
            self.close()
            raise

    def _capture(self, index: int, read: Callable[[], Frame | AudioBlock]) -> None:
        try:
            while not self._stop.is_set():
                payload = read()
                if self._stop.is_set():
                    return
                if index == 0 and self._origin_ns is None:
                    self._origin_ns = payload.time
                try:
                    self._events.put_nowait(payload)
                except queue.Full:
                    raise BufferError(
                        "Capture queue full; consumer cannot keep up"
                    ) from None
                self._ready[index].set()
        except BaseException as exc:
            if not self._stop.is_set():
                self._failures.put(exc)
                self.stop()

    def _raise_failure(self) -> None:
        try:
            failure = self._failures.get_nowait()
        except queue.Empty:
            return
        raise failure

    def __next__(self) -> Frame | AudioBlock:
        if not self._entered:
            raise RuntimeError("Use Capture as a context manager")
        while not self._closed:
            try:
                return self._events.get(timeout=0.1)
            except queue.Empty:
                if self._stop.is_set():
                    self._raise_failure()
                    raise StopIteration from None
        raise StopIteration

    def stop(self) -> None:
        """Request a stop from any thread; queued events remain available."""
        self._stop.set()

    def close(self) -> None:
        """Stop and join capture workers, leaving the caller's Device open."""
        self.stop()
        for thread in self._threads:
            thread.join(timeout=CAPTURE_STALL_TIMEOUT_S + 1)
        if any(thread.is_alive() for thread in self._threads):
            raise RuntimeError("Capture threads did not stop within 3 seconds")
        self._closed = True
        while not self._events.empty():
            self._events.get_nowait()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
