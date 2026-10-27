# Examples

Install the audio and example dependencies:

```bash
uv sync --extra audio --extra examples
```

## Microphone Playback

Run `audio_playback.py` to monitor the Neon microphone through the system's
default output. Use headphones to avoid acoustic feedback. The example reports
capture loss; it does not conceal dropped audio.

## Video With Audio

Run `record_video_and_audio.py` to record the scene camera and Neon microphone
through pl-video. This integration is example code, not a recording API provided
by pl-neon-usb. It uses one shared first-frame origin and timestamp-based audio
resampling. Capture loss stops the recording instead of silently compressing the
audio timeline.

Automatic discovery matches the PortAudio input-device name to `Neon Scene
Camera v1` and prefers the native host API for the current operating system.
The matching code handles Linux, macOS, and Windows host APIs. Hardware capture
has been tested on Linux ALSA; macOS and Windows still need hardware validation.
Ambiguous matches fail instead of selecting the system default microphone.
