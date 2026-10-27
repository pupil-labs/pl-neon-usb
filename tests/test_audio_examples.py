"""Optional integration checks for the example recording adapter."""

import importlib
from fractions import Fraction
from pathlib import Path

import pytest

from pupil_labs.neon_usb import AudioBlock

av = pytest.importorskip("av")
np = importlib.import_module("numpy")
pytest.importorskip("pupil_labs.video")
recording_example = importlib.import_module("examples.record_video_and_audio")


def test_audio_frame_uses_common_origin_and_sample_domain_pts() -> None:
    block = AudioBlock(
        samples=np.zeros((480, 2), dtype=np.float32),
        time=1_020_000_000,
        sample_rate=48_000,
        index=0,
        sample_index=0,
    )

    frame = recording_example._make_audio_frame(block, origin_ns=1_000_000_000)

    assert frame is not None
    assert frame.pts == 960
    assert frame.time_base == Fraction(1, 48_000)


def test_example_resampler_preserves_relative_audio_timestamp() -> None:
    block = AudioBlock(
        samples=np.zeros((480, 2), dtype=np.float32),
        time=1_020_000_000,
        sample_rate=48_000,
        index=0,
        sample_index=0,
    )
    input_frame = recording_example._make_audio_frame(block, origin_ns=1_000_000_000)
    assert input_frame is not None

    graph, sink = recording_example._audio_graph(input_frame)
    graph.push(input_frame)
    output_frames = []
    while True:
        try:
            output_frames.append(sink.pull())
        except (av.error.BlockingIOError, av.error.EOFError):
            break

    assert output_frames[0].pts == 0
    assert all(
        left.pts + left.samples == right.pts
        for left, right in zip(output_frames, output_frames[1:])
    )
    assert all(
        frame.sample_rate == recording_example.OUTPUT_SAMPLE_RATE
        and frame.time_base == Fraction(1, recording_example.OUTPUT_SAMPLE_RATE)
        for frame in output_frames
    )
    assert sum(frame.samples for frame in output_frames) == 1_440


def test_example_writer_produces_decodable_audio_and_video(tmp_path: Path) -> None:
    output_path = tmp_path / "capture.mp4"
    writer_type = recording_example.plv.Writer
    audio_block = AudioBlock(
        samples=np.zeros((8_000, 2), dtype=np.float32),
        time=2_000_000_000,
        sample_rate=48_000,
        index=0,
        sample_index=0,
    )
    origin_ns = 2_000_000_000

    with writer_type(output_path) as writer:
        _video_stream = writer.video_stream
        _audio_stream = writer.audio_stream
        for frame_index in range(5):
            writer.write_image(
                np.zeros((64, 64, 3), dtype=np.uint8),
                time=frame_index / 30,
            )

        audio_frame = recording_example._make_audio_frame(audio_block, origin_ns)
        assert audio_frame is not None
        graph, sink = recording_example._audio_graph(audio_frame)
        graph.push(audio_frame)
        for frame in _pull_all(sink):
            recording_example._write_audio_frame(writer, frame)
        graph.push(None)
        for frame in _pull_all(sink):
            recording_example._write_audio_frame(writer, frame)

    with av.open(str(output_path)) as container:
        assert len(container.streams.video) == 1
        assert len(container.streams.audio) == 1
        assert len(list(container.decode(video=0))) == 5

    with av.open(str(output_path)) as container:
        audio_frames = list(container.decode(audio=0))
        assert audio_frames
        decoded_duration = sum(frame.samples for frame in audio_frames) / 48_000
        expected_duration = 8_000 / 48_000
        assert abs(decoded_duration - expected_duration) < 0.04


def _pull_all(sink):
    frames = []
    while True:
        try:
            frames.append(sink.pull())
        except (av.error.BlockingIOError, av.error.EOFError):
            return frames
