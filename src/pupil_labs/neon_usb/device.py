from __future__ import annotations

from contextlib import ExitStack
from types import TracebackType
from typing import TYPE_CHECKING

from typing_extensions import Self

from pupil_labs.neon_usb.cameras.eye import EyeCamera
from pupil_labs.neon_usb.cameras.scene import SceneCamera

if TYPE_CHECKING:
    from pupil_labs.neon_usb.audio import Microphone


class Device:
    def __init__(self) -> None:
        self._scene: SceneCamera | None = None
        self._eye: EyeCamera | None = None
        self._microphone: Microphone | None = None
        self._closed = False

    @property
    def scene(self) -> SceneCamera:
        self._ensure_open()
        if self._scene is None:
            self._scene = SceneCamera()
        return self._scene

    @property
    def eye(self) -> EyeCamera:
        self._ensure_open()
        if self._eye is None:
            self._eye = EyeCamera()
        return self._eye

    @property
    def microphone(self) -> Microphone:
        self._ensure_open()
        if self._microphone is None:
            from pupil_labs.neon_usb.audio import Microphone

            self._microphone = Microphone()
        return self._microphone

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("Device is closed")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True

        with ExitStack() as stack:
            for resource in (self._scene, self._eye, self._microphone):
                if resource is not None:
                    stack.callback(resource.close)

    def __enter__(self) -> Self:
        self._ensure_open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
