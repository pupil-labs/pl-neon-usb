from pupil_labs.neon_usb import clock


def test_epoch_clock_offset_is_frozen(monkeypatch) -> None:
    monotonic_values = iter([100, 102])
    monkeypatch.setattr(clock.time, "monotonic_ns", lambda: next(monotonic_values))
    monkeypatch.setattr(clock.time, "time_ns", lambda: 1_000)

    epoch_clock = clock.EpochClock()

    assert epoch_clock.monotonic_anchor_ns == 101
    assert epoch_clock.epoch_anchor_ns == 1_000
    assert epoch_clock.to_epoch_ns(201) == 1_100

    monkeypatch.setattr(clock.time, "time_ns", lambda: 9_000)
    assert epoch_clock.to_epoch_ns(201) == 1_100


def test_get_epoch_clock_returns_one_process_clock(monkeypatch) -> None:
    monkeypatch.setattr(clock, "_epoch_clock", None)
    monotonic_values = iter([100, 102])
    monkeypatch.setattr(clock.time, "monotonic_ns", lambda: next(monotonic_values))
    monkeypatch.setattr(clock.time, "time_ns", lambda: 1_000)

    first = clock.get_epoch_clock()
    second = clock.get_epoch_clock()

    assert first is second
    assert first.to_epoch_ns(201) == 1_100
