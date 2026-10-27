"""Record Neon scene video and microphone audio with shared capture timestamps.

Install the package with the ``audio`` and ``examples`` extras. The recording
adapter intentionally lives here rather than in the pl-neon-usb package API.
"""

from __future__ import annotations

import contextlib
import queue
import threading
from fractions import Fraction
from pathlib import Path
from typing import Any, TypeAlias

import av
import numpy as np

import pupil_labs.video as plv
from pupil_labs.neon_usb import AudioBlock, Device, Frame

OUTPUT_PATH = Path("neon-with-audio.mp4")
OUTPUT_SAMPLE_RATE = 48_000
AUDIO_COMPENSATION_LIMIT = 1_000
STARTUP_TIMEOUT_S = 5.0
CAPTURE_STALL_TIMEOUT_S = 2.0
CaptureEvent: TypeAlias = tuple[int, Frame | AudioBlock]


def _audio_graph(
    template: av.AudioFrame,
) -> tuple[av.filter.Graph, av.filter.context.FilterContext]:
    graph = av.filter.Graph()
    source = graph.add_abuffer(
        sample_rate=template.sample_rate,
        format=template.format.name,
        layout=template.layout.name,
        time_base=Fraction(1, template.sample_rate),
    )
    resampler = graph.add(
        "aresample",
        args=(f"{OUTPUT_SAMPLE_RATE}:async={AUDIO_COMPENSATION_LIMIT}:first_pts=0"),
    )
    output_format = graph.add(
        "aformat",
        args="sample_fmts=fltp:channel_layouts=stereo",
    )
    sink = graph.add("abuffersink")
    source.link_to(resampler)
    resampler.link_to(output_format)
    output_format.link_to(sink)
    graph.configure()
    return graph, sink


def _make_audio_frame(block: AudioBlock, origin_ns: int) -> av.AudioFrame | None:
    samples_to_trim = max(
        0,
        (origin_ns - block.time) * block.sample_rate // 1_000_000_000,
    )
    samples = block.samples[samples_to_trim:]
    if samples.size == 0:
        return None

    frame = av.AudioFrame.from_ndarray(
        np.ascontiguousarray(samples.T),
        format="fltp",
        layout="stereo" if block.channels == 2 else "mono",
    )
    frame.sample_rate = block.sample_rate
    frame.time_base = Fraction(1, block.sample_rate)
    frame.pts = (
        (block.time + samples_to_trim * 1_000_000_000 // block.sample_rate - origin_ns)
        * block.sample_rate
        // 1_000_000_000
    )
    return frame


def _drain_audio_graph(sink: Any, writer: plv.Writer) -> None:
    while True:
        try:
            output_frame = sink.pull()
        except (av.error.BlockingIOError, av.error.EOFError):
            return
        _write_audio_frame(writer, output_frame)


def _write_audio_frame(writer: plv.Writer, frame: av.AudioFrame) -> None:
    frame_time = float(frame.pts * frame.time_base)
    frame.time_base = writer.audio_stream.codec_context.time_base
    writer.write_frame(frame, time=frame_time)


def _raise_on_capture_loss(block: AudioBlock) -> None:
    if block.unknown_loss or block.dropped_sample_frames:
        raise RuntimeError(
            "Audio capture reported sample loss; stopping to avoid silently "
            "compressing the recording timeline"
        )


def main() -> None:  # noqa: C901
    events: queue.Queue[CaptureEvent] = queue.Queue(maxsize=512)
    failures: queue.Queue[BaseException] = queue.Queue()
    ready_sources: set[int] = set()
    ready_lock = threading.Lock()
    ready_event = threading.Event()
    stop = threading.Event()
    threads: list[threading.Thread] = []

    with Device() as device, plv.Writer(OUTPUT_PATH) as writer:
        scene = device.scene
        microphone = device.microphone
        origin_ns: int | None = None
        audio_graph = None
        audio_sink = None
        pending_audio: list[AudioBlock] = []
        # Create both output streams before the writer writes its container header.
        _video_stream = writer.video_stream
        _audio_stream = writer.audio_stream

        def publish(event: CaptureEvent) -> None:
            while not stop.is_set():
                try:
                    events.put(event, timeout=0.1)
                except queue.Full:
                    continue
                else:
                    return

        def capture_scene() -> None:
            try:
                first_frame = scene.get_frame()
                with ready_lock:
                    ready_sources.add(0)
                    if len(ready_sources) == 2:
                        ready_event.set()
                publish((0, first_frame))
                while not stop.is_set():
                    frame = scene.get_frame()
                    publish((0, frame))
            except BaseException as exc:
                failures.put(exc)
                stop.set()

        def capture_audio() -> None:
            try:
                first_block = microphone.get_audio_block(
                    timeout=CAPTURE_STALL_TIMEOUT_S
                )
                with ready_lock:
                    ready_sources.add(1)
                    if len(ready_sources) == 2:
                        ready_event.set()
                publish((1, first_block))
                while not stop.is_set():
                    block = microphone.get_audio_block(timeout=CAPTURE_STALL_TIMEOUT_S)
                    _raise_on_capture_loss(block)
                    publish((1, block))
            except TimeoutError:
                if not stop.is_set():
                    failures.put(RuntimeError("Timed out waiting for Neon audio"))
                    stop.set()
            except BaseException as exc:
                failures.put(exc)
                stop.set()

        threads = [
            threading.Thread(target=capture_scene, name="neon-scene-capture"),
            threading.Thread(target=capture_audio, name="neon-audio-capture"),
        ]
        for thread in threads:
            thread.start()

        if not ready_event.wait(STARTUP_TIMEOUT_S):
            stop.set()
            for thread in threads:
                thread.join(timeout=CAPTURE_STALL_TIMEOUT_S + 1)
            raise TimeoutError(
                "Camera and microphone did not both produce an initial capture "
                f"within {STARTUP_TIMEOUT_S:.1f} seconds"
            )

        def write_event(event: CaptureEvent) -> None:
            nonlocal origin_ns, audio_graph, audio_sink
            source_index, payload = event
            if source_index == 0:
                assert isinstance(payload, Frame)
                if origin_ns is None:
                    origin_ns = payload.time
                    for block in pending_audio:
                        process_audio(block)
                    pending_audio.clear()
                writer.write_image(
                    payload.img,
                    time=(payload.time - origin_ns) / 1_000_000_000,
                )
            else:
                assert isinstance(payload, AudioBlock)
                if origin_ns is None:
                    pending_audio.append(payload)
                else:
                    process_audio(payload)

        def process_audio(block: AudioBlock) -> None:
            nonlocal audio_graph, audio_sink
            assert origin_ns is not None
            frame = _make_audio_frame(block, origin_ns)
            if frame is None:
                return
            if audio_graph is None:
                audio_graph, audio_sink = _audio_graph(frame)
            try:
                audio_graph.push(frame)
            except av.error.BlockingIOError:
                _drain_audio_graph(audio_sink, writer)
                audio_graph.push(frame)
            _drain_audio_graph(audio_sink, writer)

        try:
            while not stop.is_set() or not events.empty():
                try:
                    event = events.get(timeout=0.1)
                except queue.Empty:
                    if not stop.is_set():
                        continue
                    break
                write_event(event)
        except KeyboardInterrupt:
            print("Stopping capture and finalizing the recording...")
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=3.0)
            if any(thread.is_alive() for thread in threads):
                raise RuntimeError("Capture threads did not stop within 3 seconds")

        while True:
            try:
                write_event(events.get_nowait())
            except queue.Empty:
                break

        if audio_graph is not None:
            with contextlib.suppress(av.error.EOFError):
                audio_graph.push(None)
            _drain_audio_graph(audio_sink, writer)

        try:
            failure = failures.get_nowait()
        except queue.Empty:
            failure = None
        if failure is not None:
            raise failure

    print(f"Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
