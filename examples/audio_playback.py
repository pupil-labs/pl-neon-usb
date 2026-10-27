"""Monitor the Neon microphone through the system's default output device."""

import contextlib
import queue

import sounddevice as sd

from pupil_labs.neon_usb import Microphone

with Microphone() as microphone:
    playback_queue: queue.Queue = queue.Queue(maxsize=8)
    playback_state = {"samples": None, "offset": 0}
    counters = {"underruns": 0, "stale_blocks": 0}

    def playback_callback(outdata, frames, time_info, status) -> None:
        outdata.fill(0)
        written = 0
        while written < frames:
            if playback_state["samples"] is None:
                try:
                    playback_state["samples"] = playback_queue.get_nowait()
                except queue.Empty:
                    counters["underruns"] += 1
                    return
                playback_state["offset"] = 0

            pending_samples = playback_state["samples"]
            pending_offset = playback_state["offset"]
            available = len(pending_samples) - pending_offset
            count = min(frames - written, available)
            outdata[written : written + count] = pending_samples[
                pending_offset : pending_offset + count
            ]
            written += count
            playback_state["offset"] += count
            if playback_state["offset"] == len(pending_samples):
                playback_state["samples"] = None

    with sd.OutputStream(
        samplerate=microphone.sample_rate,
        channels=microphone.channels,
        dtype="float32",
        blocksize=0,
        callback=playback_callback,
    ) as output:
        print(
            f"Monitoring {microphone.device_name} at "
            f"{microphone.sample_rate} Hz; press Ctrl-C to stop"
        )
        try:
            while True:
                block = microphone.get_audio_block(timeout=1.0)
                try:
                    playback_queue.put_nowait(block.samples)
                except queue.Full:
                    with contextlib.suppress(queue.Empty):
                        playback_queue.get_nowait()
                    playback_queue.put_nowait(block.samples)
                    counters["stale_blocks"] += 1
                if block.unknown_loss or block.dropped_sample_frames:
                    print(
                        "Audio capture loss: "
                        f"{block.dropped_sample_frames} known sample frames, "
                        f"unknown loss={block.unknown_loss}"
                    )
        except KeyboardInterrupt:
            pass
        finally:
            output.abort()
            print(
                f"Playback underruns: {counters['underruns']}; "
                f"stale blocks dropped: {counters['stale_blocks']}"
            )
