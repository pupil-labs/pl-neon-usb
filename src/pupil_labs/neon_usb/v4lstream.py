import ctypes
from fcntl import ioctl
from select import select
from typing import Any

from pupil_labs.neon_usb.pyrav4l2 import v4l2
from pupil_labs.neon_usb.pyrav4l2.stream import Stream


class V4lStream(Stream):
    def open(self, timeout: float = 2.0) -> None:
        if self.f_cam.closed:
            self._open()

        try:
            ioctl(
                self.f_cam,
                v4l2.VIDIOC_STREAMON,
                ctypes.c_int(v4l2.V4L2_BUF_TYPE_VIDEO_CAPTURE),
            )
            self._streaming = True
            readable, _, _ = select((self.f_cam,), (), (), timeout)
        except BaseException:
            self.close()
            raise
        if not readable:
            self.close()
            raise TimeoutError("Timed out waiting for the first V4L2 frame")

    def close(self) -> None:
        self._stop()

    def get_frame(self, timeout: float = 2.0) -> Any | None:
        try:
            readable, _, _ = select((self.f_cam,), (), (), timeout)
            if not readable:
                return None

            buf = self.buffers[0][0]
            ioctl(self.f_cam, v4l2.VIDIOC_DQBUF, buf)
            assert buf.index is not None

            frame = self.buffers[buf.index][1][: buf.bytesused]
            time_ns = buf.timestamp.tv_sec * 1e9 + buf.timestamp.tv_usec * 1000
            ioctl(self.f_cam, v4l2.VIDIOC_QBUF, buf)
        except OSError:
            self._stop()
            return None

        return frame, time_ns
