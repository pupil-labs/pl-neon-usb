"""Simultaneous Neon 2 scene and IMU acquisition."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from typing import Any

import uvc
from pupil_labs.neon_usb_imu import NeonUsbImu as IMU

from pupil_labs.neon_usb.cameras.camera import CameraNotFoundError


def _require_methods(driver: type, package: str, *methods: str) -> None:
    missing = [name for name in methods if not callable(getattr(driver, name, None))]
    if missing:
        raise RuntimeError(f"Install {package} with support for {', '.join(missing)}")


def _open_scene() -> uvc.Capture:
    uids = [
        device["uid"]
        for device in uvc.device_list()
        if (device["idVendor"], device["idProduct"]) == (0x16D0, 0x146C)
    ]
    if not uids:
        raise CameraNotFoundError("Neon 2 scene camera (16d0:146c)")
    if len(uids) > 1:
        raise RuntimeError("Connect only one Neon 2 device at a time")

    try:
        return uvc.Capture(uids[0], None, subdevice=1)
    except TypeError as exc:
        if "unexpected keyword" not in str(exc) or "subdevice" not in str(exc):
            raise
        raise RuntimeError("Install pupil-labs-uvc with subdevice support") from exc


def _start_scene(capture: uvc.Capture) -> None:
    capture.bandwidth_factor = 1.0
    for mode in capture.available_modes:
        size_and_rate = (mode.width, mode.height, mode.fps)
        if size_and_rate == (400, 400, 50) and mode.format_name.strip() == "Y8":
            capture.frame_mode = mode
            break
    else:
        raise OSError("Neon 2 scene mode 400x400 at 50 fps (Y8) unavailable")

    # pyuvc starts streaming lazily on the first frame request.
    if capture.get_frame(timeout=2.0) is None:
        raise TimeoutError("No initial frame from the Neon 2 scene camera")


@contextmanager
def open_neon2_scene_imu(
    *, use_magnetometer: bool = True, frequency: int = 100
) -> Iterator[tuple[uvc.Capture, IMU]]:
    """Stream Neon 2 scene frames and IMU batches over one USB connection.

    Connect one Neon 2. The context consumes the first 400x400 Y8 frame at
    50 fps before starting the IMU (Quat9 at 100 Hz by default). It yields
    the running pyuvc capture and IMU. Finish all reads before leaving the
    context, which closes the IMU first and then the capture.

    Requires pupil-labs-uvc with Capture.vendor_control_transfer and
    pupil-labs-neon-usb-imu with control_transfer and batch support.
    """
    _require_methods(uvc.Capture, "pupil-labs-uvc", "vendor_control_transfer", "close")
    _require_methods(
        IMU, "pupil-labs-neon-usb-imu", "get_imu_batch", "close", "start_sensors"
    )

    with closing(_open_scene()) as capture:
        _start_scene(capture)
        # Older Cython builds have no inspectable constructor signature.
        make_imu: Callable[..., Any] = IMU
        try:
            imu = make_imu(
                control_transfer=capture.vendor_control_transfer,
                neon2_only=True,
                use_magnetometer=use_magnetometer,
                frequency=frequency,
            )
        except TypeError as exc:
            message = str(exc)
            if "unexpected keyword" not in message or "control_transfer" not in message:
                raise
            raise RuntimeError(
                "Install pupil-labs-neon-usb-imu with control_transfer support"
            ) from exc
        with closing(imu):
            imu.start_sensors()
            yield capture, imu
