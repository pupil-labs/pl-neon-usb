"""Test shared capture lifetime without enumerating USB devices."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from pupil_labs.neon_usb import CameraNotFoundError, open_neon2_scene_imu, scene_imu

NEON_1 = {"idVendor": 0x16D0, "idProduct": 0x11D3, "uid": "old"}
NEON_2 = {"idVendor": 0x16D0, "idProduct": 0x146C, "uid": "scene"}
Y8 = SimpleNamespace(width=400, height=400, fps=50, format_name="Y8  ")


@pytest.fixture
def drivers(monkeypatch):
    calls = Mock()
    calls.device_list.return_value = [NEON_1, NEON_2]

    class Capture:
        available_modes = (
            SimpleNamespace(width=400, height=400, fps=50, format_name="MJPEG"),
            SimpleNamespace(width=400, height=400, fps=30, format_name="Y8"),
            Y8,
        )

        def __init__(self, *args, **kwargs):
            calls.open_camera(*args, **kwargs)

        def get_frame(self, timeout):
            return calls.get_frame(timeout=timeout)

        def vendor_control_transfer(
            self, request_type, request, value, index, data_or_length, timeout=350
        ):
            return calls.transfer(
                request_type, request, value, index, data_or_length, timeout
            )

        def close(self):
            calls.close_camera()

    uvc = SimpleNamespace(Capture=Capture, device_list=calls.device_list)
    monkeypatch.setattr(scene_imu, "uvc", uvc)
    monkeypatch.setattr(scene_imu, "IMU", calls.imu)
    return calls


def test_scene_streams_before_imu_and_stays_open_through_shutdown(drivers):
    with open_neon2_scene_imu() as (camera, imu):
        assert camera.frame_mode is Y8
        assert imu is drivers.imu.return_value
        transfer = drivers.imu.call_args.kwargs["control_transfer"]
        assert transfer.__self__ is camera
        assert transfer == camera.vendor_control_transfer
        drivers.transfer.return_value = b"\x01"
        assert transfer(0xC0, 1, 0, 0, 1) == b"\x01"
        drivers.imu.return_value.close.side_effect = lambda: transfer(
            0x40, 2, 0, 0, b""
        )

    assert drivers.mock_calls == [
        call.device_list(),
        call.open_camera("scene", None, subdevice=1),
        call.get_frame(timeout=2.0),
        call.imu(
            control_transfer=camera.vendor_control_transfer,
            neon2_only=True,
            use_magnetometer=True,
            frequency=100,
        ),
        call.imu().start_sensors(),
        call.transfer(0xC0, 1, 0, 0, 1, 350),
        call.imu().close(),
        call.transfer(0x40, 2, 0, 0, b"", 350),
        call.close_camera(),
    ]


def test_custom_imu_settings(drivers):
    with open_neon2_scene_imu(use_magnetometer=False, frequency=200) as (camera, _):
        drivers.imu.assert_called_once_with(
            control_transfer=camera.vendor_control_transfer,
            neon2_only=True,
            use_magnetometer=False,
            frequency=200,
        )


@pytest.mark.parametrize(
    ("devices", "error"),
    [
        ([NEON_1, {**NEON_2, "idVendor": 0}], CameraNotFoundError),
        ([NEON_2, {**NEON_2, "uid": "another"}], RuntimeError),
    ],
)
def test_requires_one_matching_device(drivers, devices, error):
    drivers.device_list.return_value = devices
    with pytest.raises(error), open_neon2_scene_imu():
        pytest.fail("unexpected camera")
    drivers.open_camera.assert_not_called()
    drivers.imu.assert_not_called()


@pytest.mark.parametrize(
    "method", ["vendor_control_transfer", "get_imu_batch", "close"]
)
def test_legacy_drivers_fail_before_usb_access(drivers, monkeypatch, method):
    driver = (
        scene_imu.uvc.Capture if method == "vendor_control_transfer" else scene_imu.IMU
    )
    monkeypatch.setattr(driver, method, None)
    with pytest.raises(RuntimeError, match=method), open_neon2_scene_imu():
        pytest.fail("unexpected camera")
    drivers.device_list.assert_not_called()


def test_legacy_subdevice_constructor(drivers):
    drivers.open_camera.side_effect = TypeError(
        "unexpected keyword argument 'subdevice'"
    )
    with pytest.raises(RuntimeError, match="pupil-labs-uvc"), open_neon2_scene_imu():
        pytest.fail("unexpected camera")
    drivers.imu.assert_not_called()


def test_wrong_format_closes_camera(drivers, monkeypatch):
    modes = scene_imu.uvc.Capture.available_modes
    monkeypatch.setattr(scene_imu.uvc.Capture, "available_modes", modes[:-1])
    with pytest.raises(OSError, match="Y8"), open_neon2_scene_imu():
        pytest.fail("unexpected stream")
    drivers.get_frame.assert_not_called()
    drivers.imu.assert_not_called()
    drivers.close_camera.assert_called_once_with()


def test_no_first_frame_closes_camera(drivers):
    drivers.get_frame.return_value = None
    with pytest.raises(TimeoutError), open_neon2_scene_imu():
        pytest.fail("unexpected stream")
    drivers.imu.assert_not_called()
    drivers.close_camera.assert_called_once_with()


@pytest.mark.parametrize(
    ("failure", "error", "message"),
    [
        (
            TypeError("unexpected keyword argument 'control_transfer'"),
            RuntimeError,
            "pupil-labs-neon-usb-imu",
        ),
        (TypeError("invalid frequency"), TypeError, "invalid frequency"),
        (TypeError("unexpected keyword argument 'timeout'"), TypeError, "timeout"),
        (OSError("transfer failed"), OSError, "transfer failed"),
    ],
)
def test_failed_imu_constructor_never_reopens_usb(drivers, failure, error, message):
    drivers.imu.side_effect = failure
    with pytest.raises(error, match=message), open_neon2_scene_imu():
        pytest.fail("unexpected IMU")
    assert drivers.imu.call_count == 1
    drivers.close_camera.assert_called_once_with()


@pytest.mark.parametrize("failure", ["start_sensors", "read", "close"])
def test_camera_closes_last_on_error(drivers, failure):
    imu = drivers.imu.return_value
    if failure != "read":
        getattr(imu, failure).side_effect = OSError(failure)
    with pytest.raises(OSError, match=failure), open_neon2_scene_imu():
        if failure == "read":
            raise OSError("read")
    assert drivers.mock_calls[-2:] == [call.imu().close(), call.close_camera()]
