import pytest

from pupil_labs.neon_usb import device


class FakeCamera:
    def __init__(self) -> None:
        self.close_count = 0

    def close(self) -> None:
        self.close_count += 1


def test_device_closes_only_initialized_resources(monkeypatch) -> None:
    scene = FakeCamera()
    monkeypatch.setattr(device, "SceneCamera", lambda: scene)
    neon = device.Device()

    assert neon.scene is scene
    neon.close()
    neon.close()

    assert scene.close_count == 1
    with pytest.raises(RuntimeError, match="Device is closed"):
        _ = neon.scene
