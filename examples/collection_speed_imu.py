"""Measure the sample rate from complete, timestamped FIFO batches."""

from contextlib import closing
from time import monotonic, sleep

from pupil_labs.neon_usb import IMU

TARGET_SAMPLES = 500
IDLE_TIMEOUT = 2.0


def main() -> None:
    if not all(
        callable(getattr(IMU, name, None)) for name in ("get_imu_batch", "close")
    ):
        raise RuntimeError(
            "Install pupil-labs-neon-usb-imu with get_imu_batch() and close() support."
        )

    from tqdm import tqdm

    count = 0
    first = last = 0
    with (
        closing(IMU(use_magnetometer=True, frequency=100)) as imu,
        tqdm(total=TARGET_SAMPLES, unit="samples") as progress,
    ):
        deadline = monotonic() + IDLE_TIMEOUT
        while count < TARGET_SAMPLES:
            batch = imu.get_imu_batch()
            if not batch:
                if monotonic() >= deadline:
                    raise TimeoutError(
                        f"No complete IMU samples for {IDLE_TIMEOUT:g} s"
                    )
                sleep(0.001)
                continue

            deadline = monotonic() + IDLE_TIMEOUT
            if count == 0:
                first = batch[0].time
            last = batch[-1].time
            count += len(batch)
            progress.update(len(batch))

    if last <= first:
        raise ValueError("IMU timestamps did not advance")
    duration = (last - first) / 1e9
    print(f"{count} samples over {duration:.3f} s, {(count - 1) / duration:.2f} Hz")


if __name__ == "__main__":
    main()
