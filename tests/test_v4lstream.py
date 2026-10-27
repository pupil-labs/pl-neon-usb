from types import SimpleNamespace

from pupil_labs.neon_usb.pyrav4l2.stream import Stream


class FakeFile:
    closed = False

    def __init__(self) -> None:
        self.close_count = 0

    def close(self) -> None:
        self.close_count += 1
        self.closed = True


class FakeMappedBuffer:
    def __init__(self) -> None:
        self.close_count = 0

    def close(self) -> None:
        self.close_count += 1


def test_stream_stop_releases_each_resource_once() -> None:
    stream = Stream.__new__(Stream)
    stream.f_cam = FakeFile()
    stream._streaming = False
    mapped_buffers = [FakeMappedBuffer(), FakeMappedBuffer()]
    stream.buffers = [(SimpleNamespace(), mapped) for mapped in mapped_buffers]

    stream._stop()
    stream._stop()

    assert stream.f_cam.close_count == 1
    assert all(mapped.close_count == 1 for mapped in mapped_buffers)
    assert stream.buffers == []
