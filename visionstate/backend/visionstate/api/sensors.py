"""Sensor endpoints: CRUD, live frames, quality and export (the history is in history.py)."""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import bundle, faces, readers
from ..db import ItemStat, ItemWatch, ModelInfo, Prediction, Sample, Sensor, State, stat_rows
from ..engine import Runtime, SensorConfig
from ..engine.reading import forget_published, reading_settings
from ..mqtt import MqttNotConfirmed, SensorDescriptor, entity_options
from ..redact import redact
from ..settings import (
    APP_SLUG,
    KIND_OBJECTS,
    KIND_READING,
    KIND_SOUND,
    KIND_STATES,
    OBJECT_SENSOR_DEFAULTS,
    QUALITY,
    READING,
    READING_KEY,
    READING_SENSOR_DEFAULTS,
    SENSOR_DEFAULTS,
    SENSOR_KINDS,
    SENSOR_LIMITS,
    SENSOR_PUBLISH_DEFAULT,
    SOUND_SENSOR_DEFAULTS,
    STATE_PALETTE,
    merge_item,
    merge_objects,
    merge_reading,
    merge_teach,
)
from ..sources import SOUND_SOURCE_TYPES, SOURCE_TYPES, SourceError, check_source
from .common import (
    API_PREFIX,
    ObjectsIn,
    ReadingIn,
    ReviewOverrides,
    Roi,
    SoundIn,
    StateIn,
    Triggers,
    check_faces,
    check_sensor,
    check_teach,
    get_sensor,
    runtime,
    sample_counts,
    sensor_view,
    slugify,
    unique_slug,
    validate_states,
)
from .history import prediction_view

router = APIRouter(prefix=f"{API_PREFIX}/sensors", tags=["sensors"])

lo = {k: v[0] for k, v in SENSOR_LIMITS.items()}
hi = {k: v[1] for k, v in SENSOR_LIMITS.items()}


class SensorIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: str = KIND_STATES  # settings.SENSOR_KINDS; fixed after creation
    source_type: str
    source: str = Field(min_length=1, max_length=1024)
    roi: Roi | None = None
    states: list[StateIn] = Field(default_factory=list)  # state sensors
    objects: ObjectsIn | None = None  # object sensors
    reading: ReadingIn | None = None  # reading sensors
    sound: SoundIn | None = None  # sound sensors
    # Unset: the defaults of the sensor's kind (SENSOR_DEFAULTS / OBJECT_SENSOR_DEFAULTS).
    interval_s: float | None = Field(None, ge=lo["interval_s"], le=hi["interval_s"])
    threshold: float | None = Field(None, ge=lo["threshold"], le=hi["threshold"])
    debounce: int | None = Field(None, ge=lo["debounce"], le=hi["debounce"])
    enabled: bool = True
    publish: bool = SENSOR_PUBLISH_DEFAULT  # send values to Home Assistant
    in_ha: bool = True  # see db.Sensor.in_ha
    ha_entities: dict[str, bool] = Field(default_factory=dict)  # see db.Sensor.ha_entities
    triggers: Triggers | None = None
    review: ReviewOverrides | None = None

    def checked(self) -> SensorIn:
        """Validates the kind-specific parts and fills in the kind's defaults."""
        if self.kind not in SENSOR_KINDS:
            raise HTTPException(400, f"Unknown sensor kind {self.kind!r}")
        _check_source_type(self.source_type)
        if self.kind != KIND_STATES and self.states:
            raise HTTPException(400, "Only state sensors have states")
        if self.kind != KIND_OBJECTS and self.objects is not None:
            raise HTTPException(400, "Only object sensors have objects")
        if self.kind != KIND_READING and self.reading is not None:
            raise HTTPException(400, "Only reading sensors have reading settings")
        if self.kind != KIND_SOUND and self.sound is not None:
            raise HTTPException(400, "Only sound sensors have sound settings")
        if self.kind == KIND_SOUND and self.source_type not in SOUND_SOURCE_TYPES:
            raise HTTPException(400, SOUND_SOURCE_MESSAGE)
        if self.kind == KIND_OBJECTS:
            self.objects = self.objects or ObjectsIn()
            defaults = OBJECT_SENSOR_DEFAULTS
        elif self.kind == KIND_READING:
            self.reading = self.reading or ReadingIn()
            if why := self.reading.scales():
                raise HTTPException(400, why[0].upper() + why[1:])
            defaults = READING_SENSOR_DEFAULTS
        elif self.kind == KIND_SOUND:
            self.sound = self.sound or SoundIn()
            if not self.sound.sounds:
                raise HTTPException(400, "Pick at least one sound")
            _check_address(self.source_type, self.source)
            self.roi = None  # nothing to draw a region on
            defaults = SOUND_SENSOR_DEFAULTS
        else:
            validate_states(self.states)
            defaults = SENSOR_DEFAULTS
        for key in ("interval_s", "threshold", "debounce"):
            if getattr(self, key) is None:
                setattr(self, key, defaults[key])
        return self

    def new_sensor(self, slug: str) -> Sensor:
        """The database row of a checked new sensor (see ``checked``)."""
        sensor = Sensor(
            slug=slug,
            name=self.name,
            kind=self.kind,
            source_type=self.source_type,
            source=self.source,
            roi=self.roi.normalised() if self.roi else None,
            interval_s=self.interval_s,
            threshold=self.threshold,
            debounce=self.debounce,
            enabled=self.enabled,
            publish=self.publish,
            in_ha=self.in_ha,
            ha_entities=self.ha_entities,
            triggers=self.triggers.model_dump() if self.triggers else None,
            review=self.review.stored() if self.review else None,
            objects=self.objects.stored() if self.objects else None,
            reading=self.reading.model_dump() if self.reading else None,
            sound=self.sound.stored() if self.sound else None,
        )
        _apply_states(sensor, self.states)
        return sensor


class SensorPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128)
    source_type: str | None = None
    source: str | None = Field(None, min_length=1, max_length=1024)
    roi: Roi | None = None
    clear_roi: bool = False
    states: list[StateIn] | None = None
    interval_s: float | None = Field(None, ge=lo["interval_s"], le=hi["interval_s"])
    threshold: float | None = Field(None, ge=lo["threshold"], le=hi["threshold"])
    debounce: int | None = Field(None, ge=lo["debounce"], le=hi["debounce"])
    enabled: bool | None = None
    publish: bool | None = None
    in_ha: bool | None = None
    ha_entities: dict[str, bool] | None = None  # entity -> on (see mqtt.entity_options)
    triggers: Triggers | None = None
    review: ReviewOverrides | None = None
    objects: ObjectsIn | None = None
    reading: ReadingIn | None = None
    sound: SoundIn | None = None


SOUND_SOURCE_MESSAGE = "A sound sensor listens to a stream (a Home Assistant camera, RTSP or an HTTP audio stream)"


def _check_source_type(source_type: str | None) -> None:
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise HTTPException(400, f"Unknown source type {source_type!r}")


def _check_address(source_type: str, source: str) -> None:
    """A sound sensor's address when it is saved (the others say so at their first check)."""
    try:
        check_source(source_type, source)
    except SourceError as err:
        raise HTTPException(400, str(err)) from err


def _apply_states(sensor: Sensor, states: list[StateIn]) -> None:
    """Sync states by key: keep existing ones (and their labels), add new, drop removed."""
    existing = {s.key: s for s in sensor.states}
    used_colors = {s.color for s in sensor.states}
    palette = [c for c in STATE_PALETTE if c not in used_colors] + STATE_PALETTE
    new_states = []
    for position, item in enumerate(states):
        key = item.key or slugify(item.name, "state")
        state = existing.pop(key, None)
        if state is None:
            state = State(key=key, name=item.name, color=item.color or palette.pop(0))
        else:
            state.name = item.name
            state.color = item.color or state.color
        state.position = position
        new_states.append(state)
    sensor.states = new_states


def _chosen_entities(sensor: Sensor, wanted: dict[str, bool]) -> dict[str, bool]:
    """What is kept of a choice: the entities this sensor offers, where they differ from the default."""
    return {
        option["id"]: wanted[option["id"]]
        for option in entity_options(SensorConfig.from_row(sensor).descriptor)
        if option["id"] in wanted and wanted[option["id"]] != option["default"]
    }


def _enable_what_was_chosen(rt: Runtime, before: SensorDescriptor, after: SensorDescriptor) -> None:
    """Remember which entities were just ticked (see engine.Runtime._enable_chosen)."""
    uid = f"{APP_SLUG}_{before.slug}"
    for option in entity_options(after):
        on = after.in_ha and after.entity_on(option["id"], option["default"])
        was = before.in_ha and before.entity_on(option["id"], option["default"])
        if on and not was:
            rt.enable_in_ha.add(f"{uid}_{option['id']}")
        elif not on:
            rt.enable_in_ha.discard(f"{uid}_{option['id']}")


async def _remove_from_home_assistant(rt: Runtime, sensor_id: int, body: SensorPatch) -> None:
    """Entities chosen away go first, confirmed by the broker: when that fails nothing is stored and
    the user is told, as nothing would send it again. Without a broker there is nothing to remove."""
    if body.in_ha is None and body.ha_entities is None:
        return

    def descriptors() -> tuple[SensorDescriptor, SensorDescriptor]:
        with rt.db.session() as s:
            sensor = get_sensor(s, sensor_id)
            before = SensorConfig.from_row(sensor).descriptor
            chosen = before.chosen if body.ha_entities is None else _chosen_entities(sensor, body.ha_entities)
            return before, replace(before, in_ha=before.in_ha if body.in_ha is None else body.in_ha, chosen=chosen)

    before, after = await asyncio.to_thread(descriptors)
    _enable_what_was_chosen(rt, before, after)
    if rt.mqtt.config is None:
        return
    try:
        await rt.mqtt.remove_confirmed(rt.mqtt.removals(before, after))
    except MqttNotConfirmed as err:
        raise HTTPException(
            503, f"Nothing was saved: MQTT must be connected to remove entities from Home Assistant ({err})"
        ) from err


@router.get("")
def list_sensors(request: Request) -> list[dict]:
    rt = runtime(request)
    with rt.db.session() as s:
        return [sensor_view(rt, s, sensor) for sensor in s.scalars(select(Sensor).order_by(Sensor.name))]


@router.post("", status_code=201)
async def create_sensor(body: SensorIn, request: Request) -> dict:
    rt = runtime(request)
    body.checked()

    def create() -> int:
        with rt.db.session() as s:
            sensor = body.new_sensor(unique_slug(s, body.name))
            s.add(sensor)
            s.flush()
            return sensor.id

    sensor_id = await asyncio.to_thread(create)
    await rt.sensor_created(sensor_id)
    return await asyncio.to_thread(get_one, sensor_id, request)


@router.get("/{sensor_id}")
def get_one(sensor_id: int, request: Request) -> dict:
    rt = runtime(request)
    with rt.db.session() as s:
        return sensor_view(rt, s, get_sensor(s, sensor_id))


@router.patch("/{sensor_id}")
async def update_sensor(sensor_id: int, body: SensorPatch, request: Request) -> dict:
    """Change a sensor (only the fields sent); retrains when its region or states changed."""
    rt = runtime(request)
    _check_source_type(body.source_type)
    if body.states is not None:
        validate_states(body.states)

    mode_changed: list[str] = []

    def change() -> bool:
        with rt.db.session() as s:
            sensor = get_sensor(s, sensor_id)
            if sensor.kind != KIND_STATES and body.states is not None:
                raise HTTPException(400, "Only state sensors have states")
            if sensor.kind != KIND_OBJECTS and body.objects is not None:
                raise HTTPException(400, "Only object sensors have objects")
            if sensor.kind != KIND_READING and body.reading is not None:
                raise HTTPException(400, "Only reading sensors have reading settings")
            if sensor.kind != KIND_SOUND and body.sound is not None:
                raise HTTPException(400, "Only sound sensors have sound settings")
            if sensor.kind == KIND_SOUND and body.source_type not in (None, *SOUND_SOURCE_TYPES):
                raise HTTPException(400, SOUND_SOURCE_MESSAGE)
            old_roi, old_keys, old_source = sensor.roi, [st.key for st in sensor.states], sensor.source
            for field in ("name", "source_type", "source", "interval_s", "threshold", "debounce", "enabled", "publish"):
                value = getattr(body, field)
                if value is not None:
                    setattr(sensor, field, value)
            if sensor.kind == KIND_SOUND and (body.source is not None or body.source_type is not None):
                _check_address(sensor.source_type, sensor.source)
            if body.in_ha is not None:
                sensor.in_ha = body.in_ha
            if body.ha_entities is not None:
                sensor.ha_entities = _chosen_entities(sensor, body.ha_entities)
            if body.review is not None:
                sensor.review = body.review.stored()
            if body.triggers is not None:
                sensor.triggers = body.triggers.model_dump()
            if body.clear_roi:
                sensor.roi = None
            elif body.roi is not None:
                sensor.roi = body.roi.normalised()
            if body.states is not None:
                _apply_states(sensor, body.states)
            if body.objects is not None:
                # Merged, so own labels (made by teaching) and fields an older UI does not send stay.
                sensor.objects = {**(sensor.objects or {}), **body.objects.stored(exclude_unset=True)}
                merged = merge_objects(sensor.objects)
                check_teach(merge_teach(rt.backbone_id, rt.global_teach, merged["teach"]))
                check_faces(faces.merge_limits(rt.face_choice, rt.global_faces, merged["faces"]))
            if body.reading is not None:
                if why := body.reading.scales():
                    raise HTTPException(400, why[0].upper() + why[1:])
                old = merge_reading(sensor.reading)
                old_modes = {READING_KEY: old["mode"], **{i["key"]: merge_item(i)["mode"] for i in old["items"]}}
                sensor.reading = body.reading.model_dump()
                new = merge_reading(sensor.reading)
                modes = {READING_KEY: new["mode"], **{i["key"]: merge_item(i)["mode"] for i in new["items"]}}
                for key, mode in modes.items():
                    if key in old_modes and old_modes[key] != mode:
                        forget_published(s, sensor.id, key)  # a flow or a value is no number to judge a counter by
                        mode_changed.append(key)
                for key in set(old_modes) - set(modes):  # an item removed: a new one with its key starts over
                    s.execute(delete(ItemStat).where(ItemStat.sensor_id == sensor.id, ItemStat.key == key))
                    s.execute(delete(ItemWatch).where(ItemWatch.sensor_id == sensor.id, ItemWatch.key == key))
            if body.sound is not None:
                # Merged, so own sounds (made by teaching) and fields an older UI does not send stay.
                sound = {**(sensor.sound or {}), **body.sound.stored(exclude_unset=True)}
                # Own sounds never take a model sound's key, but one made before the model offered that
                # sound may have it (an own "doorbell"): the two would share their entity.
                own = {c["key"] for c in sound.get("custom", [])}
                if clash := [k for k in sound.get("sounds", []) if k in own]:
                    raise HTTPException(
                        400, f"An own sound is already called {clash[0]!r}: forget it to use the model's"
                    )
                if not sound.get("sounds") and not sound.get("custom"):
                    raise HTTPException(400, "Pick at least one sound")
                sensor.sound = sound
            if sensor.roi != old_roi or sensor.source != old_source:
                sensor.frame_size = None  # the next frame's size is the one the region is drawn on
            s.flush()
            changed = sensor.roi != old_roi or [st.key for st in sensor.states] != old_keys
            return changed and sensor.kind == KIND_STATES

    await _remove_from_home_assistant(rt, sensor_id, body)
    retrain = await asyncio.to_thread(change)
    for key in mode_changed:
        rt.reading_mode_changed(sensor_id, key)
    await rt.sensor_updated(sensor_id, retrain=retrain)
    return await asyncio.to_thread(get_one, sensor_id, request)


@router.delete("/{sensor_id}", status_code=204)
async def delete_sensor(sensor_id: int, request: Request) -> Response:
    rt = runtime(request)
    cfg = await asyncio.to_thread(rt.load_sensor, sensor_id)
    if cfg is None:
        raise HTTPException(404, "Sensor not found")
    if rt.live_state(sensor_id).camera_changed is not None:
        await rt.camera_notice(cfg, None)

    def delete() -> None:
        with rt.db.session() as s:
            s.delete(get_sensor(s, sensor_id))

    await rt.stop_loop(sensor_id)  # a check under way finishes first: nothing of it is left behind
    await asyncio.to_thread(delete)
    await rt.sensor_deleted(sensor_id, cfg.descriptor)
    return Response(status_code=204)


@router.get("/{sensor_id}/frame")
async def live_frame(sensor_id: int, request: Request, cached: bool = False, frame_id: str | None = None) -> Response:
    """A fresh frame from the sensor's camera. ``X-Frame-Id`` identifies it for labelling.

    ``frame_id`` returns that recent frame (e.g. the one the last check analysed) while it is
    still cached; 404 once it is gone.
    """
    rt = runtime(request)
    cfg = await asyncio.to_thread(rt.load_sensor, sensor_id)
    if cfg is None:
        raise HTTPException(404, "Sensor not found")
    live = rt.live_state(sensor_id)
    if frame_id is not None:
        data = next((d for fid, d in live.frames if fid == frame_id), None)
        if data is not None:
            headers = {"X-Frame-Id": frame_id, "Cache-Control": "max-age=3600"}
            return Response(data, media_type="image/jpeg", headers=headers)
        # Gone from the cache already (frequent checks): the latest frame instead. X-Frame-Id says
        # which one it is, so the UI only draws a check's boxes on the frame they belong to.
        if not live.frames:
            raise HTTPException(404, "Frame no longer cached")
        latest_id, data = live.frames[-1]
        return Response(data, media_type="image/jpeg", headers={"X-Frame-Id": latest_id, "Cache-Control": "no-store"})
    shown = await asyncio.to_thread(rt.frame_for_view, sensor_id)
    if cached and live.frames:
        new_id, data = live.frames[-1]
    elif shown is not None:
        new_id, data = shown  # a sensor with a light: the frame of its last check, taken with the light on
    else:
        try:
            new_id, data = await rt.grab(cfg)
        except SourceError as err:
            raise HTTPException(502, f"Camera unavailable: {redact(str(err))}") from err
    return Response(data, media_type="image/jpeg", headers={"X-Frame-Id": new_id, "Cache-Control": "no-store"})


@router.get("/{sensor_id}/reading/image")
async def reading_image(sensor_id: int, request: Request) -> Response:
    """The image the number reader saw in the last check (region after display processing)."""
    live = runtime(request).live.get(sensor_id)
    if live is None or live.reading_image is None:
        raise HTTPException(404, "No reading yet")
    return Response(live.reading_image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{sensor_id}/reading/items/{key}/image")
async def item_image(sensor_id: int, key: str, request: Request) -> Response:
    """What the reader saw of one item in the last check (a gauge with its needle as found)."""
    live = runtime(request).live.get(sensor_id)
    state = live.items.get(key) if live is not None else None
    if state is None or state.reading_image is None:
        raise HTTPException(404, "No reading yet")
    return Response(state.reading_image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/{sensor_id}/classify")
async def classify_now(sensor_id: int, request: Request) -> dict:
    runtime(request).wake(sensor_id, force=True, paused_too=True)
    return {"ok": True}


@router.post("/{sensor_id}/accept-picture")
async def accept_picture(sensor_id: int, request: Request) -> dict:
    """A reading sensor's camera changed its picture size and the region is still right: read
    again, with the next frame's size as the one the region is drawn on."""
    rt = runtime(request)

    def accept() -> None:
        with rt.db.session() as s:
            get_sensor(s, sensor_id, KIND_READING).frame_size = None

    await asyncio.to_thread(accept)
    rt.wake(sensor_id, force=True, paused_too=True)
    return {"ok": True}


@router.post("/{sensor_id}/retrain")
async def retrain(sensor_id: int, request: Request) -> dict:
    rt = runtime(request)
    await asyncio.to_thread(check_sensor, rt, sensor_id, KIND_STATES)
    rt.schedule_retrain(sensor_id, delay=0)
    return {"ok": True}


def quality_tips(states: list[dict], counts: dict, confusion: dict | None, suspects: int = 0) -> list[dict]:
    """Human-readable suggestions derived from the dataset. Thresholds live in settings.QUALITY."""
    tips: list[dict] = []
    if suspects:
        tips.append(
            {
                "level": "warn",
                "title": f"{suspects} image{'s' if suspects != 1 else ''} may be labelled wrong",
                "text": "Check them under “Possibly mislabelled” below — one wrong label can pull the whole sensor down.",
                "action": "suspects",
            }
        )
    per_state = counts["per_state"]
    names = {s["key"]: s["name"] for s in states}
    totals = {k: v["day"] + v["night"] for k, v in per_state.items()}
    target = QUALITY["min_samples_per_state"]
    for key, total in totals.items():
        if total < target:
            tips.append(
                {
                    "level": "warn",
                    "title": f"{names[key]} has {total} samples",
                    "text": f"Aim for at least {target}. Label more on the Label or Upload tab.",
                    "action": "label",
                }
            )
    night_total = sum(v["night"] for v in per_state.values())
    if night_total:
        for key, v in per_state.items():
            if v["night"] < QUALITY["min_night_samples"]:
                tips.append(
                    {
                        "level": "warn",
                        "title": f"{names[key]} has only {v['night']} night images",
                        "text": "Label a few after dark so IR frames are recognised.",
                        "action": "review",
                    }
                )
    if confusion:
        keys, matrix = confusion["keys"], confusion["matrix"]
        worst = max(
            ((matrix[i][j], i, j) for i in range(len(keys)) for j in range(len(keys)) if i != j),
            default=(0, 0, 0),
        )
        if worst[0] > 0:
            a, b = names.get(keys[worst[1]], keys[worst[1]]), names.get(keys[worst[2]], keys[worst[2]])
            tips.append(
                {
                    "level": "warn",
                    "title": f"{a} is sometimes read as {b}",
                    "text": "Add borderline examples, or tighten the region so it only covers what changes.",
                    "action": "upload",
                }
            )
    largest = max(totals.values(), default=0)
    if largest and all(t >= largest * QUALITY["imbalance_ratio"] for t in totals.values()):
        tips.append(
            {
                "level": "ok",
                "title": "States are well balanced",
                "text": "No state has less than half the samples of the largest.",
                "action": None,
            }
        )
    return tips


@router.get("/{sensor_id}/quality")
def quality(sensor_id: int, request: Request) -> dict:
    """The Quality tab of a state sensor: images per state, accuracy, confusion, suspects, tips."""
    rt = runtime(request)
    with rt.db.session() as s:
        sensor = get_sensor(s, sensor_id, KIND_STATES)
        view = sensor_view(rt, s, sensor)
        info = s.get(ModelInfo, sensor_id)
        counts = sample_counts(s, sensor)
        confusion = info.confusion if info else None
        suspects = current_suspects(s, sensor, info)
        unchecked = sum(1 for item in suspects if not item["verified"])
        return {
            "sensor": view,
            "counts": counts,
            "confusion": confusion,
            "accuracy": info.accuracy if info else None,
            "suspects": suspects,
            "tips": quality_tips(view["states"], counts, confusion, unchecked),
            "targets": QUALITY,
        }


def current_suspects(session: Session, sensor: Sensor, info: ModelInfo | None) -> list[dict]:
    """The samples the last training's cross-validation guessed wrong (the red cells of the
    confusion matrix) that still exist and still carry that label. ``verified``: the user said the
    label is right — no longer listed as possibly mislabelled, still shown under its cell."""
    if info is None or not info.suspects:
        return []
    key_by_state = {st.id: st.key for st in sensor.states}
    ids = [item["sample_id"] for item in info.suspects]
    samples = {x.id: x for x in session.scalars(select(Sample).where(Sample.id.in_(ids)))}
    result = []
    for item in info.suspects:
        sample = samples.get(item["sample_id"])
        if sample is None:
            continue
        labels = [key_by_state.get(lab.state_id) for lab in sample.labels]
        if item["label"] in labels:
            result.append({**item, "verified": sample.verified})
    return result


@router.get("/{sensor_id}/reading-quality")
def reading_quality(sensor_id: int, request: Request, item: str = READING_KEY) -> dict:
    """How often a reading sensor's readings were rejected, why, and what the user verified.
    ``item``: of one of its items (its key) instead of its own reading."""
    rt = runtime(request)
    today = datetime.now().date()
    longest = max(READING["quality_periods_days"])
    first_day = (today - timedelta(days=longest - 1)).isoformat()
    with rt.db.session() as s:
        if reading_settings(get_sensor(s, sensor_id, KIND_READING), item) is None:
            raise HTTPException(404, "No such item on this sensor")
        stats = stat_rows(s, sensor_id, item, first_day)
        by_day = {row.day: row for row in stats}
        daily = []
        for offset in range(longest - 1, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            row = by_day.get(day)
            daily.append(
                {
                    "day": day,
                    "reads": row.reads if row else 0,
                    "accepted": row.accepted if row else 0,
                    "rejected": sum(row.rejected.values()) if row else 0,
                }
            )
        periods = []
        for days in READING["quality_periods_days"]:
            since = (today - timedelta(days=days - 1)).isoformat()
            rows = [row for row in stats if row.day >= since]
            reasons: dict[str, int] = {}
            for row in rows:
                for reason, n in row.rejected.items():
                    reasons[reason] = reasons.get(reason, 0) + n
            periods.append(
                {
                    "days": days,
                    "reads": sum(row.reads for row in rows),
                    "accepted": sum(row.accepted for row in rows),
                    "rejected": sum(reasons.values()),
                    "by_reason": reasons,
                }
            )
        # The sensor's own reading, or one item's (their key as state key): each has its own Quality.
        mine = (Prediction.sensor_id == sensor_id) & (Prediction.state_key == item)
        rejected = Prediction.published_key.is_(None)

        def count(*where) -> int:
            return s.scalar(select(func.count()).select_from(Prediction).where(mine, *where)) or 0

        verified = {
            # rejected, and the reader had indeed misread: the checks did their job
            "misread_rejected": count(rejected, Prediction.read_ok.is_(False)),
            # rejected although the reader read it right (e.g. a real jump above the change limit)
            "right_rejected": count(rejected, Prediction.read_ok.is_(True)),
            # accepted although the reader misread: a mistake that passed every check
            "misread_accepted": count(~rejected, Prediction.read_ok.is_(False)),
            "right_accepted": count(~rejected, Prediction.read_ok.is_(True)),
            "waiting": count(Prediction.reviewed.is_(False)),
            # nobody checked, the frame kept: they go into the export too
            "unchecked": count(Prediction.read_ok.is_(None), Prediction.frame.is_not(None)),
        }
        items = s.scalars(
            select(Prediction)
            .where(mine, rejected | Prediction.review_reason.is_not(None) | Prediction.read_ok.is_not(None))
            .order_by(Prediction.created_at.desc())
            .limit(READING["quality_list_limit"])
        ).all()
        return {
            "periods": periods,
            "daily": daily,
            "verified": verified,
            "export": bundle.readings_to_share(rt.db, sensor_id, item),
            "items": [prediction_view(p) for p in items],
        }


@router.get("/{sensor_id}/reading-export")
async def reading_export(
    sensor_id: int,
    request: Request,
    background: BackgroundTasks,
    meter: str = "",
    new: bool = False,
    item: str = READING_KEY,
) -> FileResponse:
    """A ZIP of the readings to share (checked ones, then the ones nobody checked), under
    GitHub's file size: only the region of each, what was read, the answer.
    ``meter``: what the user says the meter is; ``new``: only the readings not exported before (or
    answered since); ``item``: the readings of one of its items. Once the file was sent, its readings
    are noted as exported."""
    rt = runtime(request)
    await asyncio.to_thread(check_sensor, rt, sensor_id, KIND_READING)
    reader = await asyncio.to_thread(rt.db.get_text, "reader", readers.DEFAULT_READER)
    fd, name = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    tmp = Path(name)
    try:
        filename, shared = await asyncio.to_thread(
            bundle.export_readings, rt.db, rt.storage, sensor_id, tmp, reader, meter, new, item
        )
    except KeyError as err:
        tmp.unlink(missing_ok=True)
        raise HTTPException(404, "No such item on this sensor") from err
    except LookupError as err:
        tmp.unlink(missing_ok=True)
        raise HTTPException(404, str(err)) from err
    except BaseException:
        tmp.unlink(missing_ok=True)  # the export failed: nothing to send, no file left behind
        raise
    background.add_task(tmp.unlink, missing_ok=True)
    background.add_task(bundle.mark_shared, rt.db, shared)  # after it was sent (a thread: not on the loop)
    return FileResponse(tmp, media_type="application/zip", filename=filename)


@router.get("/{sensor_id}/export")
async def export(sensor_id: int, request: Request, background: BackgroundTasks, faces: bool = False) -> FileResponse:
    """A sensor as a bundle to import elsewhere; ``faces``: with the faces taught on it."""
    rt = runtime(request)
    fd, name = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    tmp = Path(name)
    try:
        filename = await asyncio.to_thread(bundle.export_sensor, rt.db, rt.storage, sensor_id, tmp, faces)
    except KeyError as err:
        tmp.unlink(missing_ok=True)
        raise HTTPException(404, "Sensor not found") from err
    background.add_task(tmp.unlink, missing_ok=True)
    return FileResponse(tmp, media_type="application/zip", filename=filename)
