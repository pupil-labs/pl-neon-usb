from __future__ import annotations

import mmap
from contextlib import suppress
from fcntl import ioctl
from select import select

from .device import Device
from .v4l2 import *


class Stream:
    """Class that uses Device for capturing frames.
    When iterating over Stream object, it returns newly captured frame every iteration
    """

    def __init__(self, device: Device) -> None:
        """Parameters
        ----------
        device : Device
            Device that should be used for streaming

        Raises
        ------
        IOError
            If there is not enough memory for a buffer

        """
        self._context_level = 0
        self.device = device
        self._streaming = False
        self.buffers = []

        self._open()

    def __iter__(self) -> bytes:
        """Yields the captured frame every iteration"""
        if self.f_cam.closed:
            self._open()

        try:
            ioctl(
                self.f_cam,
                VIDIOC_STREAMON,
                ctypes.c_int(V4L2_BUF_TYPE_VIDEO_CAPTURE),
            )
            self._streaming = True
            select((self.f_cam,), (), ())
            while True:
                buf = self.buffers[0][0]
                ioctl(self.f_cam, VIDIOC_DQBUF, buf)

                frames = self.buffers[buf.index][1][: buf.bytesused]
                ioctl(self.f_cam, VIDIOC_QBUF, buf)

                yield frames
        finally:
            self._stop()

    def _open(self):
        self.f_cam = open(self.device.path, "rb+", buffering=0)

        self.buffers = []
        try:
            req = v4l2_requestbuffers()
            req.count = 4
            req.type = V4L2_BUF_TYPE_VIDEO_CAPTURE
            req.memory = V4L2_MEMORY_MMAP
            ioctl(self.f_cam, VIDIOC_REQBUFS, req)

            if req.count == 0:
                raise OSError("Not enough buffer memory")

            for i in range(req.count):
                buf = v4l2_buffer()
                buf.type = V4L2_BUF_TYPE_VIDEO_CAPTURE
                buf.memory = V4L2_MEMORY_MMAP
                buf.index = i
                ioctl(self.f_cam, VIDIOC_QUERYBUF, buf)

                mapped_buffer = mmap.mmap(
                    self.f_cam.fileno(),
                    length=buf.length,
                    flags=mmap.MAP_SHARED,
                    prot=mmap.PROT_READ,
                    offset=buf.m.offset,
                )
                self.buffers.append((buf, mapped_buffer))
                ioctl(self.f_cam, VIDIOC_QBUF, buf)
        except BaseException:
            with suppress(OSError, BufferError):
                self._stop()
            raise

    def _stop(self) -> None:
        error = None
        if not self.f_cam.closed and self._streaming:
            try:
                ioctl(
                    self.f_cam,
                    VIDIOC_STREAMOFF,
                    ctypes.c_int(V4L2_BUF_TYPE_VIDEO_CAPTURE),
                )
            except OSError as exc:
                error = exc
            finally:
                self._streaming = False

        buffers, self.buffers = self.buffers, []
        for _, mapped_buffer in buffers:
            try:
                mapped_buffer.close()
            except (BufferError, OSError) as exc:
                if error is None:
                    error = exc
        if not self.f_cam.closed:
            try:
                self.f_cam.close()
            except OSError as exc:
                if error is None:
                    error = exc
        if error is not None:
            raise error
