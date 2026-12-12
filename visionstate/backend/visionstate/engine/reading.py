"""One check of a reading sensor: read the number, check it, publish it, keep history.

A sensor reads its own reading and each of its items (engine/items.py) from the same picture, each a
``Part`` with its own region, settings, state, topics and history rows (its key as the state key)."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import UTC, date, datetime, timedelta

from PIL import Image
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import change_limit, dials, imaging, readers, timing, turns
from ..db import Prediction, Sensor, stat_row, stat_rows, watch_row
from ..mqtt import rate_unit
from ..redact import redact
from ..settings import (
    COUNTER_LIMIT,
    READING,
    READING_KEY,
    REMINDER,
    TURNING,
    VERSION,
    extra_digits,
    merge_item,
    merge_reading,
)
from .base import RuntimeBase
from .items import Part, item_part, item_rois, own_part
from .logic import percent, reading_verdict, trigger_for_ha
from .models import ModelsMixin
from .publishing import PublishingMixin
from .state import Debouncer, ItemLive, SensorConfig

log = logging.getLogger(__name__)

CAMERA_CHANGED = "camera changed"  # the rejection reason while a camera's picture has another size


class ReadingChecksMixin(ModelsMixin, PublishingMixin, RuntimeBase):
    async def _run_reading(self, cfg: SensorConfig, image: Image.Image, lit: bool = False) -> None:
        """One check of a reading sensor: its own reading, then each of its items, from one picture.

        While the camera's picture has another size than the region was drawn on, nothing is read
        (_camera_changed). An item that fails does not hold the others back: its error is logged once
        and shown with it."""
        live = self.live_state(cfg.id)
        items = cfg.reading.get("items") or []
        for gone in set(live.items) - {item["key"] for item in items}:
            del live.items[gone]  # removed: a new item with its key starts over
        own = own_part(cfg, live)
        await self._start_mode(cfg, own)
        if await self._camera_changed(cfg, image, lit):
            return
        await self._run_part(cfg, own, image, lit)
        if not items:
            return
        straightened = bool(cfg.reading.get("straighten")) and imaging.region_corners(cfg.roi) is not None
        rois = await asyncio.to_thread(item_rois, image, cfg.roi, straightened, items)
        for item in items:
            part = item_part(cfg, live, item, rois.get(item["key"]))
            try:
                await self._start_mode(cfg, part)
                await self._run_part(cfg, part, image, lit)
            except Exception as err:  # noqa: BLE001 - one item that fails does not stop the others
                error = f"{type(err).__name__}: {redact(str(err))}"
                if part.state.error != error:
                    log.warning("%s: could not read %s: %s", cfg.name, part.name, error)
                part.state.error = error

    async def _run_part(self, cfg: SensorConfig, part: Part, image: Image.Image, lit: bool) -> None:
        """One reading of a check: read the number, check it and publish it.

        A value is published after ``debounce`` equal readings in a row. Unsure, empty and
        implausible readings (a counter going down or up faster than its limit, change_limit.py;
        another value changing more than ``max_step``; a mechanical counter read with another
        number of digits than it has wheels) are rejected: the last value stays and the rejected
        reading is kept in the history and sent to the review queue — once while the same one waits
        there (same reason and value: _repeat_rejected). A counter's readings over its limit stay
        rejected however many agree, until a reading is confirmed in Review (anchor_reading); a
        check under way when that happens is dropped, as it judged by the value before.
        Every reading is counted per day (Quality tab).
        ``lit``: the frame was taken with the sensor's light switched on (kept with the reading).
        """
        state, settings = part.state, part.settings
        if settings["mode"] == "flow":
            await self._run_flow(cfg, part, image, lit)
            return
        counter = settings["mode"] == "counter"
        anchors = state.anchors
        if not state.reading_restored:
            state.reading_restored = True
            restored = await asyncio.to_thread(self._restore_reading, cfg.id, state.watch, part.key)
            if state.debouncer.published is None:
                state.debouncer.published = restored
            if counter and settings.get("dials"):
                leads = await asyncio.to_thread(self._restore_wheel_leads, cfg.id, settings, part.key)
                state.wheel_leads.extend(leads)
        try:
            with timing.step("read"):
                ahead = readers.wheel_lead(state.wheel_leads) if counter and settings.get("dials") else None
                text, used = await self.read_number(image, part.roi, settings, ahead)
        except Exception as err:  # noqa: BLE001 - reader missing or failed to load
            state.error = f"Number reader unavailable: {redact(str(err))}"
            return
        state.error = ""
        now = time.time()
        watch = state.watch
        limit = None
        if counter:
            change_limit.advance(watch, now, cfg.interval_s)
            await asyncio.to_thread(self._learn_limit, cfg.id, watch, now, part.key)
            limit = change_limit.limit(settings, watch.learned, watch.budget_s)
        if state.anchors != anchors:
            return  # a value was confirmed in Review meanwhile: this reading was judged by the one before
        last = float(state.debouncer.published) if state.debouncer.published is not None else None
        # Dials or decimals changed: a value of whole m³ says too little to judge a finer one by.
        if counter and not readers.same_precision(state.debouncer.published, settings):
            last = None
        text = readers.settle_turning_wheel(text, last, settings)
        value = readers.parse(text.text, settings)
        reason, settling = reading_verdict(text, value, last, part.threshold, settings, limit)
        # Over the limit stays rejected, however many readings agree: only an answer in Review moves it on.
        if counter and reason in change_limit.IMPLAUSIBLE and value is not None and last is not None:
            change_limit.hold(watch)
        shown = readers.format_value(value, settings)
        reader_jpeg = await asyncio.to_thread(imaging.encode_jpeg, used, 85)
        if state.anchors != anchors:
            return  # its verdict, judged by the value before, is not shown either
        state.reading = {
            "text": text.text,
            "score": round(text.score, 4),
            "value": shown,
            "reason": reason,
            "settling": settling,
            "at": now,
        }
        state.reading_image = reader_jpeg
        state.top, state.confidence = shown, text.score

        changed = False
        gauge = settings["display"] == "gauge"
        if reason is None and not settling and shown is not None:  # never let a lower reading through
            candidate = shown
            if gauge and last is not None and value is not None:
                # A gauge's needle jitters: a value that moved less than its min_change is the one sent.
                if abs(value - last) < dials.min_change(settings["gauge"] or {}) and state.debouncer.published:
                    candidate = state.debouncer.published
            changed = state.debouncer.update(candidate, 1 if gauge else part.debounce)
        if changed:
            state.changes.append(now)
            if counter and (wheels := (text.details or {}).get("wheels")):
                lead = readers.lead_sample(text.text, wheels, int(settings["digits"]))
                if lead is not None:
                    state.wheel_leads.append(lead)
        # The limit starts again when a reading confirms the published value — not with one that
        # still waits for its debounce: until then the published value is the older one.
        learned = None
        published = state.debouncer.published
        if counter and reason is None and value is not None:
            if published is not None and (changed or settling or shown == published):
                change_limit.accept(watch, now)
            learned = change_limit.observe(watch, now, value, cfg.interval_s)
        await self._publish_reading(cfg, part, image, reader_jpeg, text, shown, reason, now)
        await self._keep_reading(cfg, part, image, text, shown, reason, changed, lit, learned)

    async def _run_flow(self, cfg: SensorConfig, part: Part, image: Image.Image, lit: bool) -> None:
        """One reading of a turning dial (docs/TURNING_DIAL_PLAN.md): read its needle, count its turns
        since the last check (turns.py) and publish the flow over ``flow_window_s``.

        A needle not found or read below the threshold is rejected, and so is a move the next reading
        did not confirm (*jumped*) or one too far to count (*too fast*): they go to Review as other
        rejected readings, and the flow stays as it was. Any move (counted or not) and the first
        reading start a burst of checks of the sensor, so the dial is read often while it turns. The
        history keeps a row when it starts or stops running. The flow is not restored after a restart:
        it is what the dial does now."""
        state, settings = part.state, part.settings
        state.reading_restored = True
        try:
            with timing.step("read"):
                text, used = await self.read_number(image, part.roi, settings)
        except Exception as err:  # noqa: BLE001 - a broken picture: no needle, not a crash
            state.error = f"Dial unavailable: {redact(str(err))}"
            return
        state.error = ""
        now = time.time()
        window = float(settings["flow_window_s"])
        position = (text.details or {}).get("needle")
        reason = None
        if position is None:
            reason = "nothing read"
        elif text.score < part.threshold:
            reason = "unsure"
        else:
            seen = turns.observe(state.turns, float(position), now, window)
            reason = {turns.JUMPED: "jumped", turns.TOO_FAST: "too fast"}.get(seen)
            # It moved — also too far to count, or the count just started: read it often while it turns.
            if seen != turns.STILL:
                live = self.live_state(cfg.id)
                live.burst_until = max(live.burst_until, now + float(cfg.triggers["burst_duration_s"]))
        shown = None
        per_hour = readers.counter_rate(state.turns.samples, now, window, TURNING["min_span_s"])
        if per_hour == 0 and turns.waits(state.turns):
            per_hour = None  # it moved and the next reading says how far: not still
        if per_hour is not None and reason is None:
            _, _, factor = rate_unit(settings)
            shown = readers.format_flow(per_hour * float(settings["per_turn"]) * factor)
        was_running = readers.running(state.debouncer.published)
        if shown is not None:
            state.debouncer.update(shown, 1)
        published = state.debouncer.published
        changed = shown is not None and was_running != readers.running(published)
        if changed:
            state.changes.append(now)
        state.reading = {
            "text": text.text,
            "score": round(text.score, 4),
            "value": shown,
            "reason": reason,
            "settling": False,
            "at": now,
        }
        state.reading_image = reader_jpeg = await asyncio.to_thread(imaging.encode_jpeg, used, 85)
        state.top, state.confidence = published, text.score
        await self._publish_reading(cfg, part, image, reader_jpeg, text, None, reason, now)  # raw: the needle
        kept = published if reason is None else None
        await self._keep_reading(cfg, part, image, text, kept, reason, changed, lit)

    async def _start_mode(self, cfg: SensorConfig, part: Part) -> None:
        """A part checked in another mode than its last check (a counter made a value, a turning dial
        a counter) starts over: what it published, its limit, rate and turns say nothing about the new
        readings. Seen here, not when the settings are saved: a check may have started with them
        already (reading_mode_changed makes the next check start over, also in the same mode). The
        value is forgotten in the database again, as api.sensors did with the change: what is stored
        then is no value to judge by."""
        state = part.state
        mode = part.settings["mode"]
        if state.reading_mode is not None and state.reading_mode != mode:
            state.debouncer, state.watch, state.turns = Debouncer(), change_limit.Watch(), turns.Turns()
            state.rate_samples.clear()
            state.wheel_leads.clear()
            state.reading_restored = False
            await asyncio.to_thread(self._forget_published, cfg.id, part.key)
        state.reading_mode = mode

    def reading_mode_changed(self, sensor_id: int, key: str = READING_KEY) -> None:
        """The mode of a sensor's reading or of its item ``key`` was changed in the settings (and the
        value forgotten: api.sensors). Its next check starts over, also when the mode is changed back
        before it (_start_mode sees no other mode then), and a check under way is dropped as for a
        value confirmed in Review."""
        live = self.live.get(sensor_id)
        state = (live if key == READING_KEY else live.items.get(key)) if live is not None else None
        if state is not None:
            state.reading_mode = ""  # none: the next check's mode differs
            state.anchors += 1

    def _forget_published(self, sensor_id: int, key: str = READING_KEY) -> None:
        with self.db.session() as s:
            forget_published(s, sensor_id, key)

    async def _camera_changed(self, cfg: SensorConfig, image: Image.Image, lit: bool) -> bool:
        """Hold the readings while the camera's picture has another size than the region was drawn on.

        The region is stored as a share of the picture, so a camera that comes back from a restart
        with another size (an ESP32 camera falling back to its default, which also crops another
        part of its sensor) makes the region show something else, and the reader reads that. The
        first frame after the region or source changed sets the size (db.Sensor.frame_size). A
        frame of another size is not read: the last value stays, the problem is "camera_changed",
        the frame is kept in the history once and Home Assistant gets a notification. It ends by
        itself when the size is back, or when the user accepts the new picture or changes the
        region (both clear the stored size). Returns whether the readings are held.
        """
        live = self.live_state(cfg.id)
        size = list(image.size)
        known = cfg.frame_size
        if known is None:
            await asyncio.to_thread(self._set_frame_size, cfg.id, size)
        if known is None or known == size or cfg.roi is None:  # the whole picture: nothing moves
            if live.camera_changed is not None:
                log.info("%s: reading again, with the camera's picture at %dx%d", cfg.name, *size)
                live.camera_changed = None
                await self.camera_notice(cfg, None)
            return False
        now = time.time()
        held = live.camera_changed
        if held is None or held["to"] != size:
            log.warning(
                "%s: the camera's picture changed from %dx%d to %dx%d: readings are held until the region is checked",
                cfg.name,
                *known,
                *size,
            )
            live.camera_changed = held = {"from": known, "to": size, "since": now}
            details = {
                "text": "",
                "value": None,
                "reason": CAMERA_CHANGED,
                "roi": cfg.roi,
                "straighten": cfg.reading["straighten"],
                "app": VERSION,
                "lamp": lit,
            }
            await asyncio.to_thread(self._record_reading, cfg.id, image, None, 0.0, details, False)
            await self.camera_notice(cfg, held)
        live.reading = {"text": "", "score": 0.0, "value": None, "reason": CAMERA_CHANGED, "settling": False, "at": now}
        straighten = cfg.reading["straighten"]
        live.reading_image = await asyncio.to_thread(
            lambda: imaging.encode_jpeg(imaging.region_image(image, cfg.roi, straighten), 85)
        )
        await asyncio.to_thread(self._count_reading, cfg.id, READING_KEY, CAMERA_CHANGED)
        own, empty = own_part(cfg, live), readers.Text("", 0.0)
        await self._publish_reading(cfg, own, image, live.reading_image, empty, None, CAMERA_CHANGED, now)
        return True

    def _set_frame_size(self, sensor_id: int, size: list[int]) -> None:
        with self.db.session() as s:
            sensor = s.get(Sensor, sensor_id)
            if sensor is not None:
                sensor.frame_size = size

    async def camera_notice(self, cfg: SensorConfig, held: dict | None) -> None:
        """The notification in Home Assistant that a camera's picture changed (None: take it away)."""
        if not self.ha.enabled:
            return
        notification_id = READING["camera_notification_id"] + cfg.slug
        try:
            if held is None:
                await self.ha.call_service("persistent_notification", "dismiss", {"notification_id": notification_id})
                return
            text = (
                f"{cfg.name}: the camera's picture changed from {held['from'][0]}×{held['from'][1]} to "
                f"{held['to'][0]}×{held['to'][1]} pixels, so the region may show something else. "
                "Readings are held until the size is back, or until you check the region in VisionState."
            )
            try:
                link = await self.ha.app_path()
            except Exception:  # noqa: BLE001 - a notification without a link is still one
                link = None
            message = f"{text}\n\n[Open VisionState]({link})" if link else text
            data = {"title": REMINDER["title"], "message": message, "notification_id": notification_id}
            await self.ha.call_service("persistent_notification", "create", data)
        except Exception as err:  # noqa: BLE001 - Home Assistant restarting: the problem entity still says it
            log.warning("Could not send the notification about %s's camera: %s", cfg.name, redact(str(err)))

    async def _publish_reading(
        self,
        cfg: SensorConfig,
        part: Part,
        image: Image.Image,
        reader_jpeg: bytes,
        text: readers.Text,
        shown: str | None,
        reason: str | None,
        now: float,
    ) -> None:
        """Send a reading's value (the last accepted one), confidence, images and diagnostics.

        ``reader_jpeg`` is what the reader saw (the region after display processing). An item has no
        confidence entity and no picture of its region: its confidence is an attribute."""
        state, t = part.state, part.topics
        flow = part.settings["mode"] == "flow"
        published = state.debouncer.published
        if published is not None:
            await self._send(cfg, t["state"], published, retain=True)
        # A turning dial's read is its needle, which moves at every check while it turns: it is only
        # in the raw reading (a diagnostic), or every check would be a new row in Home Assistant.
        running = readers.running(published)
        shows = (running, reason) if flow else (published, text.text, reason)
        if part.item is None:
            live = self.live_state(cfg.id)
            await self._send(cfg, t["confidence"], percent(text.score), retain=True)
            attributes = {"rejected": reason, "last_trigger": trigger_for_ha(live.last_trigger)}
            if not flow:
                attributes = {"read_text": text.text, **attributes}
            await self._send(cfg, t["attributes"], attributes, retain=True)
        else:
            item_attributes = {"rejected": reason, "confidence": percent(text.score)}
            if not flow:
                item_attributes = {"read_text": text.text, **item_attributes}
            await self._send_on_change(cfg, t["attributes"], shows, lambda: item_attributes)
        if flow and published is not None:
            await self._send(cfg, t["running"], "ON" if running else "OFF", retain=True)
        # A turning dial's needle moves at every check while it runs: its pictures go when it starts
        # or stops, or its problem changes (Home Assistant keeps every new picture).
        if "image" in t:
            captured, roi, straighten = timing.captured_at(), part.roi, part.settings["straighten"]

            def picture() -> bytes:  # only made when it is sent (in a thread: a straightened region is warped)
                crop = imaging.region_image(image, roi, straighten)
                return imaging.encode_jpeg(crop, 80, imaging.frame_exif(captured, imaging.region_box(roi)))

            await self._send_on_change(cfg, t["image"], shows, picture)
        await self._send_on_change(cfg, t["reader_image"], shows, lambda: reader_jpeg)
        await self._send_reading_diagnostics(cfg, part, text.text, shown, reason, now)
        timing.lap("publish")

    async def _keep_reading(
        self,
        cfg: SensorConfig,
        part: Part,
        image: Image.Image,
        text: readers.Text,
        shown: str | None,
        reason: str | None,
        changed: bool,
        lit: bool = False,
        learned: tuple[float, float] | None = None,
    ) -> None:
        """Count the reading for the day, and keep it in the history when the value changed, it was
        rejected (it goes to review, unless the same one already waits there: _repeat_rejected) or
        it was picked for a spot check.

        With it go what the reader told about it (which reader, the wheels) and the app version,
        so an export says how each reading was made; an item's name and key. Counters: ``learned``
        is what the reading adds to the day's limit (change_limit.observe), and their Watch is stored."""
        state, settings, key = part.state, part.settings, part.key
        mode = settings["mode"]
        watch = state.watch if mode == "counter" else None
        published = state.debouncer.published
        await asyncio.to_thread(self._count_reading, cfg.id, key, reason, learned, watch, published, mode)
        spot = reason is None and not changed and random.random() < float(settings["spot_rate"])
        if changed or reason is not None or spot:
            # The region it was read in (whether straightened, and its pointer dials): the frame is
            # whole, and the region may be moved later.
            details = {
                "text": text.text,
                "value": shown,
                "reason": reason,
                **({"item": key, "item_name": part.name, "display": settings["display"]} if part.item else {}),
                "roi": part.roi,
                "straighten": settings["straighten"],
                **({"dials": settings["dials"]} if settings.get("dials") else {}),
                **({"gauge": settings["gauge"]} if settings["display"] == "gauge" else {}),
                **(text.details or {}),
                "app": VERSION,
                "lamp": lit,
            }
            review = "rejected" if reason is not None else "spot_check" if spot else None
            if reason is not None and await asyncio.to_thread(self._repeat_rejected, cfg.id, reason, shown, key):
                return
            value = published if reason is None else None
            await asyncio.to_thread(
                self._record_reading, cfg.id, image, value, text.score, details, changed, review, mode, key
            )
            if review:
                await self.publish_review_count()

    async def _send_reading_diagnostics(
        self, cfg: SensorConfig, part: Part, text: str, shown: str | None, reason: str | None, now: float
    ) -> None:
        """The diagnostic entities of a reading: raw reading, problem, accepted share, rate."""
        state, settings, t = part.state, part.settings, part.topics
        await self._send(cfg, t["raw"], shown or text or "-", retain=True)
        await self._send(cfg, t["problem"], readers.problem_key(reason), retain=True)
        state.reads.append((now, reason is None))
        share = readers.accepted_share(state.reads, now, READING["accepted_window_s"])
        if share is not None:
            await self._send(cfg, t["accepted"], f"{share:g}", retain=True)
        if settings["mode"] != "counter":
            return
        if reason is None and state.debouncer.published is not None:
            state.rate_samples.append((now, float(state.debouncer.published)))
        window = float(settings["rate_window_min"]) * 60
        per_hour = readers.counter_rate(state.rate_samples, now, window, READING["rate_min_span_s"])
        if per_hour is not None:
            _, _, factor = rate_unit(settings)
            await self._send(cfg, t["rate"], f"{per_hour * factor:.4g}", retain=True)

    def _count_reading(
        self,
        sensor_id: int,
        key: str,
        reason: str | None,
        learned: tuple[float, float] | None = None,
        watch: change_limit.Watch | None = None,
        published: str | None = None,
        mode: str | None = None,
    ) -> None:
        """``mode``: the mode the check ran in; its Watch is not stored when the reading has another one
        now (_still_in_mode)."""
        day = datetime.now().date().isoformat()  # local time: "today" as the user sees it
        with self.db.session() as s:
            row = stat_row(s, sensor_id, key, day)
            row.reads += 1
            if reason is None:
                row.accepted += 1
            else:
                row.rejected = {**row.rejected, reason: row.rejected.get(reason, 0) + 1}
            if learned is not None:
                row.peak = max(row.peak or 0.0, learned[0])
                row.total = (row.total or 0.0) + learned[1]
            if watch is not None and _still_in_mode(s, sensor_id, mode, key):
                _store_watch(s, sensor_id, watch, published, key)

    def _learn_limit(self, sensor_id: int, watch: change_limit.Watch, now: float, key: str = READING_KEY) -> None:
        """Work out what a counter's limit learned from its days: once an hour, and on a new day."""
        today = date.today()
        if now - watch.learned_at < COUNTER_LIMIT["relearn_s"] and watch.learned_day == today.isoformat():
            return
        first = (today - timedelta(days=COUNTER_LIMIT["learn_days"] - 1)).isoformat()
        with self.db.session() as s:
            days = [
                (row.peak or 0.0, row.total or 0.0)
                for row in stat_rows(s, sensor_id, key, first)
                if row.peak is not None
            ]
        watch.learned, watch.days = change_limit.learn(days), len(days)
        watch.learned_at, watch.learned_day = now, today.isoformat()

    def _restore_wheel_leads(self, sensor_id: int, settings: dict, key: str = READING_KEY) -> list[int]:
        """After a restart: what a counter's last accepted new values with pointer dials said about how
        far its last wheel runs ahead of the ×0.1 dial (readers.lead_sample), oldest first — those read
        with as many digits and dials as it has now, and not marked misread in Review."""
        digits = int(settings["digits"])
        length = digits + extra_digits(settings)
        with self.db.session() as s:
            rows = s.scalars(
                select(Prediction.probs)
                .where(
                    Prediction.sensor_id == sensor_id,
                    Prediction.state_key == key,
                    Prediction.published_key.is_not(None),
                    Prediction.is_change.is_(True),  # as the checks learn it: new values, not spot checks
                    or_(Prediction.read_ok.is_(None), Prediction.read_ok.is_(True)),  # not misread
                )
                .order_by(Prediction.created_at.desc())
                .limit(READING["dial_wheel_lead_samples"])
            ).all()
        leads = []
        for probs in reversed(rows):
            text, wheels = (probs or {}).get("text") or "", (probs or {}).get("wheels")
            if len(text) == length and wheels and (lead := readers.lead_sample(text, wheels, digits)) is not None:
                leads.append(lead)
        return leads

    def _restore_reading(self, sensor_id: int, watch: change_limit.Watch, key: str = READING_KEY) -> str | None:
        """After a restart: the last published value (so the checks go on from it) and a counter's
        Watch as it was stored.

        A value stored with the Watch is newer than the history's when it was accepted later (the
        history keeps changes only; a value confirmed in Review is only stored there). Without a
        stored Watch (the first start since there is one), the time of the last published value
        stands in for when the counter was last seen."""
        with self.db.session() as s:
            last = s.execute(
                select(Prediction.published_key, Prediction.created_at)
                .where(
                    Prediction.sensor_id == sensor_id,
                    Prediction.state_key == key,
                    Prediction.published_key.is_not(None),
                )
                .order_by(Prediction.created_at.desc())
                .limit(1)
            ).first()
            stored = watch_row(s, sensor_id, key)
            value, at = (last.published_key, _epoch(last.created_at)) if last is not None else (None, None)
            if stored is not None:
                watch.seen_at, watch.accepted_at = stored.seen_at, stored.accepted_at
                watch.budget_s, watch.held = stored.budget_s, stored.held
                # A value of None stored after the history's: the mode changed (forget_published).
                if (stored.value is not None or stored.accepted_at is not None) and (
                    at is None or (stored.accepted_at or 0.0) >= at
                ):
                    value = stored.value
            else:
                watch.seen_at = watch.accepted_at = at
        return value

    async def anchor_reading(self, sensor_id: int, value: str, at: datetime, key: str = READING_KEY) -> None:
        """Make ``value``, read at ``at``, the last accepted value of a sensor's reading or of its item
        ``key``: a rejected reading confirmed in Review.

        Later readings are checked against it (a counter stuck on a value read too high, or held
        by its limit, goes on from there), and Home Assistant gets it."""
        live = self.live_state(sensor_id)
        state = live if key == READING_KEY else live.items.setdefault(key, ItemLive())
        state.anchors += 1  # a check under way judged by the value before: it is dropped
        state.reading_restored = True
        state.debouncer.published, state.debouncer.candidate, state.debouncer.count = value, None, 0
        now = time.time()
        watch = state.watch
        watch.accepted_at = _epoch(at)
        watch.budget_s, watch.held = max(0.0, now - watch.accepted_at), False
        watch.seen_at, watch.sample = now, None  # nothing learned across it
        await asyncio.to_thread(self._save_watch, sensor_id, watch, value, key)
        cfg = await asyncio.to_thread(self.load_sensor, sensor_id)
        if cfg is not None:
            item = next((i for i in cfg.reading.get("items") or [] if i["key"] == key), None)
            t = (
                own_part(cfg, live).topics
                if key == READING_KEY
                else item_part(cfg, live, item or {"key": key}, None).topics
            )
            await self._send(cfg, t["state"], value, retain=True)

    def _save_watch(self, sensor_id: int, watch: change_limit.Watch, value: str, key: str = READING_KEY) -> None:
        with self.db.session() as s:
            _store_watch(s, sensor_id, watch, value, key)

    def _repeat_rejected(self, sensor_id: int, reason: str, value: str | None, key: str = READING_KEY) -> bool:
        """Count a rejected reading on the one waiting in Review with the same reason and value.

        A meter that stands still on a rejected value (a night without water used) would otherwise
        queue one frame per check, all with the same answer. The waiting item keeps its first frame
        and time (a value confirmed in Review counts from when it was first read) and gets
        ``repeats`` and ``last_seen``. Returns whether there was one; a skipped item is no longer
        waiting, so the next reading is queued again."""
        with self.db.session() as s:
            waiting = s.scalars(
                select(Prediction).where(
                    Prediction.sensor_id == sensor_id,
                    Prediction.state_key == key,
                    Prediction.review_reason == "rejected",
                    Prediction.reviewed.is_(False),
                )
            )
            for row in waiting:
                probs = row.probs or {}
                if probs.get("reason") == reason and probs.get("value") == value:
                    seen = {"repeats": int(probs.get("repeats", 0)) + 1, "last_seen": datetime.now(UTC).isoformat()}
                    row.probs = {**probs, **seen}
                    return True
        return False

    def _record_reading(
        self,
        sensor_id: int,
        image: Image.Image,
        published: str | None,
        score: float,
        details: dict,
        changed: bool,
        review: str | None = None,
        mode: str | None = None,
        key: str = READING_KEY,
    ) -> None:
        """A history row of a reading sensor's reading or of its item ``key`` (the row's state key);
        ``review`` ("rejected", "spot_check") queues it. Read in another ``mode`` than it has now, its
        value is no published one."""
        frame = self.storage.save_history(sensor_id, image)
        with self.db.session() as s:
            if not _still_in_mode(s, sensor_id, mode, key):
                published = None
            s.add(
                Prediction(
                    sensor_id=sensor_id,
                    state_key=key,
                    published_key=published,
                    confidence=score,
                    probs=details,
                    frame=frame,
                    is_change=changed,
                    review_reason=review,
                    reviewed=review is None,
                )
            )


def reading_settings(sensor: Sensor | None, key: str = READING_KEY) -> dict | None:
    """The reading settings of a sensor's reading, or of its item ``key`` (None: no longer there)."""
    if sensor is None:
        return None
    reading = merge_reading(sensor.reading)
    if key == READING_KEY:
        return reading
    item = next((i for i in reading.get("items") or [] if i.get("key") == key), None)
    return merge_item(item) if item is not None else None


def _still_in_mode(s: Session, sensor_id: int, mode: str | None, key: str = READING_KEY) -> bool:
    """Whether a sensor's reading (or its item ``key``) has ``mode`` now (None: not asked). A check that
    started in another one stores nothing of its value: the mode was changed and the value forgotten
    (forget_published) in one transaction, before or after this one, and after a restart the old value
    would come back."""
    if mode is None:
        return True
    settings = reading_settings(s.get(Sensor, sensor_id), key)
    return settings is not None and settings["mode"] == mode


def _store_watch(
    s: Session, sensor_id: int, watch: change_limit.Watch, value: str | None, key: str = READING_KEY
) -> None:
    row = watch_row(s, sensor_id, key, make=True)
    assert row is not None
    row.value = value
    row.seen_at, row.accepted_at, row.budget_s, row.held = watch.seen_at, watch.accepted_at, watch.budget_s, watch.held


def _epoch(at: datetime) -> float:
    """Epoch seconds of a time from the database (SQLite keeps no time zone: they are UTC)."""
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()


def forget_published(s: Session, sensor_id: int, key: str = READING_KEY) -> None:
    """A reading's mode changed (a counter made a value, a turning dial a counter): what it published
    is no number to judge the new readings by, also after a restart (_restore_reading)."""
    now = time.time()
    _store_watch(s, sensor_id, change_limit.Watch(seen_at=now, accepted_at=now), None, key)
