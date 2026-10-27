# Pupil Labs Neon USB

[![ci](https://github.com/pupil-labs/pl-neon-usb/actions/workflows/main.yml/badge.svg)](https://github.com/pupil-labs/pl-neon-usb/actions/workflows/main.yml)
[![documentation](https://img.shields.io/badge/docs-mkdocs-708FCC.svg?style=flat)](https://pupil-labs.github.io/pl-neon-usb/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![pre-commit](https://img.shields.io/badge/pre_commit-black?logo=pre-commit&logoColor=FAB041)](https://github.com/pre-commit/pre-commit)
[![pypi version](https://img.shields.io/pypi/v/pupil-labs-neon-usb.svg)](https://pypi.org/project/pupil-labs-neon-usb/)
[![python version](https://img.shields.io/pypi/pyversions/pupil-labs-neon-usb)](https://pypi.org/project/pupil-labs-neon-usb/)

[![pl-neon-usb banner](https://raw.githubusercontent.com/pupil-labs/pl-neon-usb/refs/heads/main/docs/assets/banner.png)](https://pupil-labs.com/)

Library for connecting to Neon via USB

## Installation

```
pip install pupil-labs-neon-usb
```

or

```bash
pip install -e git+https://github.com/pupil-labs/pl-neon-usb.git
```

## Microphone Audio

Install the optional audio dependency with:

```bash
pip install "pupil-labs-neon-usb[audio]"
```

Automatic discovery matches the PortAudio input-device name to `Neon Scene
Camera v1` and prefers the native audio host API for the current operating
system. It does not fall back to the system default microphone and reports an
error when no unique match is found. The matching code handles Linux, macOS,
and Windows host APIs; hardware capture has been tested on Linux ALSA, while
macOS and Windows still need hardware validation.

```python
from pupil_labs.neon_usb import Device

with Device() as device:
	microphone = device.microphone
	while True:
		block = microphone.get_audio_block(timeout=1.0)
		# block.samples is float32 PCM; block.time is the first sample's epoch ns.
		print(block.time, block.sample_rate, block.samples.shape)
```

`AudioBlock.time` is the timestamp of the first sample, mapped from the audio
driver clock onto a frozen process-wide monotonic-to-epoch anchor. Nanosecond
units do not imply nanosecond accuracy. Inspect `timing_uncertainty_ns`,
`dropped_sample_frames`, and `unknown_loss` when timing or continuity matters.
Capture returns native-rate PCM without resampling. The package does not provide
a recording or playback abstraction; examples show playback and pl-video-based
recording separately.

To install dependencies for the examples, use:

```bash
pip install "pupil-labs-neon-usb[audio,examples]"
```
