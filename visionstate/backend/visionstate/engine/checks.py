"""Running the checks: each sensor's loop, change detection, the light, and the state sensors' check."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from urllib.parse import urlsplit

from PIL import Image

from .. import backbones, esphome, faces, imaging, plates, timing
from ..db import Prediction
from ..mqtt import topics
from ..redact import redact
from ..settings import ESPHOME, PLATES, RUNTIME, UNKNOWN_STATE, VEHICLE_CLASSES, camera_settings
from ..shared_frames import SharedFrame, frozen
from ..sources import Scan, SourceError
from .base import RuntimeBase
from .logic import burst_until, in_burst, next_check_at, percent, review_reason, trigger_for_ha
from .objects import ObjectChecksMixin
from .reading import ReadingChecksMixin
from .sound import SoundMixin
from .state import LiveState, SensorConfig

log = logging.getLogger(__name__)


class ChecksMixin(ObjectChecksMixin, ReadingChecksMixin, SoundMixin, RuntimeBase):
    async def _sensor_loop(self, sensor_id: int) -> None:
        event = self._wake[sensor_id]
        last_error = ""
        while True:
            self._steps_running += 1
            try:
                timeout = await self._sensor_step(sensor_id)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - e.g. the database is busy: keep the sensor alive
                error = redact(str(err)) or type(err).__name__
                if error != last_error:
                    log.exception("Sensor %s: check loop failed", sensor_id)
                last_error = error
                timeout = RUNTIME["loop_retry_s"]
            else:
                last_error = ""
            finally:
                self._steps_running -= 1
            if timeout is False or sensor_id in self._stopping:
                return  # the sensor was deleted, or is being
            try:
                await asyncio.wait_for(event.wait(), timeout=timeout)
            except TimeoutError:
                pass
            event.clear()

    async def _sensor_step(self, sensor_id: int) -> float | None | bool:
        """One pass of a sensor's loop: check when due. Returns how long to sleep (None: until
        woken), or False when the sensor no longer exists."""
        cfg = await asyncio.to_thread(self.load_sensor, sensor_id)
        if cfg is None:
            return False
        if self.benchmark_paused:
            await self._paused_for_benchmark(cfg)
            return None  # woken when the speed test has ended
        if cfg.is_sound:
            return await self._listen(cfg)  # listens all the time instead of checking frames
        live = self.live_state(sensor_id)
        self._note_camera(cfg, live)
        due_at, kind = next_check_at(cfg, live, time.time())
        if not cfg.enabled and not live.force_paused:
            live.force = False  # paused: no check after a retrain or a model change, only when asked
        if live.force or (cfg.enabled and due_at <= time.time()):
            forced, live.force, live.force_paused = live.force, False, False
            try:
                if forced or kind == "full":
                    await self.run_once(cfg)
                    await asyncio.to_thread(backbones.trim_memory)
                else:
                    await self.probe(cfg)
                live.failure = ""
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                live.error = redact(str(err)) or type(err).__name__
                if live.error != live.failure:
                    # Camera problems are handled in run_once: this is unexpected, keep the traceback
                    # (once, not for every check while it keeps failing).
                    log.exception("Sensor %s failed: %s", cfg.slug, live.error)
                live.failure = live.error
            due_at, _ = next_check_at(cfg, live, time.time())
        timeout = max(0.05, due_at - time.time()) if cfg.enabled else cfg.interval_s
        return None if math.isinf(timeout) else timeout  # no regular check: sleep until woken

    @staticmethod
    def _light_of(cfg: SensorConfig) -> tuple | None:
        """The sensor's light as far as sharing a picture taken in it goes: the same light, switched on
        when it is (always or when dark) and as bright (an ESP32 camera's flash). None: no light."""
        t = cfg.triggers
        return (t["light_entity"], t["light_when"], t["flash_level"]) if t["light_entity"] else None

    def _note_camera(self, cfg: SensorConfig, live: LiveState) -> None:
        """Whether this sensor shares its pictures with another, at every pass: with those on its camera
        without a light, or with those on its camera with the same light (``_light_of``: one picture
        taken in it, ``_grab_in_its_light``). One that keeps its stream open (keeps_stream: faces or
        plates) does not: its own grabs look between the checks, a shared frame would leave its looks
        out. One alone takes its frames and keeps its moments as if nothing was shared."""
        key = (cfg.source_type, cfg.source, self._light_of(cfg))
        if cfg.enabled and not self.keeps_stream(cfg):
            self._camera_of[cfg.id] = key
            self._light_delay_of[cfg.id] = cfg.triggers["light_delay_s"]
        else:
            self._camera_of.pop(cfg.id, None)
            self._light_delay_of.pop(cfg.id, None)
        users = sum(camera == key for camera in self._camera_of.values())
        live.shares_camera = cfg.id in self._camera_of and users > 1

    def _shared_light_delay(self, cfg: SensorConfig) -> float:
        """How long the light is given before the picture: the longest of the sensors sharing it."""
        key = self._camera_of.get(cfg.id)
        delays = [self._light_delay_of.get(i, 0.0) for i, k in self._camera_of.items() if k == key]
        return max([cfg.triggers["light_delay_s"], *delays])

    async def _paused_for_benchmark(self, cfg: SensorConfig) -> None:
        """A sensor during the speed test: no checks; a sound sensor lets go of its stream."""
        if cfg.is_sound:
            self.stop_listening(cfg.id)
            heard = self.live_state(cfg.id).sound
            if heard is not None:
                await self._nothing_heard(cfg, heard)

    async def _own_flash(self, cfg: SensorConfig) -> bool:
        """The sensor's light is the flash of the ESP32 camera of ours it takes its pictures from, and
        the camera takes a picture with it itself (firmware 1.4.0 on): then the picture is asked for
        with the flash (?flash=), and the light is not switched through Home Assistant (switched
        there, it could not be switched while the device was away from Home Assistant, and the
        picture was dark). Looked up in Home Assistant's registry once in RUNTIME["own_flash_check_s"]."""
        entity = cfg.triggers["light_entity"]
        if not entity or cfg.source_type != "http" or cfg.source not in self.camera_uses.flash:
            return False
        host = urlsplit(cfg.source).hostname or ""
        known = self._own_flashes.get((entity, host))
        if known is not None and time.time() - known[1] < RUNTIME["own_flash_check_s"]:
            return known[0]
        try:
            entities, _ = await self.ha.registries()
            address = await esphome.address_of(host)  # a camera reached by its name: found by its address
            own = esphome.own_flash(address, entity, entities, await self.ha.raw_states())
        except Exception as err:  # noqa: BLE001 - Home Assistant not reachable: as it was
            log.debug("Sensor %s: could not look up its light: %s", cfg.slug, redact(str(err)))
            own = known[0] if known is not None else False
        self._own_flashes[(entity, host)] = (own, time.time())
        return own

    async def _grab_flashed(self, cfg: SensorConfig, only_dark: bool, delay: float) -> tuple[bytes, bool]:
        """A frame from the camera with its own flash, on ``delay`` seconds before it; ``only_dark``: the
        camera switches it on only when the picture it keeps ready is dark (it looks all the time).
        Whether it was lit."""
        timing.captured()
        with timing.step("grab"):
            flash_ms = round(min(delay, ESPHOME["flash_max_s"]) * 1000)  # the camera's limit
            dark = RUNTIME["light_dark_below"] if only_dark else None
            data = await self.grabber.grab(
                cfg.source_type, cfg.source, flash_ms, dark, self.camera_for(cfg), cfg.triggers["flash_level"]
            )
        lit = self.camera_uses.flashed.get(cfg.source, True) if only_dark else True
        return data, lit

    async def _grab_lit(self, cfg: SensorConfig, delay: float, until: float | None = None) -> bytes | None:
        """A frame taken in the sensor's light, ``delay`` seconds after it came on: by its camera's own
        flash, or with the light switched on through Home Assistant (held until ``until``, or the end of
        the sensor's burst: ``_light_after``). None when that light could not be switched on."""
        if await self._own_flash(cfg):
            data, _ = await self._grab_flashed(cfg, only_dark=False, delay=delay)
            return data
        wait = await self._light_before(cfg, delay)
        try:
            if wait is None:
                return None
            return await self._grab_in_light(cfg, wait)
        finally:
            self._light_after(cfg, until)

    async def _capture_in_light(
        self, cfg: SensorConfig, delay: float, sharers: tuple[int, ...] = ()
    ) -> tuple[SharedFrame | None, bool, str | None]:
        """The picture a check of a sensor with a light takes, whether it was lit, and the light's error
        ("": switched on; None: not tried): in the light; with light only when dark, without it while the
        picture is light enough (decoded here to tell). No picture when the light could not be switched
        on. With ``sharers`` (the sensors sharing the picture) the light is held until the last of their
        bursts ends, so it does not go off between the checks of one of them."""
        taken_at = time.time()
        until = None
        if sharers:
            until = max(burst_until(live) for i in sharers if (live := self.live.get(i)) is not None)
        if cfg.triggers["light_when"] == "dark" and await self._own_flash(cfg):
            # The camera's own flash only when it is dark: the camera decides from what it sees.
            data, lit = await self._grab_flashed(cfg, only_dark=True, delay=delay)
            return SharedFrame(data, imaging.decode, taken_at), lit, None
        if cfg.triggers["light_when"] == "dark":
            # Another light only when it is dark: a frame without it first.
            data = await self._fetch(cfg)
            with timing.step("decode"):
                image = await asyncio.to_thread(imaging.decode, data)
            if imaging.brightness(image) >= RUNTIME["light_dark_below"]:
                return SharedFrame(data, lambda _: image, taken_at), False, None
            taken_at = time.time()
            lit_data = await self._grab_lit(cfg, delay, until)
            error = await self._light_error(cfg)
            if lit_data is None:  # the light could not be switched on: the frame without it
                return SharedFrame(data, lambda _: image, taken_at), False, error
            return SharedFrame(lit_data, imaging.decode, taken_at), True, error
        lit_data = await self._grab_lit(cfg, delay, until)
        frame = None if lit_data is None else SharedFrame(lit_data, imaging.decode, taken_at)
        return frame, lit_data is not None, await self._light_error(cfg)

    async def _light_error(self, cfg: SensorConfig) -> str | None:
        """Why the sensor's light could not be switched on in its last try ("": it was); None: its camera's
        own flash, which is not switched through Home Assistant (``_own_flash``, looked up once a while)."""
        return None if await self._own_flash(cfg) else self.live_state(cfg.id).light_error

    def _sharers(self, cfg: SensorConfig) -> tuple[int, ...]:
        """The sensors that share pictures with this one (its camera and light: ``_note_camera``)."""
        key = self._camera_of.get(cfg.id)
        return tuple(i for i, k in self._camera_of.items() if k == key) if key is not None else (cfg.id,)

    async def _grab_in_its_light(self, cfg: SensorConfig) -> tuple[SharedFrame, bool] | None:
        """``_capture_in_light``, together with the other sensors on the camera with the same light asking
        now: the light switched on once, given the longest delay of them and held through the longest of
        their bursts, one picture decoded once. Whether the light could be switched on is told on each of
        them. None: no picture (the light could not be switched on)."""
        live = self.live_state(cfg.id)
        if not live.shares_camera:
            frame, lit, _ = await self._capture_in_light(cfg, cfg.triggers["light_delay_s"])
            return None if frame is None else (frame, lit)
        delay = self._shared_light_delay(cfg)
        key = ("light", cfg.source_type, cfg.source, self._light_of(cfg), frozen(self.camera_for(cfg)))
        frame, lit, error = await self.shared_frames.together(
            key, lambda: self._capture_in_light(cfg, delay, self._sharers(cfg))
        )
        if error is not None:  # the light was tried: the same for each sensor that shares it
            entity = cfg.triggers["light_entity"]
            if error and error != live.light_error:
                log.warning("Sensor %s: could not switch on %s: %s", cfg.slug, entity, error)
            live.light_error = error
            if error:
                live.light_error_entity = entity
        check = timing.current()
        if frame is not None and check is not None:
            check.captured_at = frame.taken_at
        return None if frame is None else (frame, lit)

    async def _light_before(self, cfg: SensorConfig, delay: float) -> float | None:
        """Hold the sensor's light on for a check (see lights.py).

        Returns the seconds until it is bright, or None without a light (or when it could not be
        switched on: the check goes on without it).
        """
        entity = cfg.triggers["light_entity"]
        live = self.live_state(cfg.id)
        if not entity:
            return None
        if live.light_off_task:
            live.light_off_task.cancel()  # still held from the previous check of a burst
            live.light_off_task = None
        light = await self.lights.hold(entity, f"check:{cfg.id}")
        if light.error:  # the check goes on without the light
            if light.error != live.light_error:
                log.warning("Sensor %s: could not switch on %s: %s", cfg.slug, entity, light.error)
            live.light_error, live.light_error_entity = light.error, entity
            return None
        live.light_error = ""
        return self.lights.wait_s(entity, delay) or 0.0

    async def _grab_in_light(self, cfg: SensorConfig, wait: float) -> bytes:
        """A frame taken in the light, ``wait`` seconds after it came on.

        Many cameras hand out a picture they took before (an ESP32 camera keeps one ready, taken
        right after the previous one was fetched — up to 10 s earlier by default), and only
        adjust their exposure between pictures. So while the light warms up, frames are fetched
        and thrown away: the stale one goes, and the camera adjusts to the light. The frame after
        that is the one checked. An RTSP stream is live already: it just waits.
        """
        if cfg.source_type == "rtsp":
            if wait:
                await asyncio.sleep(wait)
            return await self._fetch(cfg)
        deadline = time.time() + wait
        while True:
            await self.grabber.grab(cfg.source_type, cfg.source, camera=self.camera_for(cfg))  # thrown away
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(RUNTIME["light_warmup_interval_s"], remaining))
            if deadline - time.time() <= 0:
                break
        return await self._fetch(cfg)

    def _light_after(self, cfg: SensorConfig, until: float | None = None) -> None:
        """Let go of the light — after the burst (or ``until``, the last burst of the sensors sharing the
        picture), so it does not flash for every check of it."""
        entity = cfg.triggers["light_entity"]
        live = self.live_state(cfg.id)
        if not entity or live.light_off_task or not self.lights.held(entity, f"check:{cfg.id}"):
            return
        end = burst_until(live, cfg.face_burst_on, cfg.plate_burst_on)
        wait = max(0.0, max(end, until or 0.0) - time.time())

        async def off() -> None:
            await asyncio.sleep(wait)
            live.light_off_task = None
            await self.lights.release(entity, f"check:{cfg.id}")

        live.light_off_task = self._spawn(off())

    async def _light_sweep_loop(self) -> None:
        last_error = ""
        while True:
            await asyncio.sleep(RUNTIME["light_sweep_s"])
            try:
                await self.lights.sweep()
                last_error = ""
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - the leases of closed views must still end
                error = redact(str(err)) or type(err).__name__
                if error != last_error:
                    log.exception("Letting go of the lights of closed views failed")
                last_error = error

    def frame_for_view(self, sensor_id: int) -> tuple[str, bytes] | None:
        """For a sensor with a light: the frame of its last check, unless the light is on right now.

        The UI must not take frames in the dark; while a view holds the light (and it had time to
        get bright), it shows fresh frames like any other sensor.
        """
        cfg = self.load_sensor(sensor_id)
        if cfg is None or not cfg.triggers["light_entity"]:
            return None
        if self.lights.wait_s(cfg.triggers["light_entity"], cfg.triggers["light_delay_s"]) == 0.0:
            return None
        live = self.live.get(sensor_id)
        return live.frames[-1] if live is not None and live.frames else None

    async def probe(self, cfg: SensorConfig) -> None:
        """Cheap check: compare the region with the last classified frame; classify only if it changed."""
        with timing.checking():  # a check it starts counts from the frame it asked for
            await self._probe(cfg)

    async def _probe(self, cfg: SensorConfig) -> None:
        live = self.live_state(cfg.id)
        live.last_probe = time.time()
        entity = cfg.triggers["light_entity"]
        if entity and self.lights.wait_s(entity, 0.0) is not None:
            # The light is on (a burst of checks, or someone looking): a frame now is lit and the
            # baseline is not, so every comparison would look like a change. Compare later.
            return
        try:
            frame_id, data, _ = await self._grab_for_check(cfg)
            # Only for the signature: decoded small (a check that follows decodes it whole).
            with timing.step("decode"):
                small = await asyncio.to_thread(imaging.decode_for_signature, data, cfg.roi)
        except (SourceError, OSError) as err:
            # As a full check (run_once): the page and Home Assistant say the same.
            if live.available is not False:
                log.warning("Sensor %s: camera unavailable: %s", cfg.slug, err)
            live.available, live.error = False, redact(str(err))
            await self._send(cfg, topics(cfg.slug)["availability"], "offline", retain=True)
            return
        if live.available is False:  # the camera answers again: no check may follow to say so
            live.available, live.error = True, ""
            await self._send(cfg, topics(cfg.slug)["availability"], "online", retain=True)
        # With a light, the probe frame (taken without it) is only for comparing: the check
        # itself takes a new frame in the light.
        lit = bool(cfg.triggers["light_entity"])
        if live.signature is None:
            # No baseline (first run or the region changed). With a light this frame is the
            # baseline (checks in the light never set one); without, check it, which sets one.
            if lit:
                live.signature = await asyncio.to_thread(imaging.region_signature, small, cfg.roi)
            else:
                await self.run_once(cfg, data=data, frame_id=frame_id)
            return
        signature = await asyncio.to_thread(imaging.region_signature, small, cfg.roi)
        score = imaging.change_score(live.signature, signature)
        live.change_score = score
        if score >= cfg.triggers["change_share"]:
            now = time.time()
            live.burst_until = now + cfg.triggers["burst_duration_s"]
            live.last_trigger = {"source": "change", "detail": f"{score:.1%} of the region changed", "at": now}
            if lit:
                live.signature = signature
                await self.run_once(cfg)
            else:
                await self.run_once(cfg, data=data, frame_id=frame_id)

    @staticmethod
    def camera_for(cfg: SensorConfig) -> dict | None:
        """How an ESP32 camera of ours is set up for this sensor's pictures (the grabber sends it to
        a camera that answered as ours; settings.camera_settings). None: not a snapshot address."""
        if cfg.source_type != "http" or cfg.is_sound:
            return None
        return camera_settings(cfg.triggers, cfg.kind)

    async def grab(self, cfg: SensorConfig) -> tuple[str, bytes]:
        """A frame for this sensor, kept as its latest (with its id)."""
        data = await self._fetch(cfg)
        return self.live_state(cfg.id).remember(data), data

    async def _fetch(self, cfg: SensorConfig) -> bytes:
        """A frame from the sensor's camera (with a stream it keeps open: what it saw between checks too)."""
        timing.captured()
        live = self.live_state(cfg.id)
        now = time.time()
        standby = self.keeps_stream(cfg)
        burst = standby and in_burst(live, now, cfg.face_burst_on, cfg.plate_burst_on)
        focus, kinds = self.stream_focus(cfg)
        with timing.step("grab"):
            scan = self.stream_scan(cfg, kinds) if focus else None
            stream: dict = {"standby": True, "burst": burst} if standby else {}
            if focus:
                stream.update(focus=focus, scan=scan)
            data = await self.grabber.grab(cfg.source_type, cfg.source, camera=self.camera_for(cfg), **stream)
            looks = self.grabber.looks(cfg.source) if scan is not None else []
        live.face_looks = [look for look in looks if isinstance(look.found, faces.Face)]
        live.plate_looks = [look for look in looks if isinstance(look.found, plates.Found)]
        return data

    @staticmethod
    def keeps_stream(cfg: SensorConfig) -> bool:
        """An object sensor with faces or plates on a stream keeps it open between its checks
        (RUNTIME["stream_standby_s"]): a burst of checks then has every frame at once. Not when it
        checks no more often for them (SensorConfig.face_burst_on, plate_burst_on): only its
        regular checks look."""
        return cfg.source_type in ("rtsp", "ha_camera") and (cfg.face_burst_on or cfg.plate_burst_on)

    def stream_focus(self, cfg: SensorConfig) -> tuple[list[list[float]], list[str]]:
        """Where a stream (an RTSP address, or a Home Assistant camera's own stream:
        FrameGrabber._grab_ha_stream) looks closely between the checks, and for what: the head
        regions of the last check's persons while looking for a face (FACES["burst_*"]), and its
        vehicles without a car named surely by its plate while a burst of checks runs (a trigger's,
        or a face's), at most PLATES["max_vehicles"], the largest first. Normalised boxes, and
        "face" or "plate" for each; none: nothing is looked for."""
        live = self.live_state(cfg.id)
        now = time.time()
        if cfg.source_type not in ("rtsp", "ha_camera"):
            return [], []
        boxes: list[list[float]] = []
        kinds: list[str] = []
        if cfg.face_burst_on and live.face_burst.until > now:
            n = 10000  # faces.head_region works in pixels
            for d in live.detections:
                if d["key"] == "person" and not d.get("filtered"):
                    boxes.append([v / n for v in faces.head_region(d["box"], n, n)])
                    kinds.append("face")
        if cfg.plate_burst_on and in_burst(live, now, cfg.face_burst_on, True):
            vehicles = [
                d["box"]
                for d in live.detections
                if d["key"] in VEHICLE_CLASSES
                and not d.get("filtered")
                and (live.plate_frame is None or plates.readable(d["box"], live.plate_frame))
                and not ((d.get("plate") or {}).get("state") == "match" and (d.get("plate") or {}).get("sure"))
            ]
            vehicles.sort(key=lambda b: -(b[2] - b[0]) * (b[3] - b[1]))
            for box in vehicles[: PLATES["max_vehicles"]]:
                boxes.append(list(box))
                kinds.append("plate")
        return boxes, kinds

    def stream_scan(self, cfg: SensorConfig, kinds: list[str]) -> Scan | None:
        """How a stream looks between two checks (RtspStream) in the regions of ``kinds``
        (stream_focus): the face detector in a head region, each face ranked by faces.look_rank;
        the plate finder in a vehicle's, its best plate ranked by plates.look_rank. None: neither
        model is loaded yet."""
        face_model = self.wanted_faces() if "face" in kinds else None
        plate_model = self.wanted_plates() if "plate" in kinds else None
        if face_model is None and plate_model is None:
            return None
        min_px = self.face_limits(cfg)["min_face_px"] if face_model is not None else 0.0

        sem = self._sem
        plates_at = [0.0]  # when the plate finder last ran (PLATES["scan_interval_s"])
        counts = self.live_state(cfg.id).scan_counts

        def scan(
            crops: list, offsets: list[tuple[int, int]], size: tuple[int, int], regions: list[int], steps: list[int]
        ) -> list:
            result: list[tuple[tuple, object] | None] = [None] * len(crops)
            counts["frames"] += 1
            if sem.locked():
                # As many model runs as RUNTIME["max_concurrent_inferences"] allows are running (the
                # checks'): this frame is not looked at, rather than one more model's memory at once.
                counts["busy"] += 1
                return result
            heads = [n for n, region in enumerate(regions) if kinds[region] == "face"]
            if face_model is not None and heads:
                for n, face in zip(heads, face_model.detector.detect([crops[n] for n in heads]), strict=True):
                    if face is not None:
                        moved = face.moved(offsets[n][0], offsets[n][1], float(steps[n]))
                        result[n] = (faces.look_rank(moved, min_px, size), moved)
            if plate_model is not None and time.monotonic() - plates_at[0] >= PLATES["scan_interval_s"]:
                plates_at[0] = time.monotonic()
                for n, region in enumerate(regions):
                    if kinds[region] != "plate":
                        continue
                    found = plate_model.finder.find(crops[n])
                    if found:
                        counts["plates"] += 1
                        best = max(found, key=plates.look_rank)
                        (dx, dy), k = offsets[n], steps[n]
                        x1, y1, x2, y2 = best.box
                        moved = plates.Found((x1 * k + dx, y1 * k + dy, x2 * k + dx, y2 * k + dy), best.score)
                        result[n] = (plates.look_rank(moved), moved)
            return result

        return scan

    async def _grab_for_check(self, cfg: SensorConfig) -> tuple[str, bytes, SharedFrame | None]:
        """A frame for a check without a light: together with the other sensors on the camera asking now."""
        live = self.live_state(cfg.id)
        if not live.shares_camera:
            return *(await self.grab(cfg)), None
        with timing.step("grab"):
            frame = await self.shared_frames.get(cfg.source_type, cfg.source, self.camera_for(cfg))
        check = timing.current()
        if check is not None:
            check.captured_at = frame.taken_at
        return live.remember(frame.data), frame.data, frame

    async def run_once(
        self,
        cfg: SensorConfig,
        data: bytes | None = None,
        image: Image.Image | None = None,
        frame_id: str | None = None,
    ) -> None:
        """One check: take a frame (or use the one given), then hand it to the sensor's kind.

        A frame the camera could not deliver makes the sensor unavailable in Home Assistant.
        Without a light, the frame also becomes the baseline of change detection. At debug level
        it logs how long the check took, part by part (timing.py).
        """
        with timing.checking() as check:
            done = await self._run_once(cfg, data, image, frame_id)
            if done and log.isEnabledFor(logging.DEBUG):
                log.debug("Sensor %s: check %s", cfg.slug, check.summary())

    async def _run_once(
        self, cfg: SensorConfig, data: bytes | None, image: Image.Image | None, frame_id: str | None
    ) -> bool:
        """run_once; False when the camera gave no frame."""
        live = self.live_state(cfg.id)
        t = topics(cfg.slug)
        live.last_run = time.time()
        # The moment it was to look again has come: cleared also when the camera gives no frame, as one
        # that has passed would make the sensor ask a camera that is away again and again, without a
        # pause. A check before it (a quick one after a trigger) is not that look, and leaves it standing.
        again = 0 < live.recheck_at <= live.last_run
        if again:
            live.recheck_at = 0.0
            # A trigger came meanwhile: one of its quick checks, the other picture still comes after them.
            again = not in_burst(live, live.last_run, cfg.face_burst_on, cfg.plate_burst_on)
        lit = False  # the frame was taken with the sensor's light on
        shared = None
        try:
            if data is None and cfg.triggers["light_entity"]:
                got = await self._grab_in_its_light(cfg)
                if got is None:  # the light could not be switched on: the check goes on without it
                    frame_id, data, shared = await self._grab_for_check(cfg)
                else:
                    shared, lit = got
                    frame_id, data = live.remember(shared.data), shared.data
            elif data is None:
                frame_id, data, shared = await self._grab_for_check(cfg)
            if image is None:
                with timing.step("decode"):
                    image = await shared.image() if shared else await asyncio.to_thread(imaging.decode, data)
        except (SourceError, OSError) as err:
            if live.available is not False:
                log.warning("Sensor %s: camera unavailable: %s", cfg.slug, err)
            live.available, live.error = False, redact(str(err))
            await self._send(cfg, t["availability"], "offline", retain=True)
            return False
        live.available, live.error = True, ""
        # Change detection compares frames without the light (probe), so a frame taken in the
        # light is no baseline for it: every probe would look like a change.
        if not lit:
            signature = await asyncio.to_thread(imaging.region_signature, image, cfg.roi)
            if live.signature is not None:
                live.change_score = imaging.change_score(live.signature, signature)
            live.signature = signature
        await self._send(cfg, t["availability"], "online", retain=True)
        if cfg.is_objects:
            live.analysed.append((frame_id, data))
            # The frame on screen changes together with its boxes, once they are found (the UI
            # draws the boxes of live.detections on live.frame_id).
            await self._run_objects(cfg, image, frame_id)
            return True
        live.frame_id = frame_id
        if cfg.is_reading:
            await self._run_reading(cfg, image, lit, again)
            return True
        await self._run_states(cfg, image)
        return True

    async def _run_states(self, cfg: SensorConfig, image: Image.Image) -> None:
        """One check of a state sensor: classify the region, debounce, publish, keep history."""
        live = self.live_state(cfg.id)
        t = topics(cfg.slug)
        if cfg.id not in self.heads and cfg.id in self.training:
            # Its first model is being trained, or a head of an older format retrained after an
            # update: "unknown" until then would be wrong. The training checks again when done.
            return
        with timing.step("classify"):
            probs = await self.classify_image(cfg, image)
        if probs:
            top, confidence = max(probs.items(), key=lambda kv: kv[1])
        else:
            top, confidence = UNKNOWN_STATE, 0.0
        live.probs, live.top, live.confidence = probs, top, confidence
        value = top if probs and confidence >= cfg.threshold else UNKNOWN_STATE
        changed = live.debouncer.update(value, cfg.debounce)
        now = time.time()
        if changed:
            live.changes.append(now)

        crop = imaging.crop(image, cfg.roi)
        await self._send(cfg, t["state"], live.debouncer.published or UNKNOWN_STATE, retain=True)
        await self._send(cfg, t["confidence"], percent(confidence), retain=True)
        await self._send(
            cfg,
            t["attributes"],
            {
                # Whole percent, like the confidence: a value that changes at every check makes Home
                # Assistant store the state again each time.
                "probabilities": {k: round(v, 2) for k, v in probs.items()},
                "top_state": top,
                "trained": bool(probs),
                "last_trigger": trigger_for_ha(live.last_trigger),
            },
            retain=True,
        )
        exif = imaging.frame_exif(timing.captured_at(), imaging.region_box(cfg.roi))
        await self._send_on_change(
            cfg, t["image"], live.debouncer.published, lambda: imaging.encode_jpeg(crop, 80, exif)
        )
        timing.lap("publish")

        reason = None
        if probs:
            rules = self.review_rules(cfg)
            recent = sum(1 for ts in live.changes if now - ts <= rules["flip_window_s"])
            reason = review_reason(rules, confidence, cfg.threshold, recent, now - live.last_flag, random.random())
            if reason:
                live.last_flag = now
        if changed or reason:
            await asyncio.to_thread(
                self._record_prediction,
                cfg.id,
                image,
                top,
                live.debouncer.published,
                confidence,
                probs,
                changed,
                reason,
            )
            if reason:
                await self.publish_review_count()
        timing.lap("history")

    def _record_prediction(
        self,
        sensor_id: int,
        image: Image.Image,
        top: str,
        published: str | None,
        confidence: float,
        probs: dict[str, float],
        changed: bool,
        reason: str | None,
    ) -> None:
        """A history row of a state sensor; ``reason`` puts it in the review queue."""
        frame = self.storage.save_history(sensor_id, image)
        with self.db.session() as s:
            s.add(
                Prediction(
                    sensor_id=sensor_id,
                    state_key=top,
                    published_key=published,
                    confidence=confidence,
                    probs={k: round(v, 4) for k, v in probs.items()},
                    frame=frame,
                    is_change=changed,
                    review_reason=reason,
                    reviewed=reason is None,
                )
            )

    async def classify_image(self, cfg: SensorConfig, image: Image.Image) -> dict[str, float]:
        head = self.heads.get(cfg.id)
        if head is None or self.embedder is None or head.backbone != self.embedder.spec.id:
            return {}
        crop = imaging.crop(image, cfg.roi)
        async with timing.slot(self._sem):
            vector = await asyncio.to_thread(self.embedder.embed, [crop])
        return head.predict(vector, cfg.state_keys)[0]
