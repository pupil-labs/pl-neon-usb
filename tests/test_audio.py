import time
from types import SimpleNamespace

import numpy as np
import pytest

from pupil_labs.neon_usb.audio import (
    AudioBlock,
    AudioCaptureError,
    AudioDeviceNotFoundError,
    AudioTimingError,
    Microphone,
    _StreamClockMapper,
)
from pupil_labs.neon_usb.clock import EpochClock


class FakeAudioStatus:
    def __init__(self, input_overflow: bool = False) -> None:
        self.input_overflow = input_overflow


class FakeStream:
    def __init__(self, callback, finished_callback) -> None:
        self.callback = callback
        self.finished_callback = finished_callback
        self.active = False
        self.closed = False
        self.samples = np.arange(16, dtype=np.float32).reshape(8, 2)

    @property
    def time(self) -> float:
        return time.monotonic()

    def start(self) -> None:
        self.active = True
        self.callback(
            self.samples,
            len(self.samples),
            SimpleNamespace(
                inputBufferAdcTime=self.time - 0.02,
                currentTime=self.time,
            ),
            FakeAudioStatus(),
        )

    def stop(self) -> None:
        self.active = False

    def close(self) -> None:
        self.closed = True


class FakeSoundDevice:
    PortAudioError = OSError
    CallbackAbort = RuntimeError

    def __init__(self) -> None:
        self.stream = None

    def InputStream(self, **kwargs):
        self.stream = FakeStream(kwargs["callback"], kwargs["finished_callback"])
        return self.stream

    def check_input_settings(self, **kwargs) -> None:
        return None


def make_microphone(
    monkeypatch, queue_size: int = 4
) -> tuple[Microphone, FakeSoundDevice]:
    device_info = {
        "name": "Neon Scene Camera v1: USB Audio (hw:6,0)",
        "max_input_channels": 2,
        "hostapi": 0,
        "default_samplerate": 48_000,
    }
    sounddevice = FakeSoundDevice()
    monkeypatch.setattr(
        "pupil_labs.neon_usb.audio._find_neon_input",
        lambda _: (6, device_info),
    )
    return (
        Microphone(_sounddevice=sounddevice, queue_size=queue_size),
        sounddevice,
    )


def test_audio_block_reports_first_sample_time_and_owns_samples(monkeypatch) -> None:
    microphone, sounddevice = make_microphone(monkeypatch)
    original_samples = sounddevice.stream.samples.copy()

    block = microphone.get_audio_block(timeout=0.2)
    sounddevice.stream.samples.fill(-1)

    assert isinstance(block, AudioBlock)
    assert block.time < time.time_ns()
    assert block.samples.shape == (8, 2)
    assert block.sample_rate == 48_000
    assert block.index == 0
    assert block.sample_index == 0
    assert np.array_equal(block.samples, original_samples)
    assert block.timing_uncertainty_ns <= 5_000_000
    microphone.close()
    microphone.close()
    assert sounddevice.stream.closed


def test_queue_overflow_is_reported_on_next_delivered_block(monkeypatch) -> None:
    microphone, sounddevice = make_microphone(monkeypatch, queue_size=1)
    stream = sounddevice.stream
    callback = stream.callback

    callback(
        stream.samples,
        8,
        SimpleNamespace(inputBufferAdcTime=stream.time, currentTime=stream.time),
        FakeAudioStatus(input_overflow=True),
    )
    first = microphone.get_audio_block(timeout=0.2)
    callback(
        stream.samples,
        8,
        SimpleNamespace(inputBufferAdcTime=stream.time, currentTime=stream.time),
        FakeAudioStatus(),
    )
    second = microphone.get_audio_block(timeout=0.2)

    assert first.unknown_loss is False
    assert second.dropped_sample_frames == 8
    assert second.unknown_loss is True
    assert second.sample_index == 8
    microphone.close()


def test_microphone_close_rejects_reads(monkeypatch) -> None:
    microphone, _ = make_microphone(monkeypatch)
    microphone.close()

    with pytest.raises(AudioCaptureError, match="closed"):
        microphone.get_audio_block(timeout=0.01)


def test_non_increasing_timestamps_terminate_capture_after_queue_drains(
    monkeypatch,
) -> None:
    microphone, sounddevice = make_microphone(monkeypatch, queue_size=2)
    stream = sounddevice.stream
    callback = stream.callback
    microphone.get_audio_block(timeout=0.2)
    adc_time = stream.time

    callback(
        stream.samples,
        8,
        SimpleNamespace(inputBufferAdcTime=adc_time, currentTime=stream.time),
        FakeAudioStatus(),
    )
    assert microphone.get_audio_block(timeout=0.2).index == 1
    callback(
        stream.samples,
        8,
        SimpleNamespace(inputBufferAdcTime=adc_time, currentTime=stream.time),
        FakeAudioStatus(),
    )
    with pytest.raises(AudioCaptureError, match="capture failed") as error:
        microphone.get_audio_block(timeout=0.2)
    assert isinstance(error.value.__cause__, AudioTimingError)
    assert stream.closed


def test_terminal_timing_error_drains_later_valid_blocks(monkeypatch) -> None:
    microphone, sounddevice = make_microphone(monkeypatch, queue_size=3)
    stream = sounddevice.stream
    callback = stream.callback
    microphone.get_audio_block(timeout=0.2)
    first_adc_time = stream.time

    for adc_time in (first_adc_time, first_adc_time, first_adc_time + 0.1):
        callback(
            stream.samples,
            8,
            SimpleNamespace(inputBufferAdcTime=adc_time, currentTime=stream.time),
            FakeAudioStatus(),
        )

    assert microphone.get_audio_block(timeout=0.2).index == 1
    assert microphone.get_audio_block(timeout=0.2).index == 2
    with pytest.raises(AudioCaptureError, match="capture failed") as error:
        microphone.get_audio_block(timeout=0.2)
    assert isinstance(error.value.__cause__, AudioTimingError)


@pytest.mark.parametrize(
    ("system", "host_api", "device_name"),
    [
        (
            "Linux",
            "ALSA",
            "Neon Scene Camera v1: USB Audio (hw:6,0)",
        ),
        (
            "Darwin",
            "Core Audio",
            "Microphone (Neon Scene Camera v1)",
        ),
        (
            "Windows",
            "Windows WASAPI",
            "Microphone (Neon Scene Camera v1)",
        ),
    ],
)
def test_discovery_matches_neon_name_across_platforms(
    monkeypatch, system, host_api, device_name
) -> None:
    from pupil_labs.neon_usb import audio

    monkeypatch.setattr(audio.platform, "system", lambda: system)
    device_info = {
        "name": device_name,
        "max_input_channels": 2,
        "hostapi": 0,
    }
    sounddevice = SimpleNamespace(
        query_devices=lambda: [
            {"name": "Default Microphone", "max_input_channels": 2, "hostapi": 0},
            device_info,
        ],
        query_hostapis=lambda: [{"name": host_api}],
    )

    assert audio._find_neon_input(sounddevice) == (1, device_info)


def test_discovery_prefers_native_host_api_for_duplicate_names(monkeypatch) -> None:
    from pupil_labs.neon_usb import audio

    monkeypatch.setattr(audio.platform, "system", lambda: "Linux")
    devices = [
        {
            "name": "Neon Scene Camera v1 Analog Stereo",
            "max_input_channels": 2,
            "hostapi": 0,
        },
        {
            "name": "Neon Scene Camera v1: USB Audio (hw:6,0)",
            "max_input_channels": 2,
            "hostapi": 1,
        },
    ]
    sounddevice = SimpleNamespace(
        query_devices=lambda: devices,
        query_hostapis=lambda: [{"name": "JACK"}, {"name": "ALSA"}],
    )

    assert audio._find_neon_input(sounddevice) == (1, devices[1])


def test_discovery_rejects_ambiguous_name_matches(monkeypatch) -> None:
    from pupil_labs.neon_usb import audio

    monkeypatch.setattr(audio.platform, "system", lambda: "Darwin")
    devices = [
        {
            "name": "Neon Scene Camera v1 Microphone A",
            "max_input_channels": 1,
            "hostapi": 0,
        },
        {
            "name": "Neon Scene Camera v1 Microphone B",
            "max_input_channels": 1,
            "hostapi": 0,
        },
    ]
    sounddevice = SimpleNamespace(
        query_devices=lambda: devices,
        query_hostapis=lambda: [{"name": "Core Audio"}],
    )

    with pytest.raises(AudioDeviceNotFoundError, match="found 2"):
        audio._find_neon_input(sounddevice)


def test_discovery_requires_complete_model_name(monkeypatch) -> None:
    from pupil_labs.neon_usb import audio

    monkeypatch.setattr(audio.platform, "system", lambda: "Darwin")
    sounddevice = SimpleNamespace(
        query_devices=lambda: [
            {
                "name": "Neon Scene Camera v10 Microphone",
                "max_input_channels": 2,
                "hostapi": 0,
            }
        ],
        query_hostapis=lambda: [{"name": "Core Audio"}],
    )

    with pytest.raises(AudioDeviceNotFoundError, match="found 0"):
        audio._find_neon_input(sounddevice)


def test_clock_mapper_tracks_slope_without_timestamp_jump() -> None:
    stream_times = np.linspace(0, 0.31, 32)
    monotonic_ns = 10_000_000_000 + stream_times * 1_000_000_000
    mapper = _StreamClockMapper(
        stream_times,
        monotonic_ns,
        np.ones(32),
        EpochClock(),
    )
    old_time = 0.32
    before_update = mapper.slope_ns_per_second * old_time + mapper.intercept_ns

    for sample in range(340):
        stream_time = 0.32 + sample * 0.01
        host_time = 10_000_000_000 + stream_time * 1_000_100_000
        mapper.observe(stream_time, host_time)

    assert mapper.slope_ns_per_second > 1_000_000_000
    final_time = 0.32 + 339 * 0.01
    mapped_at_update = mapper.slope_ns_per_second * final_time + mapper.intercept_ns
    expected_continuous = 1_000_000_000 * final_time + (
        before_update - 1_000_000_000 * old_time
    )
    assert abs(mapped_at_update - expected_continuous) < 100_000
