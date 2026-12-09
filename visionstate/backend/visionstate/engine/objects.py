"""One check of an object sensor: detect, compare with what was taught, publish, keep history."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime

from PIL import Image
from sqlalchemy import func, select

from .. import detectors, imaging, teach, timing
from ..db import Person, Prediction, Sensor
from ..mqtt import object_topics, topics
from ..redact import redact
from ..settings import DETECTION, FACE_UNKNOWN_KEY, FACES, KIND_OBJECTS, TEACH
from .base import RuntimeBase
from .faces import FacesMixin
from .logic import follow_plate_burst, steer_face_burst, trigger_for_ha, update_tracks
from .plates import PlatesMixin, identified_by
from .publishing import PublishingMixin
from .state import FaceBurst, ObjectTrack, SensorConfig
from .teaching import TeachingMixin

log = logging.getLogger(__name__)
OBJECT_BOX_COLOR = "#7ee2b8"  # boxes drawn on the Home Assistant image of an object sensor


class ObjectChecksMixin(FacesMixin, PlatesMixin, TeachingMixin, PublishingMixin, RuntimeBase):
    async def _run_objects(self, cfg: SensorConfig, image: Image.Image, frame_id: str | None) -> None:
        """One check of an object sensor: detect, compare with what was taught, update and publish.
        ``frame_id`` (the frame analysed) is announced together with what was found in it."""
        live = self.live_state(cfg.id)
        classes = cfg.objects["classes"]
        index = await self.taught_index(cfg)
        # Embeddings are reused only from the check right before (teach.reusable).
        seen, live.taught_seen = live.taught_seen, []
        rescue = bool(index and index.rescue)
        # Once a box the detector missed was taught, its unsure boxes are looked at too.
        floor = min(cfg.threshold, self.teach_limits(cfg)["rescue_floor"]) if rescue else cfg.threshold
        try:
            with timing.step("detect"):
                found = await self.detect_objects(image, cfg.roi, cfg.objects, floor, all_classes=rescue)
        except Exception as err:  # noqa: BLE001 - detector missing or failed to load
            live.error = f"Object detector unavailable: {redact(str(err))}"
            live.frame_id, live.detections = frame_id, []
            return
        candidates: list[dict] = []
        if rescue:
            candidates = [d for d in found if d["score"] < cfg.threshold]
            found = [d for d in found if d["score"] >= cfg.threshold and d["key"] in classes]
        if index is not None:
            with timing.step("taught"):
                found = await self.apply_taught(cfg, image, index, found, candidates, live.detections, seen)
        if cfg.faces_on:
            with timing.step("faces"):
                found = await self.apply_faces(cfg, image, found, live.detections)
        if cfg.plates_on:
            with timing.step("plates"):
                found = await self.apply_plates(cfg, image, found, live.detections)
            was = live.plate_burst_until > time.time()
            if not cfg.plate_burst_on:
                live.plate_burst_until = 0.0  # only the regular checks read plates
            elif follow_plate_burst(live, found, time.time(), image.size):
                live.last_trigger = {"source": "vehicle", "detail": "reading a plate", "at": time.time()}
                log.debug("Sensor %s: plate burst started", cfg.slug)
            elif was and live.plate_burst_until <= time.time():
                log.debug("Sensor %s: plate burst ended", cfg.slug)
        counted = [d for d in found if not d.get("filtered")]
        now = time.time()
        live.frame_id, live.detections = frame_id, found  # together: the boxes belong to that frame
        best = max(counted, key=lambda d: d["score"], default=None)
        live.top, live.confidence = (best.get("label") or best["key"], best["score"]) if best else (None, 0.0)
        keys = cfg.object_keys
        changed = update_tracks(live.tracks, found, keys, cfg.debounce, cfg.objects["clear_after_s"], now)
        live.changes.extend([now] * len(changed))
        # Something that was there is missing: look again soon instead of at the next interval.
        missing = any(t.on and 0 < t.misses < DETECTION["clear_misses"] for t in live.tracks.values())
        live.recheck_at = now + DETECTION["recheck_s"] if missing else 0.0
        left: tuple[str, Image.Image, list[dict]] | None = None  # what a burst that ended left behind
        if cfg.faces_on:
            await self.update_people(cfg)  # each person's own entity: where they are seen
            steered, left = follow_face_burst(live.face_burst, image, found, now, live.face_logged[0])
            if steered == "start":
                live.last_trigger = {"source": "person", "detail": "looking for a face", "at": now}
            if steered:
                log.debug("Sensor %s: face burst %s", cfg.slug, "started" if steered == "start" else "ended")
        plate_events = await self.announce_plates(cfg, found) if cfg.plates_on else []
        if cfg.plates_on:
            try:
                await self.learn_from_plates(cfg, image, found)
            except Exception:  # noqa: BLE001 - learning is extra: the check goes on without it
                log.exception("Sensor %s: could not learn a car's look from its plate", cfg.slug)

        cars = {c["key"] for c in cfg.custom_labels if c.get("car")}
        for key in keys:
            track = live.tracks[key]
            ot = object_topics(cfg.slug, key)
            attributes = {
                "confidence": round(track.score, 2),
                "boxes": [d["box"] for d in found if teach.counts_for(d, key)],
                "last_seen": datetime.fromtimestamp(track.last_seen, UTC).isoformat() if track.last_seen else None,
                "last_trigger": trigger_for_ha(live.last_trigger),
            }
            if index is not None:
                attributes["filtered"] = sum(1 for d in found if d.get("filtered") and d["key"] == key)
            if key in cars:
                # A car of the household: whether it is known by its plate, its look or both. Kept
                # while it is on and this check has no box of it (it is cleared after a while).
                how = identified_by(found, key) if track.on else None
                if how is None and track.on:
                    how = live.car_identified.get(key)
                live.car_identified[key] = how
                attributes["identified_by"] = how
            await self._send_snapshot(cfg, key, image, attributes["boxes"], track.count if track.on else 0)
            await self._send(cfg, ot["state"], "ON" if track.on else "OFF", retain=True)
            await self._send(cfg, ot["count"], str(track.count), retain=True)
            if key in cars and cfg.plates_on:  # its "identified by" entity (mqtt.IDENTIFIED_STATES)
                await self._send(cfg, ot["identified"], attributes.get("identified_by") or "none", retain=True)
            shows = (
                track.on,
                track.count,
                attributes["last_trigger"],
                attributes.get("filtered"),
                attributes.get("identified_by"),
            )
            await self._send_on_change(cfg, ot["attributes"], shows, lambda attributes=attributes: attributes)
        names = {key: label.name for key, label in detectors.LABELS.by_key.items()}
        names.update({c["key"]: c["name"] for c in cfg.custom_labels})
        names[FACE_UNKNOWN_KEY] = "Unknown person"
        drawn = [{**d, "key": d.get("label") or d["key"]} for d in counted]

        captured_at = timing.captured_at()

        def picture() -> bytes:
            box = imaging.region_box(cfg.roi)
            drawn_on = imaging.draw_detections(image, drawn, names, OBJECT_BOX_COLOR)
            return imaging.encode_jpeg(imaging.crop_box(drawn_on, box), 80, imaging.frame_exif(captured_at, box))

        shows = tuple((key, live.tracks[key].on, live.tracks[key].count) for key in keys)
        await self._send_on_change(cfg, topics(cfg.slug)["image"], shows, picture)
        timing.lap("publish")
        for key in changed:
            track = live.tracks[key]
            published = "on" if track.on else "off"
            await asyncio.to_thread(self._record_detection, cfg.id, image, key, published, track.score, found)
        await self._record_filtered(cfg, image, found, now)
        if cfg.faces_on:
            await self._record_face(cfg, image, found, now)
            if left is not None and left[0] == "look":
                _, seen_in, seen = left
                best = max((d for d in seen if (d.get("face") or {}).get("box")), key=lambda d: d["score"])
                await asyncio.to_thread(self._record_detection, cfg.id, seen_in, "person", "face", best["score"], seen)
        for key, score in plate_events:
            await asyncio.to_thread(self._record_detection, cfg.id, image, key, "plate", score, found)
        await self._ask_unsure(cfg, image, found, now)
        if left is not None and left[0] == "ask":
            # A name a burst never confirmed (the person went in before a second look agreed):
            # asked like an unsure face, so the answer teaches the face that came closest.
            _, seen_in, seen = left
            asked = [{**d, "ask": d["maybe"]} if d.get("maybe") else d for d in seen]
            await self._ask_unsure(cfg, seen_in, asked, now)
        timing.lap("history")

    async def _record_face(self, cfg: SensorConfig, image: Image.Image, found: list[dict], now: float) -> None:
        """Keep a frame in the history when a usable face nobody is named for is seen, so the user
        can name them there later: at most one per FACES["record_cooldown_s"], unless the face came
        FACES["record_closer"] times closer since (the best look at someone at a doorbell)."""
        live = self.live_state(cfg.id)
        unnamed = [
            d
            for d in found
            if (face := d.get("face"))
            and face.get("problem") is None
            and face.get("box")
            and face.get("state") != "match"
        ]
        if not unnamed:
            return
        best = max(unnamed, key=lambda d: d["face"].get("face_px", 0))
        width = float(best["face"].get("face_px", 0))
        at, logged_width = live.face_logged
        if now - at < FACES["record_cooldown_s"] and width < logged_width * FACES["record_closer"]:
            return
        live.face_logged = (now, width)
        key = best.get("label") or best["key"]
        await asyncio.to_thread(self._record_detection, cfg.id, image, key, "face", best["score"], found)

    def restore_last_seen(self) -> None:
        """At start: when each object, own label and person was last seen, from the history (the
        live state starts empty, so every sensor said "not seen yet" after an update or restart).
        An "off" row is written clear_after_s after the object was last there; a box taught from a
        history frame counts at that frame's time. Only what the history still keeps is known."""
        with self.db.session() as s:
            objects = select(Sensor.id).where(Sensor.kind == KIND_OBJECTS)
            events = s.execute(
                select(
                    Prediction.sensor_id,
                    Prediction.state_key,
                    Prediction.published_key,
                    func.max(Prediction.created_at),
                )
                .where(Prediction.sensor_id.in_(objects), Prediction.published_key.in_(("on", "off")))
                .group_by(Prediction.sensor_id, Prediction.state_key, Prediction.published_key)
            ).all()
            taught_rows = s.execute(
                select(Prediction.sensor_id, Prediction.created_at, Prediction.detections).where(
                    Prediction.sensor_id.in_(objects), Prediction.published_key.in_(("face", "ask"))
                )
            ).all()
            people = set(s.scalars(select(Person.key)))
        clear_after: dict[int, float] = {}
        for sensor_id, key, event, created in events:
            if sensor_id not in clear_after:
                cfg = self.load_sensor(sensor_id)
                clear_after[sensor_id] = float(cfg.objects["clear_after_s"]) if cfg and cfg.objects else 0.0
            at = _timestamp(created) - (clear_after[sensor_id] if event == "off" else 0.0)
            self.seen_earlier(sensor_id, key, at, key in people)
        for sensor_id, created, detections in taught_rows:
            for d in detections or []:
                if d.get("taught") and d.get("label"):
                    self.seen_earlier(sensor_id, d["label"], _timestamp(created), d["label"] in people)

    def seen_earlier(self, sensor_id: int, key: str, at: float, person: bool = False) -> None:
        """``key`` (an own label, or a ``person``) was taught from a frame taken at ``at``: it counts
        as last seen then, unless a check saw it later. Nothing is switched on: that frame is the past."""
        track = self.live_state(sensor_id).tracks.setdefault(key, ObjectTrack())
        track.last_seen = max(track.last_seen, at)
        last = self._person_last.get(key)
        if person and (last is None or at > last[0]):
            self._person_last[key] = (at, sensor_id)  # the People page's "last seen"

    async def _ask_unsure(self, cfg: SensorConfig, image: Image.Image, found: list[dict], now: float) -> None:
        """Put a box that may be an own label, but not clearly, in the review queue ("Is this Our
        car?"); the answer is taught. One question per label per review cooldown (about a face: up
        to FACES["ask_burst"], FACES["ask_gap_s"] apart), and none while the review rules are off."""
        live = self.live_state(cfg.id)
        rules = self.review_rules(cfg)
        unsure = [d for d in found if d.get("ask") and not d.get("filtered")]
        if not rules["enabled"] or not unsure:
            return
        asked = False
        for label in sorted({d["ask"]["label"] for d in unsure}):
            box = max((d for d in unsure if d["ask"]["label"] == label), key=lambda d: d["ask"]["similarity"])
            burst = FACES["ask_burst"] if box["ask"].get("face") else 1
            times = [t for t in live.asked.get(label, []) if now - t < rules["cooldown_s"]]
            if len(times) >= burst or (times and now - times[-1] < FACES["ask_gap_s"]):
                live.asked[label] = times
                continue
            recorded = await asyncio.to_thread(self._record_question, cfg.id, image, box, found, burst)
            live.asked[label] = [*times, now] if recorded else times
            asked = asked or recorded
        if asked:
            await self.publish_review_count()

    def _record_question(self, sensor_id: int, image: Image.Image, box: dict, found: list[dict], most: int = 1) -> bool:
        """A history row waiting for review: may ``box`` be its own label? False: ``most`` about
        that label are waiting already."""
        label = box["ask"]["label"]
        with self.db.session() as s:
            waiting = s.scalar(
                select(func.count(Prediction.id)).where(
                    Prediction.sensor_id == sensor_id,
                    Prediction.published_key == "ask",
                    Prediction.state_key == label,
                    Prediction.reviewed.is_(False),
                )
            )
        if (waiting or 0) >= most:
            return False
        frame = self.storage.save_history(sensor_id, image)
        question = {"label": label, "similarity": box["ask"]["similarity"], "box": box["box"], "detected": box["key"]}
        if box["ask"].get("face") and (box.get("face") or {}).get("box"):
            question["face"] = box["face"]["box"]  # "Is this Kari?" / "Who is this?" about a face
            question["example"] = box["ask"].get("id")  # the closest taught face, to compare with
        with self.db.session() as s:
            s.add(
                Prediction(
                    sensor_id=sensor_id,
                    state_key=label,
                    published_key="ask",
                    confidence=box["score"],
                    probs={"ask": question},
                    frame=frame,
                    is_change=False,
                    review_reason="ask",
                    reviewed=False,
                    detections=found,
                )
            )
        return True

    async def _record_filtered(self, cfg: SensorConfig, image: Image.Image, found: list[dict], now: float) -> None:
        """Keep a frame in the history when a class starts being filtered away (not every check)."""
        live = self.live_state(cfg.id)
        filtered = {d["key"] for d in found if d.get("filtered")}
        for key in sorted(filtered - live.filtered_keys):
            if now - live.filtered_logged.get(key, 0.0) < TEACH["filtered_record_cooldown_s"]:
                continue
            live.filtered_logged[key] = now
            score = max(d["score"] for d in found if d.get("filtered") and d["key"] == key)
            await asyncio.to_thread(self._record_detection, cfg.id, image, key, "filtered", score, found)
        live.filtered_keys = filtered

    def _record_detection(
        self, sensor_id: int, image: Image.Image, key: str, published: str, score: float, found: list[dict]
    ) -> None:
        """A history row of an object sensor: a class or own label went "on" or "off", was
        "filtered", a face nobody is named for was seen ("face"), or a plate made an event ("plate")."""
        frame = self.storage.save_history(sensor_id, image)
        with self.db.session() as s:
            s.add(
                Prediction(
                    sensor_id=sensor_id,
                    state_key=key,
                    published_key=published,
                    confidence=score,
                    probs={},
                    frame=frame,
                    is_change=published not in ("face", "plate"),  # not a change of what is there
                    reviewed=True,  # nothing to review: the detector is not trained here
                    detections=found,
                )
            )


def follow_face_burst(
    burst: FaceBurst, image: Image.Image, found: list[dict], now: float, face_logged: float
) -> tuple[str | None, tuple[str, Image.Image, list[dict]] | None]:
    """After a check of a sensor that recognises faces: start or end its burst (logic.steer_face_burst,
    returned) and keep what it saw (note_look). A burst that ends without anyone named on this visit
    leaves ("ask", frame, found) with the closest name it never confirmed, to ask about; else
    ("look", frame, found) with its best look at a face, unless a usable face was kept in the
    history since it started (``face_logged``: when the last one was)."""
    running = burst.until > 0.0
    steered = steer_face_burst(burst, found, now)
    if steered == "start":
        burst.best_look, burst.pending = None, None
        if not burst.spent:  # a new visit; one started again keeps who was named on this visit
            burst.named = False
    if running or steered == "start":
        note_look(burst, image, found)
    left = None
    if steered == "stop" and running:
        if not burst.named and burst.pending:
            left = ("ask", *burst.pending[1:])
        elif not burst.named and face_logged < burst.started and burst.best_look:
            left = ("look", *burst.best_look[1:])
        burst.best_look, burst.pending = None, None
    return steered, left


def note_look(burst: FaceBurst, image: Image.Image, found: list[dict]) -> None:
    """Keep the best look at a face of a burst (FaceBurst.best_look): a usable face before one that
    was not (too small, turned, poor), then the widest; and the closest name not yet confirmed
    (FaceBurst.pending). Whether anyone was named is noted too.

    A name is kept to ask about only from a frame whose own face can be used: the answer teaches
    that face. One seen only between the checks (``_name_between``), the frame's face turned or
    poor, made a question that could not be answered."""
    looks = [d["face"] for d in found if d["key"] == "person" and (d.get("face") or {}).get("box")]
    if any(f.get("state") == "match" for f in looks):
        burst.named = True
    maybe = [
        d["maybe"]["similarity"]
        for d in found
        if d.get("maybe") and (face := d.get("face") or {}).get("box") and face.get("problem") is None
    ]
    if maybe and (burst.pending is None or max(maybe) > burst.pending[0]):
        burst.pending = (max(maybe), image, found)
    if not looks:
        return
    # A poor face is a whole face, seen straight on: a better look than one cut off, turned or unsure.
    order = {None: 2, "poor": 1}
    rank = max((order.get(f.get("problem"), 0), float(f.get("face_px") or 0)) for f in looks)
    if burst.best_look is None or rank > burst.best_look[0]:
        burst.best_look = (rank, image, found)


def _timestamp(value: datetime) -> float:
    """A stored time as a Unix timestamp (SQLite keeps it without its zone: UTC)."""
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()
