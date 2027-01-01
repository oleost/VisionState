"""Image sources: Home Assistant cameras, HTTP snapshot URLs and RTSP streams."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import math
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any, cast

import httpx
import numpy as np
from PIL import Image

from . import imaging
from .backbones import trim_memory
from .ha_events import camera_stream, discovered, fetch_registries, integration_names, websocket_url
from .redact import redact
from .settings import CAMERA_SETTING_KEYS, FACES, RUNTIME, SOUND, SUPERVISOR_URL, Settings, camera_preset

if TYPE_CHECKING:
    from .webrtc import WebRtcFeed

log = logging.getLogger(__name__)

SOURCE_TYPES = {
    "ha_camera": "Home Assistant camera",
    "http": "HTTP snapshot URL",
    "rtsp": "RTSP stream",
}
# What a sound sensor listens to: a Home Assistant camera's own stream, or a stream address.
SOUND_SOURCE_TYPES = ("ha_camera", "rtsp")
CAMERA_STREAM = 2  # Home Assistant's CameraEntityFeature.STREAM: the camera has a stream (and its sound)


# Notify services not offered for the push: the notification in Home Assistant is sent anyway, and
# send_message needs a notify entity instead of a message alone.
NOTIFY_NOT_PUSH = {"persistent_notification", "send_message"}


# The first Home Assistant (year, month) whose app pages live at /app/<slug>.
HA_APP_PANEL_VERSION = (2026, 2)


def ha_version(version: str) -> tuple[int, int]:
    """(year, month) of a Home Assistant version such as "2026.10.0b1"; (0, 0) when unreadable."""
    match = re.match(r"^(\d+)\.(\d+)", version)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


class SourceError(Exception):
    pass


ENTITY_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
_SCHEME = re.compile(r"^(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*)://")
HTTP_SCHEMES = {"http", "https"}
# FFmpeg also opens local files and its own pseudo-protocols (file:, concat:, subfile:); a stream
# source must be a network address.
STREAM_SCHEMES = {"rtsp", "rtsps", "rtmp", "rtmps", "http", "https", "srt", "udp", "tcp"}


def check_source(source_type: str, source: str) -> None:
    """Raises SourceError when ``source`` is not a valid address for ``source_type``."""
    if source_type == "ha_camera":
        if not ENTITY_ID.match(source):
            raise SourceError(f"Not an entity ID: {source!r}")
        return
    match = _SCHEME.match(source)
    scheme = match.group("scheme").lower() if match else ""
    allowed = HTTP_SCHEMES if source_type == "http" else STREAM_SCHEMES if source_type == "rtsp" else None
    if allowed is None:
        raise SourceError(f"Unknown source type {source_type!r}")
    if scheme not in allowed:
        raise SourceError(f"Unsupported address (expected {', '.join(sorted(f'{s}://' for s in allowed))})")


class HomeAssistant:
    """Minimal Home Assistant REST client (via the Supervisor proxy or a long-lived token)."""

    def __init__(self, settings: Settings):
        if settings.is_supervised:
            self.base = f"{SUPERVISOR_URL}/core/api"
            token = settings.supervisor_token
        else:
            self.base = settings.ha_url.rstrip("/") + "/api" if settings.ha_url else ""
            token = settings.ha_token
        self.enabled = bool(self.base and token)
        self.supervised = settings.is_supervised
        self._token = token
        self._ws_url = websocket_url(settings)
        self._app_path: str | None = None
        self._client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, timeout=RUNTIME["http_timeout_s"]
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def cameras(self) -> list[dict]:
        if not self.enabled:
            return []
        resp = await self._client.get(f"{self.base}/states")
        resp.raise_for_status()
        cams = [
            {
                "entity_id": s["entity_id"],
                "name": s.get("attributes", {}).get("friendly_name", s["entity_id"]),
                "state": s.get("state"),
                # A stream in Home Assistant: what a sound sensor can listen to.
                "stream": bool(int(s.get("attributes", {}).get("supported_features") or 0) & CAMERA_STREAM),
            }
            for s in resp.json()
            if s["entity_id"].startswith("camera.")
        ]
        return sorted(cams, key=lambda c: c["name"].lower())

    async def stream_address(self, entity_id: str) -> tuple[str, dict[str, str]]:
        """A camera's own stream in Home Assistant (HLS, with its sound), and the headers to ask for
        it with (through the Supervisor, the app's token)."""
        if not self.enabled or not self._ws_url:
            raise SourceError("Home Assistant API is not configured")
        try:
            path = await camera_stream(self._ws_url, self._token, entity_id)
        except Exception as err:  # noqa: BLE001 - no stream (the camera cannot stream, is off, …)
            raise SourceError(f"{entity_id}: {redact(str(err)) or type(err).__name__}") from err
        return self.base.removesuffix("/api") + path, {"Authorization": f"Bearer {self._token}"}

    def webrtc_feed(self, entity_id: str) -> WebRtcFeed:
        """A camera's video over WebRTC (webrtc.WebRtcFeed), through the Supervisor with the app's token."""
        from .webrtc import WebRtcFeed

        if not self.enabled or not self._ws_url:
            raise SourceError("Home Assistant API is not configured")
        return WebRtcFeed(self._ws_url, self._token, entity_id)

    async def discovered(self, domain: str) -> list[str]:
        """Devices Home Assistant has found for an integration, waiting to be added."""
        if not self.enabled or not self._ws_url:
            return []
        return await discovered(self._ws_url, self._token, domain)

    async def registries(self) -> tuple[list[dict], list[dict]]:
        """The entity and device registries (empty without the WebSocket API)."""
        if not self.enabled or not self._ws_url:
            return [], []
        return await fetch_registries(self._ws_url, self._token)

    async def integration_names(self, domains: list[str]) -> dict[str, str]:
        """The names Home Assistant shows for these integrations (empty without the WebSocket API)."""
        if not self.enabled or not self._ws_url or not domains:
            return {}
        return await integration_names(self._ws_url, self._token, domains)

    async def raw_states(self) -> dict[str, dict]:
        """Every entity's state with its attributes, by entity ID."""
        if not self.enabled:
            return {}
        resp = await self._client.get(f"{self.base}/states")
        resp.raise_for_status()
        return {s["entity_id"]: s for s in resp.json()}

    async def entities(self) -> list[dict]:
        """All entities (id, name, domain, state), for picking trigger entities."""
        if not self.enabled:
            return []
        resp = await self._client.get(f"{self.base}/states")
        resp.raise_for_status()
        items = [
            {
                "entity_id": s["entity_id"],
                "name": s.get("attributes", {}).get("friendly_name", s["entity_id"]),
                "domain": s["entity_id"].split(".", 1)[0],
                "state": s.get("state"),
            }
            for s in resp.json()
        ]
        return sorted(items, key=lambda e: (e["domain"], e["name"].lower()))

    async def snapshot(self, entity_id: str) -> bytes:
        if not self.enabled:
            raise SourceError("Home Assistant API is not configured")
        async with self._client.stream("GET", f"{self.base}/camera_proxy/{entity_id}") as resp:
            if resp.status_code != 200:
                raise SourceError(f"{entity_id}: HTTP {resp.status_code}")
            return await read_limited(resp)

    async def state(self, entity_id: str) -> str | None:
        """The current state of an entity, or None when it does not exist."""
        if not self.enabled:
            raise SourceError("Home Assistant API is not configured")
        resp = await self._client.get(f"{self.base}/states/{entity_id}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json().get("state")

    async def switch(self, entity_id: str, on: bool) -> None:
        """Turn a light, switch or helper on or off."""
        if not self.enabled:
            raise SourceError("Home Assistant API is not configured")
        service = "turn_on" if on else "turn_off"
        resp = await self._client.post(f"{self.base}/services/homeassistant/{service}", json={"entity_id": entity_id})
        resp.raise_for_status()

    async def call_service(self, domain: str, service: str, data: dict) -> None:
        """Call a Home Assistant service (a notification, a push to a phone)."""
        if not self.enabled:
            raise SourceError("Home Assistant API is not configured")
        resp = await self._client.post(f"{self.base}/services/{domain}/{service}", json=data)
        if resp.status_code >= 400:
            raise SourceError(f"{domain}.{service}: HTTP {resp.status_code}")

    async def call_service_response(self, domain: str, service: str, data: dict) -> dict:
        """Call a Home Assistant service that answers (an ESPHome device's action with a response)."""
        if not self.enabled:
            raise SourceError("Home Assistant API is not configured")
        resp = await self._client.post(f"{self.base}/services/{domain}/{service}?return_response", json=data)
        if resp.status_code >= 400:
            raise SourceError(f"{domain}.{service}: HTTP {resp.status_code}")
        answer = resp.json().get("service_response")
        return answer if isinstance(answer, dict) else {}

    async def service_names(self, domain: str) -> list[str]:
        """The services of one domain ("espvroom_stream_password", …), without the domain."""
        if not self.enabled:
            return []
        resp = await self._client.get(f"{self.base}/services")
        resp.raise_for_status()
        return sorted(name for d in resp.json() if d.get("domain") == domain for name in d.get("services", {}))

    async def notify_services(self) -> list[str]:
        """The notify services that push somewhere ("notify.mobile_app_pixel", …), phones first."""
        if not self.enabled:
            return []
        resp = await self._client.get(f"{self.base}/services")
        resp.raise_for_status()
        names = [
            f"notify.{name}"
            for domain in resp.json()
            if domain.get("domain") == "notify"
            for name in domain.get("services", {})
            if name not in NOTIFY_NOT_PUSH
        ]
        return sorted(names, key=lambda n: (not n.startswith("notify.mobile_app_"), n))

    async def app_path(self) -> str | None:
        """The app's page in Home Assistant, for links in notifications; None outside Home Assistant.

        The slug differs per repository (stable, beta), so the Supervisor is asked. Home Assistant
        2026.2 moved the page from /hassio/ingress/<slug> to /app/<slug> (the old one is gone).
        """
        if not self.supervised:
            return None
        if self._app_path is None:
            resp = await self._client.get(f"{SUPERVISOR_URL}/addons/self/info")
            resp.raise_for_status()
            slug = resp.json()["data"]["slug"]
            resp = await self._client.get(f"{self.base}/config")
            resp.raise_for_status()
            new = ha_version(resp.json().get("version", "")) >= HA_APP_PANEL_VERSION
            self._app_path = f"/app/{slug}" if new else f"/hassio/ingress/{slug}"
        return self._app_path

    async def ping(self) -> bool:
        if not self.enabled:
            return False
        try:
            resp = await self._client.get(f"{self.base}/")
            return resp.status_code == 200
        except httpx.HTTPError:
            return False


class CameraUses:
    """ESP32 cameras of ours (esphome/), known by the X-VisionState-Camera header of their snapshots:
    whether they take a sensor's settings (firmware 1.5.0 on: "settings") or only a preset (older:
    the preset they are set up as), how they say they are set up, and their own flash."""

    def __init__(self) -> None:
        # Snapshot address -> its X-VisionState-Camera header: "settings", or an older firmware's preset.
        self.ours: dict[str, str] = {}
        # Snapshot address -> how the camera said it is set up (X-VisionState-Camera-Settings), and
        # the time between two of its pictures when it last measured it (X-VisionState-Frame-Ms).
        self.now: dict[str, dict] = {}
        self.frame_ms: dict[str, int] = {}
        self.chip: dict[str, str] = {}  # its camera chip (X-VisionState-Camera-Chip: OV2640, OV3660 …)
        # Snapshot addresses of ours that take a picture with their own flash (?flash=<ms>, firmware
        # 1.4.0 on: the X-VisionState-Flash header).
        self.flash: set[str] = set()
        # Whether the last picture from an address was taken with its flash (X-VisionState-Flashed:
        # asked to flash only when dark, the camera decides).
        self.flashed: dict[str, bool] = {}

    def query(self, url: str, settings: dict | None) -> str | None:
        """What a snapshot asks the camera at ``url`` for a sensor with these settings
        (settings.camera_settings): the settings themselves (firmware 1.5.0 on), the preset they
        are (older firmware: ?use=), or nothing (not ours, not known yet, or a custom setting an
        older firmware cannot take)."""
        if settings is None or url not in self.ours:
            return None
        if self.ours[url] == "settings":
            return "&".join(
                f"{q}={camera_value(k, settings[k])}" for k, q in CAMERA_SETTING_KEYS.items() if k in settings
            )
        preset = camera_preset(settings)
        return f"use={preset}" if preset else None


def camera_value(key: str, value: object) -> str:
    """A camera setting as a snapshot asks for it (an exposure of 0 is automatic)."""
    return "auto" if key == "exposure_ms" and value == 0 else str(value)


def said_settings(header: str) -> dict | None:
    """How a camera of ours says it is set up (X-VisionState-Camera-Settings), as a sensor's settings;
    None for a value it does not know yet (the first picture after it started)."""
    said = dict(part.split("=", 1) for part in header.split("&") if "=" in part)
    names = {query: key for key, query in CAMERA_SETTING_KEYS.items()}
    settings: dict = {}
    for query, value in said.items():
        key = names.get(query)
        if key is None:
            continue
        if key == "size":
            settings[key] = value if value != "unknown" else None
        elif key == "exposure_ms" and value == "auto":
            settings[key] = 0
        elif key == "ae_level":  # -2 to 2 (firmware 1.7.0 on)
            try:
                settings[key] = int(value)
            except ValueError:
                settings[key] = None
        else:
            try:
                settings[key] = int(value) if int(value) >= 0 else None
            except ValueError:
                settings[key] = None
    return settings if settings and None not in settings.values() else None


class FrameGrabber:
    """Fetches a single JPEG/PNG frame from any supported source type."""

    def __init__(self, ha: HomeAssistant, camera_uses: CameraUses | None = None):
        self.ha = ha
        self.camera_uses = camera_uses if camera_uses is not None else CameraUses()
        self._http = httpx.AsyncClient(timeout=RUNTIME["http_timeout_s"], follow_redirects=True)
        # An RTSP grab blocks a thread for seconds (connecting, waiting for a key frame): on threads
        # of its own, so cameras that do not answer never hold up the database or the AI models.
        self._rtsp = ThreadPoolExecutor(max_workers=RUNTIME["rtsp_workers"], thread_name_prefix="rtsp")
        self._streams: dict[str, RtspStream] = {}  # streams kept open while frames come often
        self._last_grab: dict[str, float] = {}  # when each stream address was last grabbed
        self._hung: dict[str, threading.Thread] = {}  # a stream's decoder left behind (RtspStream.hung)
        # _streams and _last_grab are used by up to RUNTIME["rtsp_workers"] threads at once: two grabs
        # of one address must not each open a stream (the first one would never be closed).
        self._streams_lock = threading.Lock()
        self._closed = False  # under _streams_lock: no stream is opened after close()
        self._no_stream: dict[str, float] = {}  # Home Assistant cameras that could not stream: until when not asked

    async def close(self) -> None:
        await self._http.aclose()
        with self._streams_lock:
            self._closed = True
            streams = list(self._streams.values())
        for stream in streams:
            stream.close()
        self._rtsp.shutdown(wait=False, cancel_futures=True)

    def _grab_stream(
        self,
        url: str,
        focus: Sequence[Sequence[float]] | None = None,
        scan: Scan | None = None,
        standby: bool = False,
        burst: bool = False,
    ) -> bytes:
        """A frame of an RTSP stream (on an RTSP thread).

        A check now and then connects for one frame (connecting and waiting for a key frame take a
        second or more). Frames asked for again within RUNTIME["rtsp_keep_open_s"] (a burst of
        checks, someone watching the live view) come from the stream kept open meanwhile; it is
        closed once nobody asked for that long, as decoding it costs CPU all the while.

        ``focus`` (normalised boxes: where faces or plates are looked for): the stream is opened at
        once, and with a ``scan`` the frame with the best look there since the last grab is taken
        (RtspStream.grab). ``standby`` (a sensor with faces or
        plates): the stream stays open between the checks, decoding only its key frames
        (RtspStream), and every frame while ``burst`` (a burst of checks) or a focus asks for it.
        """
        keep_open = RUNTIME["rtsp_keep_open_s"]
        with self._streams_lock:
            if self._closed:
                raise SourceError("The app is stopping")
            now = time.monotonic()
            last, self._last_grab[url] = self._last_grab.get(url), now
            stream = self._streams.get(url)
            if stream is not None and not stream.alive:
                stream = self._streams.pop(url)
                stream.close()
                if stream.hung is not None:
                    self._hung[url] = stream.hung
                stream = None
            hung = self._hung.get(url)
            if hung is not None and not hung.is_alive():
                hung = self._hung.pop(url)  # it came back: open the stream again
            once = stream is None and not (focus or standby)
            if hung is not None and hung.is_alive():
                # Opened again, a decoder that hangs (a scan that never ends) would leave one more
                # thread with its frames behind every few minutes: single frames until it returns.
                stream = None
            elif once and (keep_open <= 0 or last is None or now - last > keep_open):
                stream = None
            elif stream is None:
                stream = self._streams[url] = RtspStream(url, self._keep(standby), standby=standby)
            if stream is not None:
                self._steer(stream, standby, burst or bool(focus))
        if stream is None:
            return grab_rtsp(url)
        return stream.grab(focus, scan)

    @staticmethod
    def _keep(standby: bool) -> float:
        """How long a stream not asked for stays open."""
        if standby:
            return RUNTIME["stream_standby_s"]
        return RUNTIME["rtsp_keep_open_s"]

    def _steer(self, stream: RtspStream, standby: bool, every: bool) -> None:
        """Whether a stream is on standby (a sensor with faces or plates asked for it within
        RUNTIME["stream_standby_s"]: a grab without, such as the live view's, does not end that),
        and whether it decodes every frame for a while (a burst of checks, a focus)."""
        now = time.monotonic()
        if standby:
            stream.standby_until = now + RUNTIME["stream_standby_s"]
        on = now < stream.standby_until
        stream.standby, stream.keep_open = on, self._keep(on)
        if every:
            stream.every_frame(RUNTIME["rtsp_keep_open_s"])

    async def _grab_ha_stream(
        self,
        entity_id: str,
        focus: Sequence[Sequence[float]] | None,
        scan: Scan | None,
        standby: bool = False,
        burst: bool = False,
    ) -> bytes | None:
        """A frame of a Home Assistant camera over WebRTC (webrtc.WebRtcFeed), for a sensor with
        faces or plates (``standby``: kept open between the checks, see _grab_stream) or while one
        is looked for (``focus``), picked as from an RTSP stream (RtspStream.grab): the frames
        between two checks, not one snapshot (which can also be seconds old). None: take a snapshot
        instead, while the stream opens (a second or two) or when the camera cannot stream over
        WebRTC (asked again after RUNTIME["ha_stream_retry_s"]) or gave no key frame in
        RUNTIME["webrtc_first_frame_s"] (after RUNTIME["webrtc_retry_s"])."""
        now = time.monotonic()
        if now < self._no_stream.get(entity_id, -math.inf):
            return None
        with self._streams_lock:  # _streams is shared with the RTSP workers
            if self._closed:
                return None
            stream = self._streams.get(entity_id)
            if stream is not None and not stream.alive:
                self._streams.pop(entity_id).close()
                if not stream.ready:  # it never gave a frame: the camera cannot stream (or is off)
                    retry = RUNTIME["ha_stream_retry_s"] if stream.lasting else RUNTIME["webrtc_retry_s"]
                    self._no_stream[entity_id] = now + retry
                    log.info(
                        "%s: no stream from Home Assistant (%s), snapshots are used for %.0f s",
                        entity_id,
                        stream.error,
                        retry,
                    )
                    return None
                stream = None  # it ran and stopped: opened again
            if stream is None:
                stream = RtspStream(
                    entity_id, self._keep(standby), feed=lambda: self.ha.webrtc_feed(entity_id), standby=standby
                )
                self._streams[entity_id] = stream
                self._steer(stream, standby, burst or bool(focus))
                return None
            self._steer(stream, standby, burst or bool(focus))
        if not stream.ready:
            stream.touch()
            return None
        try:
            return await asyncio.get_running_loop().run_in_executor(self._rtsp, stream.grab, focus, scan)
        except SourceError:
            with self._streams_lock:
                if self._streams.get(entity_id) is stream:
                    del self._streams[entity_id]
            stream.close()
            return None

    def looks(self, source: str) -> list[Look]:
        """The looks at faces the last grab of a stream with a scan saw (RtspStream.looks), taken:
        asked again, nothing (a snapshot taken meanwhile must not get the looks of an older frame)."""
        with self._streams_lock:
            stream = self._streams.get(source)
        if stream is None:
            return []
        looks, stream.looks = stream.looks, []
        return looks

    async def grab(
        self,
        source_type: str,
        source: str,
        flash_ms: int | None = None,
        dark: int | None = None,
        camera: dict | None = None,
        flash_level: int | None = None,
        focus: Sequence[Sequence[float]] | None = None,
        scan: Scan | None = None,
        standby: bool = False,
        burst: bool = False,
    ) -> bytes:
        """A frame; ``flash_ms``: taken by a camera of ours with its own flash, that long after it
        came on (only for one that said it can: CameraUses.flash), ``flash_level`` percent of full
        (None: as strong as the camera makes it when not told); with ``dark``, only when the
        picture the camera keeps ready is darker than that (CameraUses.flashed says whether it was).
        ``camera``: the sensor's settings for a camera of ours (settings.camera_settings).
        ``focus``: an RTSP stream's frame sharpest in these normalised boxes, or with ``scan`` the
        best look there (_grab_stream); a Home Assistant camera's own stream the same way when it
        can stream (_grab_ha_stream). ``standby``: the stream is kept open between the checks (a
        sensor with faces or plates), decoding every frame while ``burst``.

        A broken picture (imaging.jpeg_broken: it ends early, the rest an older one's) is asked for
        again once, and is an error the second time: it would be read as grey."""
        check_source(source_type, source)
        try:
            if source_type == "ha_camera" and (focus or standby) and self.ha.enabled:
                data = await self._grab_ha_stream(source, focus, scan, standby, burst)
                if data is not None:
                    return data
            if source_type == "rtsp":  # frames VisionState encodes itself
                return await asyncio.get_running_loop().run_in_executor(
                    self._rtsp, self._grab_stream, source, focus, scan, standby, burst
                )
            for attempt in (1, 2):
                if source_type == "ha_camera":
                    data = await self.ha.snapshot(source)
                else:
                    data = await self._get_limited(source, flash_ms, dark, camera, flash_level)
                if not imaging.jpeg_broken(data):
                    return data
                log.warning(
                    "The camera at %s sent a broken picture (it ends early)%s",
                    redact(source),
                    ", asked again" if attempt == 1 else "",
                )
            raise SourceError("The camera sent a broken picture (it ends early)")
        except httpx.HTTPError as err:
            raise SourceError(describe(err)) from err

    async def _get_limited(
        self,
        url: str,
        flash_ms: int | None = None,
        dark: int | None = None,
        camera: dict | None = None,
        flash_level: int | None = None,
    ) -> bytes:
        """The body of a snapshot URL, refused when it is larger than RUNTIME["max_frame_mb"]. A
        camera of ours (one that answered with X-VisionState-Camera) is asked to be set up with the
        sensor's settings first (CameraUses.query), and for the picture with its own flash
        (?flash=<ms>&flash_level=<percent>) when asked."""
        asked = url
        uses = self.camera_uses
        query = uses.query(url, camera)
        if query:
            asked = f"{asked}{'&' if '?' in asked else '?'}{query}"
        timeout = RUNTIME["http_timeout_s"]
        if flash_ms is not None and url in uses.flash:
            asked = f"{asked}{'&' if '?' in asked else '?'}flash={flash_ms}"
            if flash_level is not None:
                asked = f"{asked}&flash_level={flash_level}"
            if dark is not None:
                asked = f"{asked}&dark={dark}"
            timeout += flash_ms / 1000  # the camera takes the picture that much later
        async with self._http.stream("GET", asked, timeout=timeout) as resp:
            if resp.status_code != 200:
                raise SourceError(f"HTTP {resp.status_code}")
            ours = resp.headers.get("x-visionstate-camera")
            if resp.headers.get("x-visionstate-flash") == "1":
                uses.flash.add(url)
            else:
                uses.flash.discard(url)
            uses.flashed[url] = resp.headers.get("x-visionstate-flashed") == "1"
            if ours is not None:
                if url not in uses.ours:
                    log.info("The camera at %s is a VisionState ESP32", redact(url))
                uses.ours[url] = ours
                said = said_settings(resp.headers.get("x-visionstate-camera-settings", ""))
                if said is not None:
                    uses.now[url] = said
                else:
                    uses.now.pop(url, None)
                chip = resp.headers.get("x-visionstate-camera-chip", "")[:20]
                if chip:
                    uses.chip[url] = chip
                frame_ms = resp.headers.get("x-visionstate-frame-ms", "")
                if frame_ms.isdigit():
                    uses.frame_ms[url] = int(frame_ms)
            elif uses.ours.pop(url, None) is not None:
                uses.now.pop(url, None)
                log.info("The camera at %s no longer answers as a VisionState ESP32", redact(url))
            return await read_limited(resp)


async def read_limited(resp: httpx.Response) -> bytes:
    """A picture's body, refused when it is larger than RUNTIME["max_frame_mb"] (a misconfigured
    address streaming without end)."""
    limit = RUNTIME["max_frame_mb"] * 1_000_000
    body = bytearray()
    async for chunk in resp.aiter_bytes():
        body += chunk
        if len(body) > limit:
            raise SourceError(f"Picture larger than {RUNTIME['max_frame_mb']} MB")
    return bytes(body)


def describe(err: httpx.HTTPError) -> str:
    """Why a request failed, for the UI and the log (some httpx errors have no message)."""
    if message := redact(str(err)):
        return message
    if isinstance(err, httpx.TimeoutException):
        return f"no answer within {RUNTIME['http_timeout_s']:g} s"
    return type(err).__name__


STREAM_OPTIONS = {"rtsp_transport": "tcp", "timeout": "10000000"}  # FFmpeg's socket timeout, in µs


def ha_stream_options(headers: dict[str, str]) -> dict[str, str]:
    """FFmpeg's options for a camera's own stream in Home Assistant (HLS, HomeAssistant.stream_address):
    its headers, from the newest segment (as little behind as HLS allows), and time to open: Home
    Assistant answers the playlist once the stream's first segment exists (SOUND["ha_open_s"])."""
    return {
        "headers": "".join(f"{k}: {v}\r\n" for k, v in headers.items()),
        "live_start_index": "-1",
        "timeout": str(int(SOUND["ha_open_s"] * 1_000_000)),
    }


def _jpeg(frame) -> bytes:  # noqa: ANN001 - an av.VideoFrame
    buf = io.BytesIO()
    frame.to_image().save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def grab_rtsp(url: str) -> bytes:
    """One frame of a stream: connect, decode the first frame, disconnect."""
    import av
    from av.error import FFmpegError

    try:
        # "timeout" was "stimeout" before FFmpeg 5 (an unknown option is ignored without a word).
        with av.open(url, options=STREAM_OPTIONS, timeout=10) as container:
            for frame in container.decode(video=0):
                return _jpeg(frame)
    except FFmpegError as err:
        raise SourceError(redact(str(err))) from err
    raise SourceError("No video frame received")


def crop_rgb(frame, box: tuple[int, int, int, int], step: int = 1) -> Image.Image:  # noqa: ANN001 - an av.VideoFrame
    """A part of a decoded frame (pixels x1, y1, x2, y2) as an RGB picture, without converting the
    whole frame first: a 2560 × 1920 frame takes about 20 ms to convert, its head region well
    under 1 ms. Planar 4:2:0 YUV (what H.264 decodes to) is converted here, as FFmpeg does (BT.601,
    limited range unless the format says full); any other format through FFmpeg. ``step`` (1 or
    even): every step-th pixel only, a picture that many times smaller each way."""
    x1, y1, x2, y2 = box
    name = frame.format.name
    if name not in ("yuv420p", "yuvj420p"):
        image = frame.to_image().crop(box)
        return image if step == 1 else image.resize((max(1, image.width // step), max(1, image.height // step)))
    x1, y1 = x1 & ~1, y1 & ~1  # the colour planes have one sample for 2 × 2 pixels

    def plane(n: int, top: int, bottom: int, left: int, right: int, every: int) -> np.ndarray:
        p = frame.planes[n]
        rows = np.frombuffer(p, np.uint8).reshape(p.height, p.line_size)
        return rows[top:bottom:every, left:right:every].astype(np.float32)

    y = plane(0, y1, y2, x1, x2, step)
    if step == 1:
        u = plane(1, y1 // 2, (y2 + 1) // 2, x1 // 2, (x2 + 1) // 2, 1).repeat(2, 0).repeat(2, 1)
        v = plane(2, y1 // 2, (y2 + 1) // 2, x1 // 2, (x2 + 1) // 2, 1).repeat(2, 0).repeat(2, 1)
    else:  # one colour sample per 2 × 2: every (step / 2)-th of them lines up with the brightness
        u = plane(1, y1 // 2, (y2 + 1) // 2, x1 // 2, (x2 + 1) // 2, step // 2)
        v = plane(2, y1 // 2, (y2 + 1) // 2, x1 // 2, (x2 + 1) // 2, step // 2)
    u, v = u[: y.shape[0], : y.shape[1]], v[: y.shape[0], : y.shape[1]]
    u, v = u - 128.0, v - 128.0
    if name == "yuvj420p":
        r, g, b = y + 1.402 * v, y - 0.344 * u - 0.714 * v, y + 1.772 * u
    else:
        y = (y - 16.0) * 1.164
        r, g, b = y + 1.596 * v, y - 0.392 * u - 0.813 * v, y + 2.017 * u
    rgb = np.clip(np.stack([r, g, b], axis=-1), 0, 255).astype(np.uint8)
    return Image.fromarray(rgb, "RGB")


# What a stream's scan makes of the regions cut from one frame (their pictures, where each was cut,
# the frame's size, which of the focus boxes each is, and how much smaller each picture is than the
# frame: a large region is cut at every step-th pixel): for each, a look's rank (higher is better)
# and what was found, in the frame's pixels, or None. Given by the engine (ChecksMixin.stream_scan),
# which knows the face detector and the plate finder and which focus box is a head and which a vehicle.
Scan = Callable[
    [list[Image.Image], list[tuple[int, int]], tuple[int, int], list[int], list[int]],
    list[tuple[tuple, object] | None],
]


# How a stream that is not an address FFmpeg opens is opened (a Home Assistant camera over WebRTC):
# a webrtc.WebRtcFeed, made on the stream's thread.
Feed = Callable[[], "WebRtcFeed"]


@dataclass
class Look:
    """A look between two checks (RtspStream with a scan): the region cut from a frame (a head, or
    a vehicle for its plate), where (``offset``, in the frame of ``size``), what the scan found
    there and its rank."""

    rank: tuple
    at: float  # time.monotonic() when the frame was decoded
    crop: Image.Image
    offset: tuple[int, int]
    size: tuple[int, int]
    found: object
    region: int  # which of the focus boxes it was cut from (the person of the last check)
    picked: bool = False  # in the frame the grab gave


class RtspStream:
    """An RTSP stream kept open: a thread of its own decodes it and keeps the newest frame, until
    no frame was asked for in ``keep_open`` seconds or the stream fails (see FrameGrabber._grab_stream).

    While a grab gave ``focus`` (where faces or plates are looked for) and a ``scan``, the scan looks
    there in a frame every FACES["scan_interval_s"] and keeps the best look of each
    FACES["scan_slot_s"]: the next grab gives the frame of the best look, and ``looks`` the others
    (best first).

    ``standby``: kept open for a sensor that may have to look closely at any moment (faces or
    plates): only its key frames are decoded (one every second or two, cheap) until a grab asks
    for every frame (``every_frame``, a burst of checks); the frames since the last key frame are
    then decoded at once, so the frames of the moment that started the burst are not lost.
    ``feed``: the frames come from a Home Assistant camera over WebRTC (webrtc.WebRtcFeed), not
    from an address FFmpeg opens; ``url`` is then the camera's entity."""

    def __init__(self, url: str, keep_open: float, feed: Feed | None = None, standby: bool = False):
        self.url, self.keep_open = url, keep_open
        self.standby = standby
        self.standby_until = 0.0  # FrameGrabber._steer: on standby until then (time.monotonic())
        self._every_until = 0.0  # standby: every frame is decoded until then (time.monotonic())
        self._every_given = not standby  # the last grab came while every frame was decoded
        self._given_at = 0.0  # when the packet of the frame the last grab gave was read
        self._feed = feed
        self._changed = threading.Condition()
        self._frame = None
        self._frame_at = 0.0  # when the newest frame was decoded
        self._frame_read_at = 0.0  # when its packet was read from the camera (decoding may lag behind)
        self._decoding_since: float | None = None  # _read_ahead: the decoder took a packet then (None: waiting)
        self._end_reason = ""  # _read_ahead: why reading stopped, when not the stream's own end
        self._focus: list[list[float]] | None = None
        self._scan: Scan | None = None
        self._scanned_at = 0.0
        self._slots: dict[tuple[int, int], Look] = {}  # the best look of each slot and focus box
        self._top: tuple[Look, object] | None = None  # the best look since the last grab, and its frame
        self._scan_failed = False
        self.looks: list[Look] = []  # what the last grab's scan saw since the one before, best first
        self._error: SourceError | None = None
        self.lasting = False  # the error will not go away if the stream is opened again soon
        self.hung: threading.Thread | None = None  # its decoder, left behind still decoding (_read_ahead)
        self._asked_at = time.monotonic()
        self._closed = False
        self._lag: _StreamLag | None = None
        self._thread = threading.Thread(target=self._run, name="rtsp-stream", daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    @property
    def ready(self) -> bool:
        """Whether a frame was decoded yet (a stream through Home Assistant takes seconds to open)."""
        return self._frame is not None

    @property
    def error(self) -> str:
        return str(self._error or "")

    def touch(self) -> None:
        """Count as asked for now: a stream still opening is not closed for being unused."""
        with self._changed:
            self._asked_at = time.monotonic()

    def every_frame(self, seconds: float) -> None:
        """Decode every frame for the next ``seconds`` (a standby stream decodes only key frames)."""
        with self._changed:
            self._every_until = max(self._every_until, time.monotonic() + seconds)

    def _every(self) -> bool:
        return not self.standby or time.monotonic() < self._every_until

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify_all()

    def grab(self, focus: Sequence[Sequence[float]] | None = None, scan: Scan | None = None) -> bytes:
        """A frame read from the camera after this call (never an old one: decoding may run seconds
        behind reading, RtspStream._read_ahead), or the stream's error. With ``focus``
        and a ``scan`` given at the last grab too: the frame of the best look there since that grab
        (up to FACES["scan_window_s"] old), and ``looks`` all of them. A standby
        stream decoding only its key frames gives the newest key frame not given before (waiting
        for the next one only when it was), and the first grab of a burst the first frame of the
        backlog since it."""
        asked = time.monotonic()
        with self._changed:
            self._asked_at = asked
            # The first grab of a burst on standby takes the first frame since the last one given
            # (the backlog since the key frame, from the moment that started the burst): one read
            # after it asked comes only after all of that is decoded, longer than a grab waits on a
            # slow host. Later grabs of the burst take only frames read after they asked.
            every = self._every()
            since = asked if every and self._every_given else self._given_at
            self._every_given = every
            ready = self._changed.wait_for(
                lambda: self._frame_read_at > since or self._error is not None or not self.alive,
                timeout=RUNTIME["http_timeout_s"],
            )
            if self._frame_read_at > since:
                self._given_at = self._frame_read_at
                frame = self._frame
                window = FACES["scan_window_s"]
                looks = [look for look in self._slots.values() if asked - look.at <= window]
                looks.sort(key=lambda look: look.rank, reverse=True)
                self.looks = looks if focus and scan else []
                top = self._top if self._top is not None and asked - self._top[0].at <= window else None
                if self._focus and focus and scan and top is not None:
                    top[0].picked = True
                    frame = top[1]
                self._focus = [list(b) for b in focus] if focus and scan else None
                self._scan = scan if focus else None
                self._slots, self._top = {}, None
            elif self._error is not None:
                raise self._error
            else:
                raise SourceError("No video frame received" if ready else "The stream stopped sending frames")
        return _jpeg(frame)

    def _add(self, frame) -> bool:  # noqa: ANN001 - an av.VideoFrame
        """A frame decoded: the newest now, and scanned while a grab gave a focus. False: stop."""
        focus, scan = self._focus, self._scan
        looks: list[Look] = []
        if focus and scan is not None and time.monotonic() - self._scanned_at >= FACES["scan_interval_s"]:
            self._scanned_at = time.monotonic()
            looks = self._look(frame, focus, scan)
        read_at = getattr(frame, "opaque", None)  # set on its packet by _video_packets
        with self._changed:
            now = time.monotonic()
            self._frame, self._frame_at = frame, now
            self._frame_read_at = read_at if isinstance(read_at, float) else now
            if looks and self._focus is focus:
                slot = int(now / FACES["scan_slot_s"])
                for look in looks:
                    look.at = now
                    kept = self._slots.get((slot, look.region))
                    if kept is None or look.rank > kept.rank:
                        self._slots[(slot, look.region)] = look
                    if (
                        self._top is None
                        or look.rank > self._top[0].rank
                        or now - self._top[0].at > FACES["scan_window_s"]
                    ):
                        self._top = (look, frame)
                old = [key for key, look in self._slots.items() if now - look.at > FACES["scan_window_s"]]
                for key in old:
                    del self._slots[key]
            self._changed.notify_all()
            return not (self._closed or time.monotonic() - self._asked_at > self.keep_open)

    def _look(self, frame, focus: list[list[float]], scan: Scan) -> list[Look]:  # noqa: ANN001 - an av.VideoFrame
        """The face scan of one frame: each focus box FACES["scan_grow"] wider on every side, cut out
        and given to ``scan``; a look for each where it found something. A scan that fails is
        logged once and finds nothing (the stream goes on: the sharpest frame is still taken)."""
        w, h = frame.width, frame.height
        grow = FACES["scan_grow"]
        regions, boxes = [], []
        for n, (x1, y1, x2, y2) in enumerate(focus):
            bw, bh = (x2 - x1) * w, (y2 - y1) * h
            # Even, as the colour planes of 4:2:0 YUV have one sample for 2 × 2 pixels (crop_rgb).
            box = (
                max(0, int(x1 * w - grow * bw)) & ~1,
                max(0, int(y1 * h - grow * bh)) & ~1,
                min(w, int(x2 * w + grow * bw) + 1),
                min(h, int(y2 * h + grow * bh) + 1),
            )
            if box[2] - box[0] >= 8 and box[3] - box[1] >= 8:
                regions.append(n)
                boxes.append(box)
        if not boxes:
            return []
        steps = [_step(box) for box in boxes]
        try:
            crops = [crop_rgb(frame, box, step) for box, step in zip(boxes, steps, strict=True)]
            found = scan(crops, [(box[0], box[1]) for box in boxes], (w, h), regions, steps)
            # What the models ran on is freed: glibc keeps it for this thread otherwise (on Linux
            # the plate finder's runs held about 75 MB more after a burst, measured).
            trim_memory()
        except Exception:  # noqa: BLE001 - a broken scan must not stop the stream
            if not self._scan_failed:
                log.exception("Looking for faces or plates in a stream failed")
                self._scan_failed = True
            return []
        looks = []
        for n, box, crop, result in zip(regions, boxes, crops, found, strict=True):
            if result is None:
                continue
            crop, offset = _around(frame, crop, (box[0], box[1]), getattr(result[1], "box", None))
            looks.append(Look(rank=result[0], at=0.0, crop=crop, offset=offset, size=(w, h), found=result[1], region=n))
        return looks

    def _run(self) -> None:
        import av
        from av.error import FFmpegError

        try:
            if self._feed is not None:
                self._decode_feed()
            else:
                with av.open(self.url, options=STREAM_OPTIONS, timeout=10.0) as container:
                    self._read_ahead(self._video_packets(container))
        except FFmpegError as err:
            with self._changed:
                self._error = SourceError(redact(str(err)))
        except Exception as err:  # noqa: BLE001 - the thread must end with a reason for the waiting grab
            with self._changed:
                self._error = SourceError(redact(str(err)) or type(err).__name__)
                self.lasting = bool(getattr(err, "lasting", False))
        finally:
            with self._changed:
                self._changed.notify_all()

    def _read_ahead(self, packets: Iterable) -> None:
        """Read the stream's packets in this thread and decode them in another, so that reading
        never waits for decoding and a scan: a slow host that decoded and scanned every 5 MP frame
        of a doorbell in a burst read the stream behind the camera, and the stream broke off dozens
        of times an hour at night, where the same stream read over WebRTC (frames queued, the old
        ones dropped) broke off once a day. When more than RUNTIME["rtsp_queue_packets"] wait, the
        waiting ones are dropped at the next key frame: decoding goes on from there. Beyond
        RUNTIME["rtsp_queue_max_packets"] (a camera that sends no key frames, or a decoder that hangs)
        they are dropped at once, and the packets after them up to the next key frame: decoded
        without the frames they build on, they gave smeared pictures to checks and scans. Only a
        stream that has sent no key frame yet (one that never does) goes on after as many again.
        When reading breaks off or the stream is closed, what still waits is dropped (a
        stream that ended by itself is decoded to its end)."""
        waiting: queue.SimpleQueue = queue.SimpleQueue()
        done = threading.Event()
        failed: list[BaseException] = []
        skipping = 0  # packets still to drop until a key frame, after the queue was emptied at once (-1: all)
        keys = False  # a key frame came: the next one will too
        ended = False  # the stream ended by itself (not broken off, not closed)

        def taken() -> Iterable:
            while True:
                self._decoding_since = None
                packet = waiting.get()
                if packet is None:
                    return
                self._decoding_since = time.monotonic()
                yield packet

        def drop() -> None:
            skipped = 0
            with contextlib.suppress(queue.Empty):
                while waiting.get_nowait() is not None:
                    skipped += 1
            if self._lag is not None:
                self._lag.skipped += skipped

        def decoding() -> None:
            try:
                self._decode(taken(), lambda p: p.decode())
            except BaseException as err:  # noqa: BLE001 - raised again in the reading thread
                failed.append(err)
            finally:
                done.set()

        decoder = threading.Thread(target=decoding, name="rtsp-decode", daemon=True)
        decoder.start()
        try:
            for packet in packets:
                if done.is_set():
                    break
                if packet.is_keyframe:
                    skipping, keys = 0, True
                    if waiting.qsize() > RUNTIME["rtsp_queue_packets"]:
                        drop()
                elif skipping:
                    skipping -= skipping > 0
                    if self._lag is not None:
                        self._lag.skipped += 1
                    continue
                elif waiting.qsize() >= RUNTIME["rtsp_queue_max_packets"]:
                    drop()
                    skipping = -1 if keys else RUNTIME["rtsp_queue_max_packets"] - 1
                    if self._lag is not None:
                        self._lag.skipped += 1
                    continue
                waiting.put(packet)
                if self._lag is not None:
                    self._lag.waiting = max(self._lag.waiting, waiting.qsize())
            else:
                ended = not self._closed
        finally:
            if failed:
                self._end_reason = f"decoding failed: {redact(str(failed[0])) or type(failed[0]).__name__}"
            if not ended:
                drop()
            waiting.put(None)
            close = getattr(packets, "close", None)
            if close is not None:
                close()
            decoder.join(timeout=RUNTIME["rtsp_decode_hang_s"])
            if decoder.is_alive():
                self.hung = decoder
                hang = RUNTIME["rtsp_decode_hang_s"]
                log.warning(
                    "%s: decoding a frame took over %.0f s, left behind: single frames until it returns",
                    redact(self.url),
                    hang,
                )
            if self._lag is not None:
                self._lag.report(f"ended ({self._end_reason or 'closed'})")
        if failed:
            raise failed[0]

    def _video_packets(self, container) -> Iterable:  # noqa: ANN001 - an av container
        """The video packets of an RTSP stream, read with all its other packets (sound): a doorbell's
        stream stayed open for 14 hours without a frame, as FFmpeg's timeout only notices a stream
        that sends nothing, and PyAV skips the packets not asked for out of sight. So every packet
        ends the stream when it was closed meanwhile, or when no frame was decoded for
        RUNTIME["rtsp_stall_s"] (no video, or video that does not decode); FrameGrabber then opens
        it again. The decoder may be busy with a frame meanwhile (a scan on a slow host): that time does
        not count, up to RUNTIME["rtsp_decode_hang_s"] on one packet. Each packet carries the time it
        was read (``opaque``, copied to its frame), so that a grab never gets a frame read before it
        asked."""
        from av.codec.context import Flags

        video = container.streams.video[0]
        context = getattr(video, "codec_context", None)
        if context is not None:
            context.flags |= Flags.copy_opaque
        started = time.monotonic()
        lag = self._lag = _StreamLag(redact(self.url)) if log.isEnabledFor(logging.DEBUG) else None
        ended = "closed"
        try:
            for packet in container.demux():
                if self._closed:
                    return
                now, busy = time.monotonic(), self._decoding_since
                if busy is None or now - busy > RUNTIME["rtsp_decode_hang_s"]:
                    if now - max(started, self._frame_at) > RUNTIME["rtsp_stall_s"]:
                        ended = f"no picture for {RUNTIME['rtsp_stall_s']:.0f} s"
                        raise SourceError(f"The stream sent no picture for {RUNTIME['rtsp_stall_s']:.0f} s")
                elif now - max(started, self._frame_at) > RUNTIME["rtsp_stall_s"]:
                    started = now - RUNTIME["rtsp_stall_s"] / 2  # waiting for the decoder is not a stall
                if packet.stream.index == video.index and packet.dts is not None:
                    packet.opaque = now
                    if lag is not None:
                        lag.packet(packet)
                    yield packet
            ended = "the stream ended"
        except Exception as err:
            ended = ended if ended != "closed" else redact(str(err)) or type(err).__name__
            raise
        finally:
            self._end_reason = self._end_reason or ended  # logged by _read_ahead once decoding stopped

    def _decode_feed(self) -> None:
        """Decode the frames of a Home Assistant camera over WebRTC (``feed``) with a decoder of
        its own. A frame that cannot be decoded (a packet was lost on the way) is skipped and the
        camera asked for a key frame."""
        import av
        from av.error import FFmpegError

        assert self._feed is not None
        feed = self._feed()
        codec = av.CodecContext.create("h264", "r")

        def decode(packet) -> list:  # noqa: ANN001 - an av.Packet
            try:
                return list(codec.decode(packet))
            except FFmpegError:
                feed.ask_key_frame()
                return []

        try:
            self._decode(feed.packets(), decode)
        finally:
            feed.close()

    def _decode(self, packets: Iterable, decode: Callable[[Any], Iterable]) -> None:
        """Decode the stream's frames (every one, or only the key frames while on standby) until
        it should stop. On standby, the packets since the last key frame are kept, so that a burst
        decodes the frames from that key frame on at once."""
        since_key: list = []  # standby: packets after the last key frame, not decoded
        for packet in packets:
            if self._closed:
                return
            if packet.is_keyframe:
                since_key = []
            if self._every():
                todo, since_key = [*since_key, packet], []
                if self._lag is not None:
                    self._lag.every += len(todo)
            elif packet.is_keyframe:
                todo = [packet]  # decoded alone: the packets after it wait in since_key
            else:
                since_key.append(packet)
                if len(since_key) > RUNTIME["stream_standby_max_packets"]:
                    since_key = []  # no key frame for that long: never all decoded anyway
                if time.monotonic() - self._asked_at > self.keep_open:
                    return  # no frame decoded to notice it in _add
                continue
            for each in todo:
                for frame in decode(each):
                    if not self._add(frame):
                        return


class _StreamLag:
    """For the debug log, every RUNTIME["rtsp_lag_log_s"] and when the stream ends: how far behind
    the camera an RTSP stream is read (``behind``: the time since the first packet less the stream
    time it carried, so growing means the packets wait at the camera or in the network), how many
    were decoded in full (``every``, counted by the decoder: not standby's key frames alone), the
    most packets waiting to be decoded (RtspStream._read_ahead) and how many were dropped."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.opened = self.window = time.monotonic()
        self.first: tuple[float, float] | None = None  # (time.monotonic(), stream seconds) of the first packet
        self.behind = self.most_behind = 0.0
        self.packets = self.keys = self.every = self.waiting = self.skipped = 0

    def packet(self, packet) -> None:  # noqa: ANN001 - an av.Packet
        now = time.monotonic()
        stamp = packet.pts if packet.pts is not None else packet.dts
        at = float(stamp * packet.time_base) if packet.time_base else 0.0
        if self.first is None:
            self.first = (now, at)
        self.behind = (now - self.first[0]) - (at - self.first[1])
        if self.behind < 0:  # the packets of the first second or two come at once: the soonest one counts
            self.first, self.behind = (now, at), 0.0
        self.most_behind = max(self.most_behind, self.behind)
        self.packets += 1
        self.keys += bool(packet.is_keyframe)
        if now - self.window >= RUNTIME["rtsp_lag_log_s"]:
            self.report("open")

    def report(self, state: str) -> None:
        log.debug(
            "RTSP %s %s after %.0f s: %d packets (%d key, %d decoded in full), %.2f s behind (at most %.2f), "
            "at most %d waiting to be decoded, %d dropped",
            self.name,
            state,
            time.monotonic() - self.opened,
            self.packets,
            self.keys,
            self.every,
            self.behind,
            self.most_behind,
            self.waiting,
            self.skipped,
        )
        self.window = time.monotonic()
        self.packets = self.keys = self.every = self.waiting = self.skipped = 0
        self.most_behind = self.behind


def _step(box: tuple[int, int, int, int]) -> int:
    """Every how many pixels a region is cut for a scan (1 or even): its longest side at most
    RUNTIME["scan_side"] (a vehicle close by is 1500 pixels wide; the plate finder looks at 640)."""
    longest = max(box[2] - box[0], box[3] - box[1])
    step = 1
    while longest / step > RUNTIME["scan_side"]:
        step += 1 if step == 1 else 2
    return step


def _around(
    frame,  # noqa: ANN001 - an av.VideoFrame
    crop: Image.Image,
    offset: tuple[int, int],
    found: tuple[float, float, float, float] | None,
) -> tuple[Image.Image, tuple[int, int]]:
    """A look keeps only what was found in its region (``found``: its box in the frame) and
    RUNTIME["look_margin"] of its size around it on every side, cut again from the frame at full
    size: a vehicle's region is megabytes, its plate kilobytes, and a stream keeps the looks of
    several seconds."""
    if found is None:
        return crop, offset
    x1, y1, x2, y2 = found
    mx, my = (x2 - x1) * RUNTIME["look_margin"], (y2 - y1) * RUNTIME["look_margin"]
    box = (
        max(0, int(x1 - mx)) & ~1,
        max(0, int(y1 - my)) & ~1,
        min(frame.width, int(x2 + mx) + 1),
        min(frame.height, int(y2 + my) + 1),
    )
    if box[2] - box[0] < 2 or box[3] - box[1] < 2:
        return crop, offset
    return crop_rgb(frame, box), (box[0], box[1])


@dataclass
class _VideoPacket:
    """A video packet kept undecoded for a clip (AudioStream)."""

    time: float  # seconds, in the stream's time
    key: bool
    data: bytes
    pts: int
    dts: int | None
    time_base: Fraction


class AudioStream:
    """The sound of a stream (sound sensors), kept open for as long as the sensor listens.

    A thread of its own opens the stream, decodes its audio track to SOUND["rate"] Hz mono and keeps
    the last SOUND["buffer_s"] seconds. A stream that fails, or sends no audio for SOUND["stall_s"],
    is opened again after a pause that doubles from SOUND["reconnect_min_s"] up to
    SOUND["reconnect_max_s"] (back to the minimum after audio flowed for SOUND["stall_s"]: a stream
    that ends right after it opens is not asked again every few seconds). ``total`` counts every sample
    received, so readers ask for what is new since their last look (``since``) and clips are cut by
    sample number (``segment``).

    With ``video`` (a sensor that keeps clips with video), a camera stream's video packets are kept
    too — undecoded, the last SOUND["video_buffer_s"] seconds — so a clip can show what happened
    (``video_clip``: the video copied as it is, from a key frame, with the clip's sound as AAC).
    Without, they are dropped undecoded.

    With ``ha``, ``url`` is a Home Assistant camera: its own stream is asked of Home Assistant each
    time it is opened (the address holds a token that ends with the stream). Made on the event loop.
    """

    def __init__(self, url: str, video: bool = False, ha: HomeAssistant | None = None):
        self.url = url
        self.video = video
        self._ha = ha
        self._loop = asyncio.get_running_loop() if ha is not None else None
        self.rate = SOUND["rate"]
        self._buf = np.zeros(int(SOUND["buffer_s"] * self.rate), dtype=np.float32)
        self.total = 0  # samples received since the stream was first opened
        self.error = ""  # why the stream is not delivering sound now ("" while it is)
        self.connected = False  # audio arrived within SOUND["stall_s"]
        self.info: dict = {}  # the stream's audio (codec, sample_rate, channels) and video (codec, size) or None
        self._last_audio = 0.0
        self._marks: deque[tuple[int, float]] = deque(maxlen=4096)  # (total before a frame, the frame's time)
        self._packets: deque[_VideoPacket] = deque()
        self._requests: list[tuple[np.ndarray, int, Future]] = []
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="audio-stream", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._closed.set()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    @property
    def has_video(self) -> bool:
        return bool(self.video and self.info.get("video"))

    @property
    def delivering(self) -> bool:
        """Whether sound is coming: it is, or it was less than SOUND["offline_after_s"] ago."""
        return self.connected or (
            self._last_audio > 0 and time.monotonic() - self._last_audio < SOUND["offline_after_s"]
        )

    def since(self, total: int) -> tuple[np.ndarray, int]:
        """The samples received after sample number ``total`` (at most the buffer), and the new total."""
        with self._lock:
            count = min(self.total - total, len(self._buf))
            return self._last(count), self.total

    def tail(self, seconds: float) -> np.ndarray:
        """The last ``seconds`` received (fewer at the start)."""
        with self._lock:
            return self._last(min(int(seconds * self.rate), self.total, len(self._buf)))

    def segment(self, start: int, end: int) -> np.ndarray | None:
        """Samples ``start`` to ``end`` (sample numbers, see ``total``); None when they are not all
        received yet or no longer in the buffer."""
        with self._lock:
            if end > self.total or start < self.total - len(self._buf) or start >= end:
                return None
            return self._last(self.total - start)[: end - start]

    def video_clip(self, samples: np.ndarray, start: int) -> Future:
        """A clip with video of ``samples`` (the sound from sample number ``start``, speech already
        silenced): an MP4 of the video from the first key frame at or after ``start`` to the end of
        the sound, with that part of the sound as AAC. Made by the stream's thread (it holds the
        stream the video is copied from); the future gives None when it cannot be made (no key frame
        in time, the stream reconnected) — the clip is then sound only."""
        future: Future = Future()
        if not self.has_video or self.closed:
            future.set_result(None)
        else:
            with self._lock:
                self._requests.append((samples, start, future))
        return future

    def _last(self, count: int) -> np.ndarray:
        if count <= 0:
            return np.zeros(0, dtype=np.float32)
        end = self.total % len(self._buf)
        if count <= end:
            return self._buf[end - count : end].copy()
        return np.concatenate([self._buf[len(self._buf) - (count - end) :], self._buf[:end]])

    def _append(self, samples: np.ndarray, at: float | None = None) -> None:
        samples = samples[-len(self._buf) :]
        with self._lock:
            if at is not None:
                self._marks.append((self.total, at))
            start = self.total % len(self._buf)
            first = min(len(samples), len(self._buf) - start)
            self._buf[start : start + first] = samples[:first]
            self._buf[: len(samples) - first] = samples[first:]
            self.total += len(samples)
            self._last_audio = time.monotonic()
            self.connected = True
            self.error = ""

    def _time_of(self, total: int) -> float | None:
        """The stream time of sample number ``total`` (from the last frame time before it)."""
        mark = next(((t, at) for t, at in reversed(self._marks) if t <= total), None)
        return None if mark is None else mark[1] + (total - mark[0]) / self.rate

    def _keep_packet(self, packet) -> None:  # noqa: ANN001 - an av.Packet
        if packet.pts is None or not packet.size or packet.time_base is None:
            return
        at = float(packet.pts * packet.time_base)
        if self._packets and at < self._packets[-1].time - SOUND["video_jump_s"]:
            self._packets.clear()  # its clock started again: the old packets cannot go in one clip with these
        self._packets.append(
            _VideoPacket(at, bool(packet.is_keyframe), bytes(packet), packet.pts, packet.dts, packet.time_base)
        )
        while self._packets and at - self._packets[0].time > SOUND["video_buffer_s"]:
            self._packets.popleft()

    def _serve(self, template) -> None:  # noqa: ANN001 - the input's av.VideoStream
        """Make the clips asked for whose end has arrived (on the stream's thread)."""
        with self._lock:
            requests, self._requests = self._requests, []
        waiting = []
        for samples, start, future in requests:
            begin = self._time_of(start)
            if begin is None:
                future.set_result(None)
                continue
            end = begin + len(samples) / self.rate
            if not self._packets or self._packets[-1].time < end:
                waiting.append((samples, start, future))  # its video has not all arrived yet
                continue
            try:
                future.set_result(self._mux(template, samples, begin, end))
            except Exception as err:  # noqa: BLE001 - the clip is then sound only
                log.warning("Could not make a clip with video: %s", redact(str(err)) or type(err).__name__)
                future.set_result(None)
        with self._lock:
            self._requests = waiting + self._requests

    def _mux(self, template, samples: np.ndarray, begin: float, end: float) -> bytes | None:  # noqa: ANN001
        import av

        # The last key frame before the sound, so all of it is in the clip (the video silent until it
        # begins); else the first one after it began, and the sound from there.
        before = [p.time for p in self._packets if p.key and begin - SOUND["video_lead_max_s"] <= p.time <= begin]
        if before:
            key = before[-1]
            # Silence for the video's seconds before the sound (an AAC frame's start time is not kept).
            sound = np.concatenate([np.zeros(int(round((begin - key) * self.rate)), np.float32), samples])
        else:
            key = next((p.time for p in self._packets if p.key and begin < p.time < end - 1.0), None)
            if key is None:
                return None
            sound = samples[int((key - begin) * self.rate) :]
        chosen = sorted(
            (p for p in self._packets if key <= p.time <= end), key=lambda p: p.dts if p.dts is not None else p.pts
        )
        base = min(p.pts for p in chosen)
        buf = io.BytesIO()
        with av.open(
            buf, mode="w", format="mp4", options={"movflags": "+frag_keyframe+empty_moov+default_base_moof"}
        ) as out:
            video = out.add_stream_from_template(template)
            if template.codec_context.name == "hevc":
                video.codec_tag = "hvc1"  # as Safari wants it
            audio = cast("av.AudioStream", out.add_stream("aac", rate=self.rate, layout="mono"))
            audio.bit_rate = SOUND["clip_bitrate"]
            for p in chosen:
                packet = av.Packet(p.data)
                packet.pts, packet.dts, packet.time_base = (
                    p.pts - base,
                    None if p.dts is None else p.dts - base,
                    p.time_base,
                )
                packet.is_keyframe = p.key
                packet.stream = video
                out.mux(packet)
            frame = av.AudioFrame.from_ndarray(
                np.clip(sound, -1, 1).astype(np.float32)[None, :], format="flt", layout="mono"
            )
            frame.sample_rate, frame.pts = self.rate, 0
            for packet in audio.encode(frame):
                out.mux(packet)
            for packet in audio.encode(None):
                out.mux(packet)
        return buf.getvalue()

    def _run(self) -> None:
        pause = SOUND["reconnect_min_s"]
        while not self._closed.is_set():
            opened = time.monotonic()
            got = self._listen()
            self.connected = False
            self._drop_requests()
            if got and time.monotonic() - opened >= SOUND["stall_s"]:
                pause = SOUND["reconnect_min_s"]
            if self._closed.wait(pause):
                return
            pause = min(pause * 2, SOUND["reconnect_max_s"])
        self._drop_requests()

    def _drop_requests(self) -> None:
        """Clips asked for that can no longer be made (the stream closed): sound only."""
        with self._lock:
            requests, self._requests = self._requests, []
        for *_, future in requests:
            future.set_result(None)
        self._packets.clear()

    def _listen(self) -> bool:
        """Open the stream and read its audio (and video packets) until it fails, stalls or the
        stream is closed. Returns whether any audio arrived."""
        import av
        from av.error import FFmpegError

        got = False
        options = {"timeout": STREAM_OPTIONS["timeout"]}
        open_s = SOUND["open_s"]
        try:
            if self._ha is not None and self._loop is not None:
                asked = asyncio.run_coroutine_threadsafe(self._ha.stream_address(self.url), self._loop)
                url, headers = asked.result(RUNTIME["http_timeout_s"])
                options = ha_stream_options(headers)
                open_s = SOUND["ha_open_s"]
            else:
                url = self.url
            check_source("rtsp", url)  # FFmpeg would open a local file as well
        except Exception as err:  # noqa: BLE001 - no address now: tried again after the pause
            self.error = redact(str(err)) or type(err).__name__
            return False
        if url.lower().startswith(("rtsp://", "rtsps://")):
            options["rtsp_transport"] = STREAM_OPTIONS["rtsp_transport"]
        try:
            with av.open(url, options=options, timeout=(open_s, SOUND["open_s"])) as container:
                if not container.streams.audio:
                    self.error = "The stream has no sound (is the camera's microphone switched on?)"
                    return False
                stream = container.streams.audio[0]
                ctx = stream.codec_context
                video = container.streams.video[0] if container.streams.video else None
                self.info = {
                    "codec": ctx.name,
                    "sample_rate": ctx.sample_rate,
                    "channels": ctx.channels,
                    "video": {
                        "codec": video.codec_context.name,
                        "width": video.codec_context.width,
                        "height": video.codec_context.height,
                    }
                    if video is not None
                    else None,
                }
                wanted = [stream, video] if self.video and video is not None else [stream]
                resampler = av.AudioResampler(format="flt", layout="mono", rate=self.rate)
                opened = time.monotonic()
                for packet in container.demux(*wanted):
                    if self._closed.is_set():
                        return got
                    if video is not None and packet.stream is video:
                        self._keep_packet(packet)
                        if self._requests:
                            self._serve(video)
                    else:
                        for frame in packet.decode():
                            if not isinstance(frame, av.AudioFrame):
                                continue
                            first = True
                            for out in resampler.resample(frame):
                                at = frame.time if first and frame.time is not None else None
                                self._append(out.to_ndarray().reshape(-1), at)
                                first = False
                                got = True
                    if time.monotonic() - max(opened, self._last_audio) > SOUND["stall_s"]:
                        self.error = f"No sound for {SOUND['stall_s']:g} s"
                        return got
                self.error = "The stream ended"
        except FFmpegError as err:
            self.error = redact(str(err)) or type(err).__name__
        except Exception as err:  # noqa: BLE001 - the thread must go on (and reconnect) whatever happens
            self.error = redact(str(err)) or type(err).__name__
            log.warning("Sound of %s failed: %s", redact(self.url), self.error)
        return got


def open_audio(ha: HomeAssistant, source_type: str, source: str, video: bool = False) -> AudioStream:
    """A sound sensor's stream: a Home Assistant camera's own stream, or a stream address."""
    return AudioStream(source, video, ha if source_type == "ha_camera" else None)
