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

## Neon 2 scene camera and IMU

Connect one Neon 2 (`16d0:146c`). This optional API requires a build of
`pupil-labs-uvc` with `Capture.vendor_control_transfer` and a build of
`pupil-labs-neon-usb-imu` with `control_transfer`, `start_sensors()`,
`get_imu_batch()` and `close()`.
The existing `SceneCamera` and `Device` APIs continue to use the Neon 1 cameras.

```python
from pupil_labs.neon_usb import open_neon2_scene_imu

with open_neon2_scene_imu() as (scene, imu):
    for _ in range(50):
        frame = scene.get_frame(timeout=2.0)
        if frame is None:
            raise TimeoutError("No scene frame")
        samples = imu.get_imu_batch()
        print(frame.index, len(samples))
```

The context starts scene subdevice 1 at 400 × 400 Y8 and 50 fps, consumes one
frame to confirm streaming, then starts the IMU over the same USB connection.
The defaults are Quat9 and 100 Hz. Pass `use_magnetometer=False` for Quat6
or set `frequency` to another rate supported by the IMU driver.

Each read returns a native pyuvc frame or an IMU batch, which can be empty.
Reading them together does not synchronize their timestamps. Finish all reads
inside the context and let it close the IMU before closing the camera.
