from __future__ import annotations

import math
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import uvc
from typing_extensions import Self

from ..clock import get_epoch_clock
from ..frame import Frame
from .camera import CameraNotFoundError, CameraSpec

MAX_INVALID_UVC_STARTUP_FRAMES = 3

if sys.platform == "linux":
    from pupil_labs.neon_usb.pyrav4l2 import Device, v4l2

    from ..v4lstream import V4lStream
else:
    Device = None
    V4lStream = None
    v4l2 = None


class CameraBackend(ABC):
    def __init__(self, spec: CameraSpec):
        self.spec = spec
        self._epoch_clock = get_epoch_clock()

    @abstractmethod
    def get_frame(self) -> Frame:
        pass

    @abstractmethod
    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: Any, **kwargs: Any) -> None:
        self.close()


class UVCBackend(CameraBackend):
    _uvc_capture: uvc.Capture

    def __init__(self, spec: CameraSpec, extended_controls: Any = None):
        super().__init__(spec)

        self._uvc_capture = None
        self._has_valid_timestamp = False
        self._invalid_startup_frames = 0
        self.spec = spec
        self.extended_controls = extended_controls
        self.exposure_controls = None

        connected_devices = uvc.device_list()
        uid = None
        for device_info in connected_devices:
            if (device_info["idVendor"], device_info["idProduct"]) == (
                self.spec.vendor_id,
                self.spec.product_id,
            ):
                uid = device_info["uid"]
                break

        if uid is None:
            raise CameraNotFoundError(self.spec.name)

        capture = uvc.Capture(uid, self.extended_controls)
        capture.bandwidth_factor = self.spec.bandwidth_factor

        if self.spec.clock_freq_override:
            capture.clock_freq_override = self.spec.clock_freq_override

        mode_matched = False
        for mode in capture.available_modes:
            if (mode.width, mode.height, mode.fps) == (
                self.spec.width,
                self.spec.height,
                self.spec.fps,
            ):
                mode_matched = True
                capture.frame_mode = mode
                self._uvc_capture = capture

                break

        if not mode_matched:
            capture.close()
            raise OSError(
                f"None of the available modes matched: {capture.available_modes}!"
            )

    def get_frame(self) -> Frame:
        if self._uvc_capture is None:
            raise OSError("Camera not initialized!")

        while True:
            frame = self._uvc_capture.get_frame(timeout=2.0)
            if frame is None:
                raise TimeoutError("Timed out waiting for a UVC frame")

            timestamp = float(frame.timestamp)
            if math.isfinite(timestamp) and timestamp > 0:
                self._has_valid_timestamp = True
                break

            if (
                self._has_valid_timestamp
                or self._invalid_startup_frames >= MAX_INVALID_UVC_STARTUP_FRAMES
            ):
                raise OSError(f"UVC camera returned invalid timestamp {timestamp!r}")
            self._invalid_startup_frames += 1

        monotonic_timestamp_ns = int(timestamp * 1e9)
        return Frame(
            frame.img,
            self._epoch_clock.to_epoch_ns(monotonic_timestamp_ns),
            frame.index,
        )

    def close(self) -> None:
        if self._uvc_capture is not None:
            self._uvc_capture.close()
            del self._uvc_capture
        self._uvc_capture = None


class V4l2Backend(CameraBackend):
    def __init__(self, spec: CameraSpec):
        super().__init__(spec)
        if Device is None or V4lStream is None or v4l2 is None:
            raise OSError("The V4L2 camera backend is available only on Linux")

        self.camera_reinit_timeout = 3
        self.device = None
        self.frame_counter = -1
        self.stream: V4lStream | None = None
        self._fd = None

        errors = {}
        for device_path in Path("/dev/").glob("video*"):
            try:
                device = Device(device_path)
            except (AttributeError, FileNotFoundError, PermissionError) as e:
                errors[device_path] = e
                continue

            if self.spec.name in device.device_name and device.is_video_capture_capable:
                formats = [
                    (color_format, frame_size, frame_interval)
                    for color_format, frame_sizes in device.available_formats.items()
                    for frame_size in frame_sizes
                    for frame_interval in device.get_available_frame_intervals(
                        color_format, frame_size
                    )
                ]
                for color_format, frame_size, frame_interval in formats:
                    fps = frame_interval.denominator / frame_interval.numerator
                    if (frame_size.width, frame_size.height, fps) == (
                        self.spec.width,
                        self.spec.height,
                        self.spec.fps,
                    ):
                        device.set_format(color_format, frame_size)
                        device.set_frame_interval(frame_interval)
                        self.device = device
                        self.stream = V4lStream(self.device)
                        self.stream.open()
                        self._fd = open(self.device.path)  # noqa: SIM115
                        self.color_format, _ = self.device.get_format()

                        break

                else:
                    raise OSError("None of the available modes matched!")

        if self.device is None:
            raise CameraNotFoundError(self.spec.name)

    def get_frame(self) -> Frame:
        if self.stream is None:
            raise OSError("Camera not initialized!")
        frame = self.stream.get_frame(timeout=2.0)
        if frame is None:
            raise TimeoutError("Timed out waiting for a V4L2 frame")
        buffer, time_ns = frame

        if self.color_format.pixelformat == v4l2.V4L2_PIX_FMT_GREY:
            pixels = (
                np.frombuffer(buffer, dtype=np.uint8)
                .reshape([self.spec.height, self.spec.width])
                .copy()
            )
        elif self.color_format.pixelformat == v4l2.V4L2_PIX_FMT_MJPEG:
            pixels = cv2.imdecode(np.frombuffer(buffer, np.uint8), cv2.IMREAD_COLOR)

        self.frame_counter += 1

        return Frame(
            pixels,
            self._epoch_clock.to_epoch_ns(int(time_ns)),
            self.frame_counter,
        )

    def close(self) -> None:
        stream, self.stream = self.stream, None
        fd, self._fd = self._fd, None
        try:
            if stream is not None:
                stream.close()
        finally:
            if fd is not None:
                fd.close()
