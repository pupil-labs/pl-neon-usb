"""Record scene video and microphone audio to an mp4.

Install the package with the ``audio`` and ``examples`` extras. All events
share one epoch clock: ``Capture`` sets ``origin_ns`` to the first frame's
timestamp and audio blocks carry the capture time of their first sample, so
each event is placed on the recording timeline by its own timestamp.
"""

from pathlib import Path

import av
import numpy as np

import pupil_labs.video as plv
from pupil_labs.neon_usb import AudioBlock, Capture, Device, Frame

OUTPUT_PATH = Path("neon-with-audio.mp4")


def make_audio_frame(
    block: AudioBlock, origin_ns: int
) -> tuple[av.AudioFrame, float] | None:
    """Return an audio frame and its time, trimmed to the recording origin."""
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
    time_s = (
        block.time + samples_to_trim * 1_000_000_000 // block.sample_rate - origin_ns
    ) / 1_000_000_000

    return frame, time_s


def main() -> None:
    with (
        Device() as device,
        Capture(device) as capture,
        plv.Writer(OUTPUT_PATH) as writer,
    ):
        # Create both output streams before the writer writes its container header.
        _video_stream = writer.video_stream
        _audio_stream = writer.audio_stream

        origin_ns = capture.origin_ns
        try:
            print("Capturing audio and video. Press Ctrl+C to stop...")
            for event in capture:
                if isinstance(event, Frame):
                    writer.write_image(
                        event.img, time=(event.time - origin_ns) / 1_000_000_000
                    )
                else:
                    if event.dropped_sample_frames or event.unknown_loss:
                        print(
                            "warning: audio sample loss reported; "
                            "gap preserved by timestamps"
                        )
                    result = make_audio_frame(event, origin_ns)
                    if result is not None:
                        frame, time_s = result
                        frame.time_base = writer.audio_stream.codec_context.time_base
                        writer.write_frame(frame, time=time_s)

        except KeyboardInterrupt:
            pass

    print(f"Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
