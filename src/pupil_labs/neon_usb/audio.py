"""Capture timestamped audio from the Neon microphone."""

from __future__ import annotations

import importlib
import math
import platform
import queue
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import numpy as np
import numpy.typing as npt
from typing_extensions import Self

from pupil_labs.neon_usb.clock import EpochClock, get_epoch_clock

NEON_SCENE_AUDIO_NAME = "Neon Scene Camera v1"
DEFAULT_BLOCKSIZE = 480
DEFAULT_QUEUE_SIZE = 64
MAX_CALLBACK_FRAMES = 16_384
STARTUP_TIMEOUT_S = 2.0
CLOCK_CALIBRATION_SAMPLES = 32
CALLBACK_CALIBRATION_TIMEOUT_S = 2.0
MAX_CLOCK_UNCERTAINTY_NS = 5_000_000
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class AudioCaptureError(RuntimeError):
    """Base error for microphone capture failures."""


class AudioDeviceNotFoundError(AudioCaptureError):
    """No uniquely identifiable Neon microphone was found."""


class AudioTimingError(AudioCaptureError):
    """Capture timestamps could not be mapped reliably to the host clock."""


@dataclass(frozen=True)
class AudioBlock:
    """Owned PCM samples with the epoch timestamp of their first sample."""

    samples: npt.NDArray[np.float32]
    time: int
    sample_rate: int
    index: int
    sample_index: int
    dropped_sample_frames: int = 0
    unknown_loss: bool = False
    timing_uncertainty_ns: int = 0

    @property
    def channels(self) -> int:
        return int(self.samples.shape[1])

    @property
    def sample_frames(self) -> int:
        return int(self.samples.shape[0])


def _normalize_device_name(name: str) -> str:
    return _NON_ALNUM_RE.sub(" ", name.casefold()).strip()


def _has_neon_device_name(name: str) -> bool:
    device_tokens = _normalize_device_name(name).split()
    expected_tokens = _normalize_device_name(NEON_SCENE_AUDIO_NAME).split()
    window_size = len(expected_tokens)
    return any(
        device_tokens[index : index + window_size] == expected_tokens
        for index in range(len(device_tokens) - window_size + 1)
    )


def _preferred_host_apis() -> tuple[str, ...]:
    system = platform.system()
    if system == "Linux":
        return ("alsa", "pipewire", "pulse", "jack")
    if system == "Darwin":
        return ("core audio",)
    if system == "Windows":
        return (
            "windows wasapi",
            "wasapi",
            "windows wdm ks",
            "windows directsound",
            "windows mme",
        )
    return ()


def _find_neon_input(sd_module: Any) -> tuple[int, dict[str, Any]]:
    devices = sd_module.query_devices()
    host_apis = sd_module.query_hostapis()
    candidates = []
    for index, device_info in enumerate(devices):
        if device_info["max_input_channels"] < 1:
            continue
        host_api_index = device_info["hostapi"]
        if _has_neon_device_name(str(device_info["name"])):
            candidates.append((
                index,
                device_info,
                str(host_apis[host_api_index]["name"]),
            ))

    for preferred_api in _preferred_host_apis():
        preferred_candidates = [
            candidate
            for candidate in candidates
            if preferred_api in _normalize_device_name(candidate[2])
        ]
        if preferred_candidates:
            candidates = preferred_candidates
            break

    if len(candidates) != 1:
        raise AudioDeviceNotFoundError(
            "Expected exactly one PortAudio input whose name matches "
            f"{NEON_SCENE_AUDIO_NAME!r}; "
            f"found {len(candidates)}"
        )
    index, device_info, _ = candidates[0]
    return index, device_info


class _StreamClockMapper:
    def __init__(
        self,
        stream_times: npt.NDArray[np.float64],
        monotonic_times_ns: npt.NDArray[np.float64],
        round_trips_ns: npt.NDArray[np.float64],
        epoch_clock: EpochClock,
    ) -> None:
        self.epoch_clock = epoch_clock
        stream_values = stream_times
        monotonic_values = monotonic_times_ns
        centered_stream = stream_values - float(stream_values.mean())
        centered_monotonic = monotonic_values - float(monotonic_values.mean())
        denominator = float(np.dot(centered_stream, centered_stream))
        if not math.isfinite(denominator) or denominator <= 0:
            raise AudioTimingError("PortAudio stream clock did not advance")

        self.slope_ns_per_second = float(
            np.dot(centered_stream, centered_monotonic) / denominator
        )
        self.intercept_ns = float(
            monotonic_values.mean() - self.slope_ns_per_second * stream_values.mean()
        )
        self._last_slope_observation: tuple[float, float] | None = None
        self._slope_measurements: deque[float] = deque(maxlen=31)
        residuals = monotonic_values - (
            self.slope_ns_per_second * stream_values + self.intercept_ns
        )
        residual_uncertainty = float(np.percentile(np.abs(residuals), 95))
        call_uncertainty = float(np.percentile(round_trips_ns, 5)) / 2
        self.uncertainty_ns = int(
            math.ceil(max(residual_uncertainty, call_uncertainty))
        )

        if (
            not math.isfinite(self.slope_ns_per_second)
            or self.slope_ns_per_second <= 0
            or self.uncertainty_ns > MAX_CLOCK_UNCERTAINTY_NS
        ):
            raise AudioTimingError(
                "Could not calibrate the PortAudio clock with sufficient confidence "
                f"(uncertainty={self.uncertainty_ns} ns)"
            )

    def to_epoch_ns(self, stream_time: float) -> int:
        if not math.isfinite(stream_time):
            raise AudioTimingError("PortAudio supplied an invalid ADC timestamp")
        monotonic_ns = int(
            round(self.slope_ns_per_second * stream_time + self.intercept_ns)
        )
        return self.epoch_clock.to_epoch_ns(monotonic_ns)

    def observe(self, stream_time: float, monotonic_ns: float) -> None:
        if not math.isfinite(stream_time) or not math.isfinite(monotonic_ns):
            return
        previous = self._last_slope_observation
        if previous is None:
            self._last_slope_observation = (stream_time, monotonic_ns)
            return
        if stream_time - previous[0] < 0.9:
            return
        self._last_slope_observation = (stream_time, monotonic_ns)

        measured_slope = (monotonic_ns - previous[1]) / (stream_time - previous[0])
        if not 0.98e9 <= measured_slope <= 1.02e9:
            return
        self._slope_measurements.append(measured_slope)
        if len(self._slope_measurements) < 3:
            return

        target_slope = float(np.median(self._slope_measurements))
        updated_slope = (
            self.slope_ns_per_second + (target_slope - self.slope_ns_per_second) * 0.05
        )
        mapped_now = self.slope_ns_per_second * stream_time + self.intercept_ns
        self.slope_ns_per_second = updated_slope
        self.intercept_ns = mapped_now - updated_slope * stream_time


class Microphone:
    """Capture PCM from the unique Neon scene-camera microphone endpoint.

    Discovery matches the PortAudio endpoint name and prefers the native host
    API for the current operating system. Hardware validation is still needed
    on each platform.
    """

    def __init__(
        self,
        *,
        sample_rate: int | None = None,
        channels: int | None = None,
        blocksize: int = DEFAULT_BLOCKSIZE,
        queue_size: int = DEFAULT_QUEUE_SIZE,
        startup_timeout: float = STARTUP_TIMEOUT_S,
        _sounddevice: Any = None,
    ) -> None:
        if queue_size < 1:
            raise ValueError("queue_size must be positive")
        if startup_timeout <= 0:
            raise ValueError("startup_timeout must be positive")

        if _sounddevice is None:
            try:
                _sounddevice = importlib.import_module("sounddevice")
            except ImportError as exc:
                raise AudioCaptureError(
                    "Install the 'audio' extra to capture microphone audio"
                ) from exc

        self._sd = _sounddevice
        self._epoch_clock = get_epoch_clock()
        self._ready_slots: queue.Queue[int] = queue.Queue(maxsize=queue_size)
        self._free_slots: queue.Queue[int] = queue.Queue(maxsize=queue_size)
        self._terminal_event = threading.Event()
        self._terminal_error: BaseException | None = None
        self._closed = False
        self._stream_closed = False
        self._block_index = 0
        self._sample_index = 0
        self._last_block_time_ns: int | None = None
        self._pending_dropped_frames = 0
        self._pending_unknown_loss = False
        self._calibration_stream_times = np.zeros(
            CLOCK_CALIBRATION_SAMPLES, dtype=np.float64
        )
        self._calibration_monotonic_ns = np.zeros(
            CLOCK_CALIBRATION_SAMPLES, dtype=np.float64
        )
        self._calibration_round_trips_ns = np.zeros(
            CLOCK_CALIBRATION_SAMPLES, dtype=np.float64
        )
        self._calibration_count = 0
        self._calibration_ready = threading.Event()
        self._device_index, device_info = _find_neon_input(self._sd)
        self.device_name = str(device_info["name"])
        self.channels = (
            min(2, int(device_info["max_input_channels"]))
            if channels is None
            else channels
        )
        if self.channels < 1 or self.channels > int(device_info["max_input_channels"]):
            raise ValueError("channels must be supported by the Neon microphone")
        if blocksize < 0:
            raise ValueError("blocksize cannot be negative")
        self.sample_rate = self._select_sample_rate(sample_rate, device_info)
        self._slot_samples = np.empty(
            (queue_size, MAX_CALLBACK_FRAMES, self.channels), dtype=np.float32
        )
        self._slot_frames = np.zeros(queue_size, dtype=np.int32)
        self._slot_adc_times = np.zeros(queue_size, dtype=np.float64)
        self._slot_callback_times = np.zeros(queue_size, dtype=np.float64)
        self._slot_callback_monotonic_ns = np.zeros(queue_size, dtype=np.float64)
        self._slot_dropped_frames = np.zeros(queue_size, dtype=np.int64)
        self._slot_unknown_loss = np.zeros(queue_size, dtype=np.bool_)
        for slot_index in range(queue_size):
            self._free_slots.put_nowait(slot_index)
        self.device = self._device_index
        self._stream = self._sd.InputStream(
            device=self._device_index,
            samplerate=self.sample_rate,
            channels=self.channels,
            dtype="float32",
            blocksize=blocksize,
            callback=self._audio_callback,
            finished_callback=self._stream_finished,
        )
        try:
            self._stream.start()
            try:
                self._clock_mapper = self._calibrate_from_stream_clock()
            except self._sd.PortAudioError:
                self._clock_mapper = self._calibrate_from_callback_clock(
                    startup_timeout
                )
        except BaseException:
            self._stop_stream()
            self._closed = True
            raise

    def _calibrate_from_stream_clock(self) -> _StreamClockMapper:
        stream_times = np.zeros(CLOCK_CALIBRATION_SAMPLES, dtype=np.float64)
        monotonic_times_ns = np.zeros(CLOCK_CALIBRATION_SAMPLES, dtype=np.float64)
        round_trips_ns = np.zeros(CLOCK_CALIBRATION_SAMPLES, dtype=np.float64)
        for index in range(CLOCK_CALIBRATION_SAMPLES):
            before_ns = time.monotonic_ns()
            stream_times[index] = float(self._stream.time)
            after_ns = time.monotonic_ns()
            monotonic_times_ns[index] = (before_ns + after_ns) / 2
            round_trips_ns[index] = after_ns - before_ns
            threading.Event().wait(0.005)
        return _StreamClockMapper(
            stream_times,
            monotonic_times_ns,
            round_trips_ns,
            self._epoch_clock,
        )

    def _calibrate_from_callback_clock(self, timeout: float) -> _StreamClockMapper:
        if not self._calibration_ready.wait(
            min(timeout, CALLBACK_CALIBRATION_TIMEOUT_S)
        ):
            raise AudioTimingError("Timed out calibrating the callback audio clock")
        count = self._calibration_count
        return _StreamClockMapper(
            self._calibration_stream_times[:count].copy(),
            self._calibration_monotonic_ns[:count].copy(),
            self._calibration_round_trips_ns[:count].copy(),
            self._epoch_clock,
        )

    def _select_sample_rate(
        self,
        requested_rate: int | None,
        device_info: dict[str, Any],
    ) -> int:
        candidates = (
            [requested_rate]
            if requested_rate is not None
            else [48_000, int(device_info["default_samplerate"])]
        )
        for rate in dict.fromkeys(candidates):
            try:
                self._sd.check_input_settings(
                    device=self._device_index,
                    channels=self.channels,
                    dtype="float32",
                    samplerate=rate,
                )
            except (ValueError, self._sd.PortAudioError):
                continue
            return int(rate)
        raise AudioCaptureError(
            f"Neon microphone does not support {self.channels} channels at "
            f"{requested_rate or candidates[0]} Hz"
        )

    def _audio_callback(
        self,
        samples: npt.NDArray[np.float32],
        frames: int,
        time_info: Any,
        status: Any,
    ) -> None:
        callback_before_ns = time.monotonic_ns()
        callback_current_time = float(time_info.currentTime)
        callback_after_ns = time.monotonic_ns()
        if self._calibration_count < CLOCK_CALIBRATION_SAMPLES:
            calibration_index = self._calibration_count
            self._calibration_stream_times[calibration_index] = callback_current_time
            self._calibration_monotonic_ns[calibration_index] = (
                callback_before_ns + callback_after_ns
            ) / 2
            self._calibration_round_trips_ns[calibration_index] = (
                callback_after_ns - callback_before_ns
            )
            self._calibration_count += 1
            if self._calibration_count == CLOCK_CALIBRATION_SAMPLES:
                self._calibration_ready.set()

        driver_overflow = bool(status.input_overflow)
        if driver_overflow:
            self._pending_unknown_loss = True

        if frames > MAX_CALLBACK_FRAMES:
            self._pending_dropped_frames += int(frames)
            self._pending_unknown_loss = True
            return

        try:
            slot_index = self._free_slots.get_nowait()
        except queue.Empty:
            self._pending_dropped_frames += int(frames)
            self._pending_unknown_loss = self._pending_unknown_loss or driver_overflow
            return

        try:
            np.copyto(
                self._slot_samples[slot_index, :frames, : self.channels],
                samples,
                casting="unsafe",
            )
            self._slot_frames[slot_index] = frames
            self._slot_adc_times[slot_index] = float(time_info.inputBufferAdcTime)
            self._slot_callback_times[slot_index] = callback_current_time
            self._slot_callback_monotonic_ns[slot_index] = (
                callback_before_ns + callback_after_ns
            ) / 2
            self._slot_dropped_frames[slot_index] = self._pending_dropped_frames
            self._slot_unknown_loss[slot_index] = self._pending_unknown_loss
            self._ready_slots.put_nowait(slot_index)
        except BaseException as exc:
            self._free_slots.put_nowait(slot_index)
            self._terminal_error = exc
            self._terminal_event.set()
            raise self._sd.CallbackAbort from exc
        else:
            self._pending_dropped_frames = 0
            self._pending_unknown_loss = False

    def _stream_finished(self) -> None:
        self._terminal_event.set()

    @property
    def timing_uncertainty_ns(self) -> int:
        return self._clock_mapper.uncertainty_ns

    @property
    def terminal_error(self) -> BaseException | None:
        return self._terminal_error

    @property
    def is_closed(self) -> bool:
        return self._closed

    def get_audio_block(self, timeout: float | None = None) -> AudioBlock:
        if self._closed:
            raise AudioCaptureError("Microphone is closed")
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self._terminal_event.is_set() and self._ready_slots.empty():
                if self._terminal_error is not None:
                    raise AudioCaptureError(
                        "Microphone capture failed"
                    ) from self._terminal_error
                raise AudioCaptureError("Microphone capture stopped") from None

            remaining = (
                None if deadline is None else max(0.0, deadline - time.monotonic())
            )
            try:
                slot_index = self._ready_slots.get(timeout=remaining)
            except queue.Empty:
                if self._terminal_error is not None:
                    raise AudioCaptureError(
                        "Microphone capture failed"
                    ) from self._terminal_error
                if self._terminal_event.is_set():
                    raise AudioCaptureError("Microphone capture stopped") from None
                raise TimeoutError("Timed out waiting for microphone audio") from None

            try:
                self._clock_mapper.observe(
                    float(self._slot_callback_times[slot_index]),
                    float(self._slot_callback_monotonic_ns[slot_index]),
                )
                block_time = self._clock_mapper.to_epoch_ns(
                    float(self._slot_adc_times[slot_index])
                )
                self._validate_block_time(block_time)
            except AudioTimingError as exc:
                if self._terminal_error is None:
                    self._terminal_error = exc
                self._terminal_event.set()
                self._stop_stream()
                self._free_slots.put_nowait(slot_index)
                continue

            frame_count = int(self._slot_frames[slot_index])
            block = AudioBlock(
                samples=self._slot_samples[
                    slot_index, :frame_count, : self.channels
                ].copy(),
                time=block_time,
                sample_rate=self.sample_rate,
                index=self._block_index,
                sample_index=self._sample_index,
                dropped_sample_frames=int(self._slot_dropped_frames[slot_index]),
                unknown_loss=bool(self._slot_unknown_loss[slot_index]),
                timing_uncertainty_ns=self._clock_mapper.uncertainty_ns,
            )
            self._free_slots.put_nowait(slot_index)
            self._block_index += 1
            self._sample_index += block.sample_frames
            self._last_block_time_ns = block_time
            return block

    def _validate_block_time(self, block_time: int) -> None:
        if (
            self._last_block_time_ns is not None
            and block_time <= self._last_block_time_ns
        ):
            raise AudioTimingError("Neon microphone timestamps are not increasing")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop_stream()
        self._terminal_event.set()

    def _stop_stream(self) -> None:
        if self._stream_closed:
            return
        self._stream_closed = True
        try:
            self._stream.stop()
        finally:
            self._stream.close()

    def __enter__(self) -> Self:
        if self._closed:
            raise AudioCaptureError("Microphone is closed")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
