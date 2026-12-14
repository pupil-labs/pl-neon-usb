"""Exercise both standalone examples without devices or a GUI."""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from examples import collection_speed_imu as speed
from examples import imu as plot


@pytest.fixture
def progress(monkeypatch):
    bar = MagicMock()
    monkeypatch.setitem(sys.modules, "tqdm", SimpleNamespace(tqdm=bar))
    return bar.return_value.__enter__.return_value


@pytest.fixture
def animation(monkeypatch):
    pyplot = Mock()
    axes = pyplot.figure.return_value.add_subplot.return_value
    axes.plot.return_value = [Mock()]
    animation = Mock()
    monkeypatch.setitem(sys.modules, "matplotlib", SimpleNamespace(pyplot=pyplot))
    monkeypatch.setitem(sys.modules, "matplotlib.pyplot", pyplot)
    monkeypatch.setitem(sys.modules, "matplotlib.animation", animation)
    return animation.FuncAnimation


@pytest.mark.parametrize("example", [speed, plot])
@pytest.mark.parametrize("missing", ["get_imu_batch", "close"])
def test_old_driver_rejected_before_open(monkeypatch, example, missing):
    factory = Mock()
    setattr(factory, missing, None)
    monkeypatch.setattr(example, "IMU", factory)
    with pytest.raises(RuntimeError, match="pupil-labs-neon-usb-imu"):
        example.main()
    factory.assert_not_called()


def test_speed_counts_whole_batches_and_sample_intervals(monkeypatch, progress, capsys):
    factory = Mock()
    samples = [SimpleNamespace(time=i * 10_000_000) for i in range(501)]
    factory.return_value.get_imu_batch.side_effect = [[], samples[:499], samples[499:]]
    monkeypatch.setattr(speed, "IMU", factory)
    sleep = Mock()
    monkeypatch.setattr(speed, "sleep", sleep)

    speed.main()

    factory.assert_called_once_with(use_magnetometer=True, frequency=100)
    sleep.assert_called_once()
    assert sleep.call_args.args[0] > 0
    assert progress.update.call_count == 2
    assert "501 samples over 5.000 s, 100.00 Hz" in capsys.readouterr().out
    factory.return_value.close.assert_called_once_with()


def test_speed_times_out_after_stall(monkeypatch, progress):
    factory = Mock()
    factory.return_value.get_imu_batch.side_effect = [[SimpleNamespace(time=1)], [], []]
    monkeypatch.setattr(speed, "IMU", factory)
    monkeypatch.setattr(speed, "monotonic", Mock(side_effect=[0, 1, 2, 3]))
    monkeypatch.setattr(speed, "sleep", Mock())

    with pytest.raises(TimeoutError, match="No complete IMU samples"):
        speed.main()

    assert factory.return_value.get_imu_batch.call_count == 3
    factory.return_value.close.assert_called_once_with()


def test_speed_rejects_bad_timestamps(monkeypatch, progress):
    factory = Mock()
    factory.return_value.get_imu_batch.return_value = [SimpleNamespace(time=7)] * 500
    monkeypatch.setattr(speed, "IMU", factory)
    with pytest.raises(ValueError, match="timestamps"):
        speed.main()
    factory.return_value.close.assert_called_once_with()


def test_plot_skips_empty_and_draws_only_latest(monkeypatch, animation):
    factory = Mock()
    newest = SimpleNamespace(quaternion=(1, 0, 0, 0))
    factory.return_value.get_imu_batch.side_effect = [[], [object(), newest]]
    monkeypatch.setattr(plot, "IMU", factory)
    rotate = Mock(wraps=plot.quaternion_to_rotation_matrix)
    monkeypatch.setattr(plot, "quaternion_to_rotation_matrix", rotate)

    def draw(fig, update, **kwargs):
        update(0)
        rotate.assert_not_called()
        update(1)
        factory.return_value.close.assert_not_called()

    animation.side_effect = draw
    plot.main()

    factory.assert_called_once_with(use_magnetometer=True, frequency=100)
    rotate.assert_called_once_with(newest.quaternion)
    factory.return_value.close.assert_called_once_with()


def test_animation_setup_failure_closes_imu(monkeypatch, animation):
    factory = Mock()
    monkeypatch.setattr(plot, "IMU", factory)
    animation.side_effect = RuntimeError("animation failed")
    with pytest.raises(RuntimeError, match="animation failed"):
        plot.main()
    factory.return_value.close.assert_called_once_with()


def test_speed_read_error_closes_imu(monkeypatch, progress):
    factory = Mock()
    factory.return_value.get_imu_batch.side_effect = OSError("read failed")
    monkeypatch.setattr(speed, "IMU", factory)
    with pytest.raises(OSError, match="read failed"):
        speed.main()
    factory.return_value.close.assert_called_once_with()


def test_plot_read_error_stops_animation(monkeypatch, animation):
    factory = Mock()
    factory.return_value.get_imu_batch.side_effect = OSError("read failed")
    monkeypatch.setattr(plot, "IMU", factory)
    animation.side_effect = lambda fig, update, **kwargs: update(0)
    with pytest.raises(OSError, match="read failed"):
        plot.main()
    pyplot = sys.modules["matplotlib.pyplot"]
    pyplot.close.assert_called_once_with(pyplot.figure.return_value)
    factory.return_value.close.assert_called_once_with()
