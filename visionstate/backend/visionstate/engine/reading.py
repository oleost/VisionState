"""One check of a reading sensor: read the number, check it, publish it, keep history."""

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
from ..db import Prediction, ReadingStat, ReadingWatch, Sensor
from ..mqtt import rate_unit, topics
from ..redact import redact
from ..settings import COUNTER_LIMIT, READING, REMINDER, TURNING, VERSION, extra_digits, merge_reading
from . import second_look
from .base import RuntimeBase
from .logic import percent, reading_verdict, trigger_for_ha
from .models import ModelsMixin
from .publishing import PublishingMixin
from .state import Debouncer, SensorConfig

log = logging.getLogger(__name__)

CAMERA_CHANGED = "camera changed"  # the rejection reason while a camera's picture has another size


class ReadingChecksMixin(ModelsMixin, PublishingMixin, RuntimeBase):
    async def _run_reading(self, cfg: SensorConfig, image: Image.Image, lit: bool = False) -> None:
        """One check of a reading sensor: read the number, check it and publish it.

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
        live = self.live_state(cfg.id)
        settings = cfg.reading
        await self._start_mode(cfg)
        if settings["mode"] == "flow":
            await self._run_flow(cfg, image, lit)
            return
        counter = settings["mode"] == "counter"
        anchors = live.anchors
        if not live.reading_restored:
            live.reading_restored = True
            restored = await asyncio.to_thread(self._restore_reading, cfg.id, live.watch)
            if live.debouncer.published is None:
                live.debouncer.published = restored
            if counter and settings.get("dials"):
                leads = await asyncio.to_thread(self._restore_wheel_leads, cfg.id, settings)
                live.wheel_leads.extend(leads)
                live.wheel_rests |= await asyncio.to_thread(self._restore_wheel_rests, cfg.id, cfg.roi, settings)
        if await self._camera_changed(cfg, image, lit):
            return
        try:
            with timing.step("read"):
                with_dials = counter and bool(settings.get("dials"))
                ahead = readers.wheel_lead(live.wheel_leads) if with_dials else None
                rest = readers.wheel_rest(live.wheel_rests) if with_dials else 0
                text, used = await self.read_number(image, cfg.roi, settings, ahead, rest)
        except Exception as err:  # noqa: BLE001 - reader missing or failed to load
            live.error = f"Number reader unavailable: {redact(str(err))}"
            return
        now = time.time()
        watch = live.watch
        limit = None
        if counter:
            change_limit.advance(watch, now, cfg.interval_s)
            await asyncio.to_thread(self._learn_limit, cfg.id, watch, now)
            limit = change_limit.limit(settings, watch.learned, watch.budget_s)
        if live.anchors != anchors:
            return  # a value was confirmed in Review meanwhile: this reading was judged by the one before
        last = float(live.debouncer.published) if live.debouncer.published is not None else None
        # Where the last wheel stands is seen in a rejected reading as well: a wheel resting too far
        # beside its digit makes every reading unsure, and could never be learned from accepted ones.
        if with_dials and (wheels := (text.details or {}).get("wheels")):
            sample = readers.rest_sample(wheels, int(settings["digits"]))
            if sample is not None:
                live.wheel_rests[sample[0]] = sample[1]
        # Dials or decimals changed: a value of whole m³ says too little to judge a finer one by.
        if counter and not readers.same_precision(live.debouncer.published, settings):
            last = None
        text = readers.settle_turning_wheel(text, last, settings)
        value = readers.parse(text.text, settings)
        reason, settling = reading_verdict(text, value, last, cfg.threshold, settings, limit)
        if last is not None and second_look.worth_it(settings, reason, last, limit):
            found = await self._second_look(cfg, image, last, limit, ahead, rest)
            if found is not None:
                look, value, settling = found
                text, used, reason = look.text, look.used, None
        # Over the limit stays rejected, however many readings agree: only an answer in Review moves it on.
        if counter and reason in change_limit.IMPLAUSIBLE and value is not None and last is not None:
            change_limit.hold(watch)
        shown = readers.format_value(value, settings)
        reader_jpeg = await asyncio.to_thread(imaging.encode_jpeg, used, 85)
        if live.anchors != anchors:
            return  # its verdict, judged by the value before, is not shown either
        live.reading = {
            "text": text.text,
            "score": round(text.score, 4),
            "value": shown,
            "reason": reason,
            "settling": settling,
            "at": now,
        }
        live.reading_image = reader_jpeg
        live.top, live.confidence = shown, text.score

        changed = False
        if reason is None and not settling and shown is not None:  # never let a lower reading through
            candidate = shown
            if settings["display"] == "gauge" and last is not None and value is not None:
                # A gauge's needle jitters: a value that moved less than its min_change is the one sent.
                if abs(value - last) < dials.min_change(settings["gauge"] or {}) and live.debouncer.published:
                    candidate = live.debouncer.published
            changed = live.debouncer.update(candidate, 1 if settings["display"] == "gauge" else cfg.debounce)
        if changed:
            live.changes.append(now)
            if counter and (wheels := (text.details or {}).get("wheels")):
                lead = readers.lead_sample(text.text, wheels, int(settings["digits"]))
                if lead is not None:
                    live.wheel_leads.append(lead)
        # The limit starts again when a reading confirms the published value — not with one that
        # still waits for its debounce: until then the published value is the older one.
        learned = None
        published = live.debouncer.published
        if counter and reason is None and value is not None:
            if published is not None and (changed or settling or shown == published):
                change_limit.accept(watch, now)
            learned = change_limit.observe(watch, now, value, cfg.interval_s)
        await self._publish_reading(cfg, image, reader_jpeg, text, shown, reason, now)
        await self._keep_reading(cfg, image, text, shown, reason, changed, lit, learned)

    async def _second_look(
        self,
        cfg: SensorConfig,
        image: Image.Image,
        last: float,
        limit: float | None,
        ahead: tuple[int, int] | None,
        rest: int,
    ) -> tuple[second_look.Look, float, bool] | None:
        """Read a counter's picture again with its region moved a little, and what those looks agree on
        (second_look.agreed), or None: the reading stays rejected."""
        looks = []
        try:
            with timing.step("read"):
                regions = await asyncio.to_thread(second_look.moved_regions, image, cfg.roi, cfg.reading)
                for roi, reading in regions:
                    text, used = await self.read_number(image, roi, reading, ahead, rest)
                    looks.append(second_look.Look(text, used, roi, reading))
        except Exception as err:  # noqa: BLE001 - the reading was rejected already: it stays so
            log.warning("%s: a second look failed: %s", cfg.name, redact(str(err)))
            return None
        return second_look.agreed(looks, last, cfg.threshold, cfg.reading, limit)

    async def _run_flow(self, cfg: SensorConfig, image: Image.Image, lit: bool) -> None:
        """One check of a turning dial (docs/TURNING_DIAL_PLAN.md): read its needle, count its turns
        since the last check (turns.py) and publish the flow over ``flow_window_s``.

        A needle not found or read below the threshold is rejected, and so is a move the next reading
        did not confirm (*jumped*) or one too far to count (*too fast*): they go to Review as other
        rejected readings, and the flow stays as it was. Any move (counted or not) and the first
        reading start a burst of checks, so the dial is read often while it turns. The history keeps a row when it starts or stops running.
        The flow is not restored after a restart: it is what the dial does now."""
        live = self.live_state(cfg.id)
        settings = cfg.reading
        await self._start_mode(cfg)
        live.reading_restored = True
        if await self._camera_changed(cfg, image, lit):
            return
        try:
            with timing.step("read"):
                text, used = await self.read_number(image, cfg.roi, settings)
        except Exception as err:  # noqa: BLE001 - a broken picture: no needle, not a crash
            live.error = f"Dial unavailable: {redact(str(err))}"
            return
        now = time.time()
        window = float(settings["flow_window_s"])
        position = (text.details or {}).get("needle")
        reason = None
        if position is None:
            reason = "nothing read"
        elif text.score < cfg.threshold:
            reason = "unsure"
        else:
            seen = turns.observe(live.turns, float(position), now, window)
            reason = {turns.JUMPED: "jumped", turns.TOO_FAST: "too fast"}.get(seen)
            # It moved — also too far to count, or the count just started: read it often while it turns.
            if seen != turns.STILL:
                live.burst_until = max(live.burst_until, now + float(cfg.triggers["burst_duration_s"]))
        shown = None
        per_hour = readers.counter_rate(live.turns.samples, now, window, TURNING["min_span_s"])
        if per_hour == 0 and turns.waits(live.turns):
            per_hour = None  # it moved and the next reading says how far: not still
        if per_hour is not None and reason is None:
            _, _, factor = rate_unit(settings)
            shown = readers.format_flow(per_hour * float(settings["per_turn"]) * factor)
        was_running = readers.running(live.debouncer.published)
        if shown is not None:
            live.debouncer.update(shown, 1)
        published = live.debouncer.published
        changed = shown is not None and was_running != readers.running(published)
        if changed:
            live.changes.append(now)
        live.reading = {
            "text": text.text,
            "score": round(text.score, 4),
            "value": shown,
            "reason": reason,
            "settling": False,
            "at": now,
        }
        live.reading_image = reader_jpeg = await asyncio.to_thread(imaging.encode_jpeg, used, 85)
        live.top, live.confidence = published, text.score
        await self._publish_reading(cfg, image, reader_jpeg, text, None, reason, now)  # raw: the needle
        await self._keep_reading(cfg, image, text, published if reason is None else None, reason, changed, lit)

    async def _start_mode(self, cfg: SensorConfig) -> None:
        """A sensor checked in another mode than its last check (a counter made a value, a turning dial
        a counter) starts over: what it published, its limit, rate and turns say nothing about the new
        readings. Seen here, not when the settings are saved: a check may have started with them
        already (reading_mode_changed makes the next check start over, also in the same mode). The
        value is forgotten in the database again, as api.sensors did with the change: what is stored
        then is no value to judge by."""
        live = self.live_state(cfg.id)
        mode = cfg.reading["mode"]
        if live.reading_mode is not None and live.reading_mode != mode:
            live.debouncer, live.watch, live.turns = Debouncer(), change_limit.Watch(), turns.Turns()
            live.rate_samples.clear()
            live.wheel_leads.clear()
            live.wheel_rests.clear()
            live.reading_restored = False
            await asyncio.to_thread(self._forget_published, cfg.id)
        live.reading_mode = mode

    def reading_mode_changed(self, sensor_id: int) -> None:
        """The mode was changed in the settings (and the value forgotten: api.sensors). The next
        check starts over, also when the mode is changed back before it (_start_mode sees no other
        mode then), and a check under way is dropped as for a value confirmed in Review."""
        live = self.live.get(sensor_id)
        if live is not None:
            live.reading_mode = ""  # none: the next check's mode differs
            live.anchors += 1

    def _forget_published(self, sensor_id: int) -> None:
        with self.db.session() as s:
            forget_published(s, sensor_id)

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
        await asyncio.to_thread(self._count_reading, cfg.id, CAMERA_CHANGED)
        await self._publish_reading(cfg, image, live.reading_image, readers.Text("", 0.0), None, CAMERA_CHANGED, now)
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
        image: Image.Image,
        reader_jpeg: bytes,
        text: readers.Text,
        shown: str | None,
        reason: str | None,
        now: float,
    ) -> None:
        """Send a reading sensor's value (the last accepted one), confidence, images and diagnostics.

        ``reader_jpeg`` is what the reader saw (the region after display processing)."""
        live = self.live_state(cfg.id)
        t = topics(cfg.slug)
        flow = cfg.reading["mode"] == "flow"
        gauge = cfg.reading["display"] == "gauge"
        if live.debouncer.published is not None:
            await self._send(cfg, t["state"], live.debouncer.published, retain=True)
        await self._send(cfg, t["confidence"], percent(text.score), retain=True)
        # A turning dial's read is its needle, which moves at every check while it turns, and a gauge's
        # trembles by a degree or two (its value holds still: min_change): it is only in the raw reading
        # (a diagnostic), or every check would be a new row in Home Assistant.
        attributes = {"rejected": reason, "last_trigger": trigger_for_ha(live.last_trigger)}
        if not flow and not gauge:
            attributes = {"read_text": text.text, **attributes}
        await self._send(cfg, t["attributes"], attributes, retain=True)
        running = readers.running(live.debouncer.published)
        if flow and live.debouncer.published is not None:
            await self._send(cfg, t["running"], "ON" if running else "OFF", retain=True)
        # A turning dial's needle moves at every check while it runs: its pictures go when it starts
        # or stops, or its problem changes (Home Assistant keeps every new picture); a gauge's when the
        # value sent or its problem changes.
        if flow:
            shows: tuple = (running, reason)
        elif gauge:
            shows = (live.debouncer.published, reason)
        else:
            shows = (live.debouncer.published, text.text, reason)
        captured, roi, straighten = timing.captured_at(), cfg.roi, cfg.reading["straighten"]

        def picture() -> bytes:  # only made when it is sent (in a thread: a straightened region is warped)
            crop = imaging.region_image(image, roi, straighten)
            return imaging.encode_jpeg(crop, 80, imaging.frame_exif(captured, imaging.region_box(roi)))

        await self._send_on_change(cfg, t["image"], shows, picture)
        await self._send_on_change(cfg, t["reader_image"], shows, lambda: reader_jpeg)
        await self._send_reading_diagnostics(cfg, text.text, shown, reason, now)
        timing.lap("publish")

    async def _keep_reading(
        self,
        cfg: SensorConfig,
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
        so an export says how each reading was made. Counters: ``learned`` is what the reading
        adds to the day's limit (change_limit.observe), and their Watch is stored."""
        live = self.live_state(cfg.id)
        watch = live.watch if cfg.reading["mode"] == "counter" else None
        mode = cfg.reading["mode"]
        await asyncio.to_thread(self._count_reading, cfg.id, reason, learned, watch, live.debouncer.published, mode)
        spot = reason is None and not changed and random.random() < float(cfg.reading["spot_rate"])
        if changed or reason is not None or spot:
            published = live.debouncer.published if reason is None else None
            # The region it was read in (whether straightened, and its pointer dials): the frame is
            # whole, and the region may be moved later.
            details = {
                "text": text.text,
                "value": shown,
                "reason": reason,
                "roi": cfg.roi,
                "straighten": cfg.reading["straighten"],
                **({"dials": cfg.reading["dials"]} if cfg.reading.get("dials") else {}),
                **({"gauge": cfg.reading["gauge"]} if cfg.reading["display"] == "gauge" else {}),
                **(text.details or {}),
                "app": VERSION,
                "lamp": lit,
            }
            review = "rejected" if reason is not None else "spot_check" if spot else None
            if reason is not None and await asyncio.to_thread(self._repeat_rejected, cfg.id, reason, shown):
                return
            await asyncio.to_thread(
                self._record_reading, cfg.id, image, published, text.score, details, changed, review, mode
            )
            if review:
                await self.publish_review_count()

    async def _send_reading_diagnostics(
        self, cfg: SensorConfig, text: str, shown: str | None, reason: str | None, now: float
    ) -> None:
        """The diagnostic entities of a reading sensor: raw reading, problem, accepted share, rate."""
        live = self.live_state(cfg.id)
        settings = cfg.reading
        t = topics(cfg.slug)
        await self._send(cfg, t["raw"], shown or text or "-", retain=True)
        await self._send(cfg, t["problem"], readers.problem_key(reason), retain=True)
        live.reads.append((now, reason is None))
        share = readers.accepted_share(live.reads, now, READING["accepted_window_s"])
        if share is not None:
            await self._send(cfg, t["accepted"], f"{share:g}", retain=True)
        if settings["mode"] != "counter":
            return
        if reason is None and live.debouncer.published is not None:
            live.rate_samples.append((now, float(live.debouncer.published)))
        window = float(settings["rate_window_min"]) * 60
        per_hour = readers.counter_rate(live.rate_samples, now, window, READING["rate_min_span_s"])
        if per_hour is not None:
            _, _, factor = rate_unit(settings)
            await self._send(cfg, t["rate"], f"{per_hour * factor:.4g}", retain=True)

    def _count_reading(
        self,
        sensor_id: int,
        reason: str | None,
        learned: tuple[float, float] | None = None,
        watch: change_limit.Watch | None = None,
        published: str | None = None,
        mode: str | None = None,
    ) -> None:
        """``mode``: the mode the check ran in; its Watch is not stored when the sensor has another one
        now (_still_in_mode)."""
        day = datetime.now().date().isoformat()  # local time: "today" as the user sees it
        with self.db.session() as s:
            row = s.get(ReadingStat, (sensor_id, day))
            if row is None:
                row = ReadingStat(sensor_id=sensor_id, day=day, reads=0, accepted=0, rejected={})
                s.add(row)
            row.reads += 1
            if reason is None:
                row.accepted += 1
            else:
                row.rejected = {**row.rejected, reason: row.rejected.get(reason, 0) + 1}
            if learned is not None:
                row.peak = max(row.peak or 0.0, learned[0])
                row.total = (row.total or 0.0) + learned[1]
            if watch is not None and _still_in_mode(s, sensor_id, mode):
                _store_watch(s, sensor_id, watch, published)

    def _learn_limit(self, sensor_id: int, watch: change_limit.Watch, now: float) -> None:
        """Work out what a counter's limit learned from its days: once an hour, and on a new day."""
        today = date.today()
        if now - watch.learned_at < COUNTER_LIMIT["relearn_s"] and watch.learned_day == today.isoformat():
            return
        first = (today - timedelta(days=COUNTER_LIMIT["learn_days"] - 1)).isoformat()
        with self.db.session() as s:
            rows = s.scalars(
                select(ReadingStat).where(
                    ReadingStat.sensor_id == sensor_id, ReadingStat.day >= first, ReadingStat.peak.is_not(None)
                )
            ).all()
            days = [(row.peak or 0.0, row.total or 0.0) for row in rows]
        watch.learned, watch.days = change_limit.learn(days), len(days)
        watch.learned_at, watch.learned_day = now, today.isoformat()

    def _restore_wheel_leads(self, sensor_id: int, settings: dict) -> list[int]:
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

    def _restore_wheel_rests(self, sensor_id: int, roi: dict | None, settings: dict) -> dict[int, float]:
        """After a restart: where a counter's last wheel was seen per place of its ×0.1 needle
        (readers.rest_sample) in its newest kept readings, rejected ones too — those read with the
        region, digits, dials and wheel reader it has now (moved, the wheel stands elsewhere in it)."""
        digits, length = int(settings["digits"]), int(settings["digits"]) + extra_digits(settings)
        with self.db.session() as s:
            rows = s.scalars(
                select(Prediction.probs)
                .where(Prediction.sensor_id == sensor_id)
                .order_by(Prediction.created_at.desc())
                .limit(READING["dial_wheel_rest_samples"])
            ).all()
        rests: dict[int, float] = {}
        for probs in rows:
            kept = probs or {}
            wheels = kept.get("wheels")
            same = kept.get("roi") == roi and kept.get("dials") == settings["dials"]
            if not wheels or not same or kept.get("reader") != readers.wheel_reader_of(settings):
                continue
            if len(kept.get("text") or "") == length and (sample := readers.rest_sample(wheels, digits)) is not None:
                rests.setdefault(*sample)
        return rests

    def _restore_reading(self, sensor_id: int, watch: change_limit.Watch) -> str | None:
        """After a restart: the last published value (so the checks go on from it) and a counter's
        Watch as it was stored.

        A value stored with the Watch is newer than the history's when it was accepted later (the
        history keeps changes only; a value confirmed in Review is only stored there). Without a
        stored Watch (the first start since there is one), the time of the last published value
        stands in for when the counter was last seen."""
        with self.db.session() as s:
            last = s.execute(
                select(Prediction.published_key, Prediction.created_at)
                .where(Prediction.sensor_id == sensor_id, Prediction.published_key.is_not(None))
                .order_by(Prediction.created_at.desc())
                .limit(1)
            ).first()
            stored = s.get(ReadingWatch, sensor_id)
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

    async def anchor_reading(self, sensor_id: int, value: str, at: datetime) -> None:
        """Make ``value``, read at ``at``, the last accepted value: a rejected reading confirmed in Review.

        Later readings are checked against it (a counter stuck on a value read too high, or held
        by its limit, goes on from there), and Home Assistant gets it."""
        live = self.live_state(sensor_id)
        live.anchors += 1  # a check under way judged by the value before: it is dropped
        live.debouncer.published, live.debouncer.candidate, live.debouncer.count = value, None, 0
        now = time.time()
        watch = live.watch
        watch.accepted_at = _epoch(at)
        watch.budget_s, watch.held = max(0.0, now - watch.accepted_at), False
        watch.seen_at, watch.sample = now, None  # nothing learned across it
        await asyncio.to_thread(self._save_watch, sensor_id, watch, value)
        cfg = await asyncio.to_thread(self.load_sensor, sensor_id)
        if cfg is not None:
            await self._send(cfg, topics(cfg.slug)["state"], value, retain=True)

    def _save_watch(self, sensor_id: int, watch: change_limit.Watch, value: str) -> None:
        with self.db.session() as s:
            _store_watch(s, sensor_id, watch, value)

    def _repeat_rejected(self, sensor_id: int, reason: str, value: str | None) -> bool:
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
    ) -> None:
        """A history row of a reading sensor; ``review`` ("rejected", "spot_check") queues it.
        Read in another ``mode`` than the sensor has now, its value is no published one."""
        frame = self.storage.save_history(sensor_id, image)
        with self.db.session() as s:
            if not _still_in_mode(s, sensor_id, mode):
                published = None
            s.add(
                Prediction(
                    sensor_id=sensor_id,
                    state_key="reading",
                    published_key=published,
                    confidence=score,
                    probs=details,
                    frame=frame,
                    is_change=changed,
                    review_reason=review,
                    reviewed=review is None,
                )
            )


def _still_in_mode(s: Session, sensor_id: int, mode: str | None) -> bool:
    """Whether a sensor has ``mode`` now (None: not asked). A check that started in another one
    stores nothing of its value: the mode was changed and the value forgotten (forget_published) in
    one transaction, before or after this one, and after a restart the old value would come back."""
    if mode is None:
        return True
    sensor = s.get(Sensor, sensor_id)
    return sensor is not None and merge_reading(sensor.reading)["mode"] == mode


def _store_watch(s: Session, sensor_id: int, watch: change_limit.Watch, value: str | None) -> None:
    row = s.get(ReadingWatch, sensor_id)
    if row is None:
        row = ReadingWatch(sensor_id=sensor_id)
        s.add(row)
    row.value = value
    row.seen_at, row.accepted_at, row.budget_s, row.held = watch.seen_at, watch.accepted_at, watch.budget_s, watch.held


def _epoch(at: datetime) -> float:
    """Epoch seconds of a time from the database (SQLite keeps no time zone: they are UTC)."""
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()


def forget_published(s: Session, sensor_id: int) -> None:
    """A reading sensor's mode changed (a counter made a value, a turning dial a counter): what it
    published is no number to judge the new readings by, also after a restart (_restore_reading)."""
    now = time.time()
    _store_watch(s, sensor_id, change_limit.Watch(seen_at=now, accepted_at=now), None)
