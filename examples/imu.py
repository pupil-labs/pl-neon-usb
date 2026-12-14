"""Show the latest Quat9 orientation from each nonempty IMU batch."""

from contextlib import closing

import numpy as np

from pupil_labs.neon_usb import IMU


def quaternion_to_rotation_matrix(q):
    """Convert quaternion to rotation matrix."""
    if hasattr(q, "x") and hasattr(q, "y") and hasattr(q, "z") and hasattr(q, "w"):
        x, y, z, w = q.x, q.y, q.z, q.w
    elif len(q) == 4:
        w, x, y, z = q
    else:
        raise ValueError(f"Expected quaternion with 4 elements, got {len(q)}")

    norm = np.sqrt(w**2 + x**2 + y**2 + z**2)
    if norm == 0:
        return np.eye(3)
    w, x, y, z = w / norm, x / norm, y / norm, z / norm

    R = np.array([
        [1 - 2 * (y**2 + z**2), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x**2 + z**2), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x**2 + y**2)],
    ])

    return R


def main() -> None:
    if not all(
        callable(getattr(IMU, name, None)) for name in ("get_imu_batch", "close")
    ):
        raise RuntimeError(
            "Install pupil-labs-neon-usb-imu with get_imu_batch() and close() support."
        )

    import matplotlib.pyplot as plt
    from matplotlib.animation import FuncAnimation

    fig = plt.figure(figsize=(10, 8))
    ax = fig.add_subplot(111, projection="3d")

    device_axes = {
        "x": np.array([[0, 2], [0, 0], [0, 0]]),
        "y": np.array([[0, 0], [0, 2], [0, 0]]),
        "z": np.array([[0, 0], [0, 0], [0, 2]]),
    }

    ax.set_xlim([-5, 5])
    ax.set_ylim([-5, 5])
    ax.set_zlim([-5, 5])
    ax.set_xlabel("X")
    ax.set_ylabel("Y")
    ax.set_zlabel("Z")
    ax.set_title("Orientation Visualization")

    ax.plot([0, 3], [0, 0], [0, 0], "r-", alpha=0.3, linewidth=1)
    ax.plot([0, 0], [0, 3], [0, 0], "g-", alpha=0.3, linewidth=1)
    ax.plot([0, 0], [0, 0], [0, 3], "b-", alpha=0.3, linewidth=1)

    device_lines = {}
    colors = {"x": "red", "y": "green", "z": "blue"}
    for axis_name, axis_coords in device_axes.items():
        (line,) = ax.plot(*axis_coords, color=colors[axis_name], linewidth=3, alpha=1.0)
        device_lines[axis_name] = line

    def update(frame):
        try:
            batch = imu.get_imu_batch()
            if not batch:
                return
            rotation = quaternion_to_rotation_matrix(batch[-1].quaternion)
            for name, coords in device_axes.items():
                device_lines[name].set_data_3d(*(rotation @ coords))
        except (OSError, RuntimeError, ValueError):
            plt.close(fig)
            raise

    with closing(IMU()) as imu:
        _ = FuncAnimation(fig, update, interval=10, blit=False)
        plt.show(block=True)


if __name__ == "__main__":
    main()
