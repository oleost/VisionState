"""Short-lived batches of snapshot requests; no completed-frame cache."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from PIL import Image


@dataclass
class SharedFrame:
    """A picture taken after everyone sharing it asked; decoded once, by the first who needs it (a
    change-detection probe decodes it small itself). Whoever gets the image only reads it."""

    data: bytes
    decode: Callable[[bytes], Image.Image]
    taken_at: float | None = None  # epoch seconds: when the camera was asked for it
    _image: asyncio.Future[Image.Image] | None = field(default=None, repr=False)

    async def image(self) -> Image.Image:
        if self._image is None:
            self._image = asyncio.ensure_future(asyncio.to_thread(self.decode, self.data))
        return await asyncio.shield(self._image)


@dataclass
class _Batch:
    task: asyncio.Task[Any]
    waiters: int = 0


class SharedFrames:
    """Share capture and decode only among requests received before capture starts, so a picture
    is always taken after the request for it: a trigger never gets a frame from before what
    triggered it. Keys are exact (source type, source, camera settings) triples — sensors that want an
    ESP32 camera of ours set up differently never share a picture; this object belongs to one
    runtime/HA connection. Nothing is retained after the batch has completed.

    ``together`` batches any capture the same way: sensors with the same light on one camera take one
    picture in it (engine/checks.py).
    """

    def __init__(
        self,
        grab: Callable[[str, str, dict | None], Awaitable[bytes]],
        decode: Callable[[bytes], Image.Image],
        window_s: float,
    ):
        self._grab = grab
        self._decode = decode
        self._window_s = window_s
        self._pending: dict[tuple, _Batch] = {}
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    async def get(self, source_type: str, source: str, camera: dict | None = None) -> SharedFrame:
        """A picture from the camera, shared with every request for the same one that came before it was asked for."""

        async def take() -> SharedFrame:
            taken_at = time.time()
            return SharedFrame(await self._grab(source_type, source, camera), self._decode, taken_at)

        return await self.together(("frame", source_type, source, frozen(camera)), take)

    async def together[T](self, key: tuple, capture: Callable[[], Awaitable[T]]) -> T:
        """What ``capture`` gives, shared by every request with the same key that came while the batch
        was open (``window_s`` after the first). The first request's ``capture`` is the one run."""
        if self._closed:
            raise RuntimeError("Shared frame capture is closed")
        batch = self._pending.get(key)
        if batch is None:
            task = asyncio.create_task(self._capture(key, capture))
            batch = _Batch(task)
            self._pending[key] = batch
            self._tasks.add(task)
            task.add_done_callback(self._finished)
        batch.waiters += 1
        try:
            # Cancelling one sensor must not cancel another sensor's camera request.
            return await asyncio.shield(batch.task)
        finally:
            batch.waiters -= 1
            if not batch.waiters:
                if self._pending.get(key) is batch:
                    del self._pending[key]
                if not batch.task.done():
                    batch.task.cancel()

    async def _capture[T](self, key: tuple, capture: Callable[[], Awaitable[T]]) -> T:
        await asyncio.sleep(self._window_s)
        # Close membership before I/O: a later request needs its own fresh frame,
        # even when an earlier camera request or JPEG decoder is slow.
        self._pending.pop(key, None)
        return await capture()

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()  # retrieve failures even if the final waiter was cancelled

    async def close(self) -> None:
        self._closed = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._pending.clear()
        self._tasks.clear()


def frozen(camera: dict | None) -> tuple | None:
    """Camera settings as part of a key."""
    return tuple(sorted(camera.items())) if camera else None
