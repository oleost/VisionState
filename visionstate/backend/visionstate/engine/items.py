"""One check of a reading sensor's items: the further things read in the same picture
(docs/READINGS_PLAN.md), each with its own value, entities, history and Review."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from datetime import UTC, datetime

from PIL import Image
from sqlalchemy import select

from .. import dials, imaging, readers, timing
from ..db import Prediction
from ..mqtt import item_topics
from ..redact import redact
from ..settings import READING, VERSION, item_threshold, merge_item
from .base import RuntimeBase
from .logic import percent, reading_verdict
from .models import ModelsMixin
from .publishing import PublishingMixin
from .state import ItemLive, SensorConfig

log = logging.getLogger(__name__)


class ItemChecksMixin(ModelsMixin, PublishingMixin, RuntimeBase):
    async def _run_items(self, cfg: SensorConfig, image: Image.Image, lit: bool = False) -> None:
        """Read every item of a reading sensor from the picture its own reading was read from, in the
        plane of its region. An item that fails does not hold the others back: its error is logged
        once and shown with it."""
        live = self.live_state(cfg.id)
        items = cfg.reading.get("items") or []
        for gone in set(live.items) - {item["key"] for item in items}:
            del live.items[gone]  # removed: a new item with its key starts over
        if not items:
            return
        straightened = bool(cfg.reading.get("straighten")) and imaging.region_corners(cfg.roi) is not None
        flat = await asyncio.to_thread(imaging.reading_plane, image, cfg.roi, straightened)
        if flat is None:
            return
        for item in items:
            state = live.items.setdefault(item["key"], ItemLive())
            try:
                await self._run_item(cfg, image, flat, item, state, lit)
            except Exception as err:  # noqa: BLE001 - one item that fails does not stop the others
                error = f"{type(err).__name__}: {redact(str(err))}"
                if state.reading is None or state.reading.get("error") != error:
                    log.warning("%s: could not read %s: %s", cfg.name, item.get("name") or item["key"], error)
                state.reading = {"text": "", "score": 0.0, "value": None, "reason": "nothing read", "error": error}

    async def read_item(
        self, image: Image.Image, flat: imaging.Plane, settings: dict
    ) -> tuple[readers.Text, Image.Image]:
        """Read one item (``settings``: merge_item) in ``flat``: a gauge's needle on its scale, or the
        number a display shows in its box."""
        if settings["display"] == "gauge":
            needle = await asyncio.to_thread(dials.read_gauge_in, image, flat, settings["gauge"] or {})
            return readers.gauge_text(needle, settings), needle.image
        box, unit = settings["box"], flat.height
        area = (box["x"] * unit, box["y"] * unit, (box["x"] + box["w"]) * unit, (box["y"] + box["h"]) * unit)
        size = (max(8, round(box["w"] * unit)), max(8, round(box["h"] * unit)))
        crop = await asyncio.to_thread(flat.crop, image, area, size)
        reader = await self.ensure_reader()
        async with timing.slot(self._sem):
            text, used = await asyncio.to_thread(
                reader.read_display, crop, settings["display"], int(settings["digits"])
            )
        return replace(text, details={"reader": reader.spec.id, **(text.details or {})}), used

    async def _run_item(
        self, cfg: SensorConfig, image: Image.Image, flat: imaging.Plane, item: dict, state: ItemLive, lit: bool
    ) -> None:
        """One item: read it, judge it as a value (its threshold, max_step; a gauge off its scale),
        publish it and keep it in the history when it changed or was rejected. A gauge sends a new value
        only when it moved at least its min_change from the one sent (dials.min_change)."""
        key, settings = item["key"], merge_item(item, cfg.reading)
        if not state.restored:
            state.restored = True
            restored = await asyncio.to_thread(self._restore_item, cfg.id, key)
            if state.debouncer.published is None:
                state.debouncer.published = restored
        anchors = state.anchors
        text, used = await self.read_item(image, flat, settings)
        now = time.time()
        published = state.debouncer.published
        last = float(published) if published is not None else None
        value = readers.parse(text.text, settings)
        reason, _ = reading_verdict(text, value, last, item_threshold(item, cfg.threshold), settings)
        shown = readers.format_value(value, settings)
        reader_jpeg = await asyncio.to_thread(imaging.encode_jpeg, used, 85)
        if state.anchors != anchors:
            return  # a value was confirmed in Review meanwhile: this reading was judged by the one before
        state.reading = {
            "text": text.text,
            "score": round(text.score, 4),
            "value": shown,
            "reason": reason,
            "at": now,
            **({"needle": (text.details or {}).get("needle")} if settings["display"] == "gauge" else {}),
        }
        state.reading_image = reader_jpeg
        changed = False
        if reason is None and shown is not None and value is not None:
            gauge = settings["display"] == "gauge"
            small = gauge and last is not None and abs(value - last) < dials.min_change(settings["gauge"] or {})
            candidate = published if small and published is not None else shown
            changed = state.debouncer.update(candidate, 1 if gauge else cfg.debounce)
        await self._publish_item(cfg, item, state, text, shown, reason, reader_jpeg, now)
        if changed or reason is not None:
            await self._keep_item(cfg, image, item, settings, state, text, shown, reason, changed, lit)

    async def _publish_item(
        self,
        cfg: SensorConfig,
        item: dict,
        state: ItemLive,
        text: readers.Text,
        shown: str | None,
        reason: str | None,
        reader_jpeg: bytes,
        now: float,
    ) -> None:
        """An item's value (the last accepted one) and its diagnostics, as the sensor's own reading."""
        t = item_topics(cfg.slug, item["key"])
        published = state.debouncer.published
        if published is not None:
            await self._send(cfg, t["state"], published, retain=True)
        attributes = {"read_text": text.text, "rejected": reason, "confidence": percent(text.score)}
        await self._send_on_change(cfg, t["attributes"], (published, text.text, reason), lambda: attributes)
        await self._send(cfg, t["raw"], shown or text.text or "-", retain=True)
        await self._send(cfg, t["problem"], readers.problem_key(reason), retain=True)
        state.reads.append((now, reason is None))
        share = readers.accepted_share(state.reads, now, READING["accepted_window_s"])
        if share is not None:
            await self._send(cfg, t["accepted"], f"{share:g}", retain=True)
        await self._send_on_change(cfg, t["reader_image"], (published, text.text, reason), lambda: reader_jpeg)

    async def _keep_item(
        self,
        cfg: SensorConfig,
        image: Image.Image,
        item: dict,
        settings: dict,
        state: ItemLive,
        text: readers.Text,
        shown: str | None,
        reason: str | None,
        changed: bool,
        lit: bool,
    ) -> None:
        """A history row of an item (its key as the row's state key): a new value, or a rejected
        reading, which goes to Review unless the same one already waits there."""
        key = item["key"]
        place = {"gauge": settings["gauge"]} if settings["display"] == "gauge" else {"box": settings["box"]}
        details = {
            "text": text.text,
            "value": shown,
            "reason": reason,
            "item": key,
            "item_name": item.get("name") or key,
            "display": settings["display"],
            **place,
            "roi": cfg.roi,
            "straighten": cfg.reading["straighten"],
            **(text.details or {}),
            "app": VERSION,
            "lamp": lit,
        }
        review = "rejected" if reason is not None else None
        if reason is not None and await asyncio.to_thread(self._repeat_rejected_item, cfg.id, key, reason, shown):
            return
        published = state.debouncer.published if reason is None else None
        await asyncio.to_thread(self._record_item, cfg.id, key, image, published, text.score, details, changed, review)
        if review:
            await self.publish_review_count()

    def _record_item(
        self,
        sensor_id: int,
        key: str,
        image: Image.Image,
        published: str | None,
        score: float,
        details: dict,
        changed: bool,
        review: str | None,
    ) -> None:
        frame = self.storage.save_history(sensor_id, image)
        with self.db.session() as s:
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

    def _repeat_rejected_item(self, sensor_id: int, key: str, reason: str, value: str | None) -> bool:
        """As engine.reading._repeat_rejected, for one item."""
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

    def _restore_item(self, sensor_id: int, key: str) -> str | None:
        """After a restart: the last value an item published."""
        with self.db.session() as s:
            return s.scalar(
                select(Prediction.published_key)
                .where(
                    Prediction.sensor_id == sensor_id,
                    Prediction.state_key == key,
                    Prediction.published_key.is_not(None),
                )
                .order_by(Prediction.created_at.desc())
                .limit(1)
            )

    async def anchor_item(self, sensor_id: int, key: str, value: str) -> None:
        """Make ``value`` an item's last accepted value: a rejected reading confirmed in Review."""
        state = self.live_state(sensor_id).items.setdefault(key, ItemLive())
        state.anchors += 1
        state.restored = True
        state.debouncer.published, state.debouncer.candidate, state.debouncer.count = value, None, 0
        cfg = await asyncio.to_thread(self.load_sensor, sensor_id)
        if cfg is not None:
            await self._send(cfg, item_topics(cfg.slug, key)["state"], value, retain=True)
