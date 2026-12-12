"""Cameras and what the wizard and the editors look through: camera and entity lists, the
sensor's light while a view is open, and previews of a frame, of detection and of reading."""

from __future__ import annotations

import asyncio
import base64
import logging

from fastapi import APIRouter, HTTPException, Request, Response
from PIL import Image
from pydantic import BaseModel, Field, field_validator

from .. import imaging, readers
from ..engine import Runtime
from ..engine.items import item_rois
from ..redact import redact
from ..settings import (
    DETECTION,
    READING,
    RUNTIME,
    TRIGGER_DEFAULTS,
    TRIGGER_LIMITS,
    extra_digits,
    merge_item,
    merge_objects,
    merge_reading,
)
from ..sources import SOURCE_TYPES, SourceError
from .common import (
    API_PREFIX,
    ReadingIn,
    Roi,
    runtime,
    valid_light,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix=API_PREFIX, tags=["cameras"])


@router.get("/cameras")
async def cameras(request: Request) -> list[dict]:
    try:
        return await runtime(request).ha.cameras()
    except Exception as err:  # noqa: BLE001
        raise HTTPException(502, f"Could not list cameras: {redact(str(err))}") from err


@router.get("/entities")
async def entities(request: Request) -> list[dict]:
    try:
        return await runtime(request).ha.entities()
    except Exception as err:  # noqa: BLE001
        raise HTTPException(502, f"Could not list entities: {redact(str(err))}") from err


class LightHoldIn(BaseModel):
    """A view with live frames holds a sensor's light on while it is open (see lights.py)."""

    entity_id: str
    holder: str = Field(min_length=8, max_length=64)  # one per open view, made up by the UI
    delay_s: float = Field(
        TRIGGER_DEFAULTS["light_delay_s"], ge=TRIGGER_LIMITS["light_delay_s"][0], le=TRIGGER_LIMITS["light_delay_s"][1]
    )
    on: bool = True  # False: the view is closed or its switch was turned off

    @field_validator("entity_id")
    @classmethod
    def _a_light(cls, value: str) -> str:
        value = valid_light(value)
        if not value:
            raise ValueError("No light given")
        return value


@router.post("/lights/hold")
async def hold_light(body: LightHoldIn, request: Request) -> dict:
    """Hold the light on for one more lease (renew it every light_view.renew_s), or let go of it.

    ``wait_s``: seconds until frames are taken in the light; null when it is not on.
    """
    lights = runtime(request).lights
    holder = f"view:{body.holder}"
    if not body.on:
        await lights.release(body.entity_id, holder)
        return {"on": False, "wait_s": None, "error": ""}
    light = await lights.hold(body.entity_id, holder, RUNTIME["light_view_lease_s"])
    wait = lights.wait_s(body.entity_id, body.delay_s)
    return {"on": not light.error, "wait_s": None if light.error else wait, "error": light.error}


@router.get("/preview")
async def preview(source_type: str, source: str, request: Request) -> Response:
    """A frame from a source that is not a sensor yet (used by the new sensor wizard)."""
    if source_type not in SOURCE_TYPES:
        raise HTTPException(400, "Unknown source type")
    try:
        data = await runtime(request).grabber.grab(source_type, source)
    except SourceError as err:
        raise HTTPException(502, f"Camera unavailable: {redact(str(err))}") from err
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class DetectPreviewIn(BaseModel):
    source_type: str
    source: str
    roi: Roi | None = None
    threshold: float = DETECTION["preview_threshold"]


@router.post("/preview/detect")
async def preview_detect(body: DetectPreviewIn, request: Request) -> dict:
    """A frame from a source plus every object found in its region (new sensor wizard).

    The frame is returned with the detections so the boxes always match the picture.
    """
    rt = runtime(request)
    if body.source_type not in SOURCE_TYPES:
        raise HTTPException(400, "Unknown source type")
    try:
        data = await rt.grabber.grab(body.source_type, body.source)
    except SourceError as err:
        raise HTTPException(502, f"Camera unavailable: {redact(str(err))}") from err
    image = await asyncio.to_thread(imaging.decode, data)
    roi = body.roi.normalised() if body.roi else None
    try:
        found = await rt.detect_objects(image, roi, merge_objects(None), body.threshold, all_classes=True)
    except Exception as err:  # noqa: BLE001
        raise HTTPException(503, f"Object detector unavailable: {redact(str(err))}") from err
    return {
        "image": "data:image/jpeg;base64," + base64.b64encode(data).decode(),
        "width": image.width,
        "height": image.height,
        "detections": found,
    }


class ReadSourceIn(BaseModel):
    source_type: str
    source: str
    roi: Roi | None = None


class ReadingRegionIn(ReadSourceIn):
    straighten: bool


class ReadPreviewIn(ReadSourceIn):
    reading: ReadingIn = ReadingIn()
    sensor_id: int | None = None  # a sensor's settings: read as it reads (its wheel lead, its last value)


async def reading_frame(body: ReadSourceIn, request: Request) -> bytes:
    if body.source_type not in SOURCE_TYPES:
        raise HTTPException(400, "Unknown source type")
    try:
        return await runtime(request).grabber.grab(body.source_type, body.source)
    except SourceError as err:
        raise HTTPException(502, f"Camera unavailable: {redact(str(err))}") from err


@router.post("/preview/reading-region")
async def preview_reading_region(body: ReadingRegionIn, request: Request) -> dict:
    """The reading region before splitting it into wheels, for adjusting crops without inference."""
    data = await reading_frame(body, request)
    roi = body.roi.normalised() if body.roi else None

    def region_preview() -> dict:
        region = imaging.region_image(imaging.decode(data), roi, body.straighten)
        jpeg = imaging.encode_jpeg(region, 85)
        return {
            "image": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
            "width": region.width,
            "height": region.height,
        }

    return await asyncio.to_thread(region_preview)


def _layout(reading: dict) -> tuple[int, int]:
    """A counter's digits and wheels in all (its dials add some): what its wheel lead is learned for."""
    return int(reading["digits"]), int(reading["digits"]) + extra_digits(reading)


@router.post("/preview/read")
async def preview_read(body: ReadPreviewIn, request: Request) -> dict:
    """A frame from a source and what the number reader makes of its region (new sensor wizard)."""
    rt = runtime(request)
    data = await reading_frame(body, request)
    image = await asyncio.to_thread(imaging.decode, data)
    settings = merge_reading(body.reading.model_dump())
    dial = settings["display"] == "dial"
    # A sensor's counter with pointer dials: with the lead its wheel learned, and a wheel on a whole
    # digit settled by its last value, as its checks read it (engine.reading._run_reading).
    live = rt.live.get(body.sensor_id) if body.sensor_id is not None else None
    dials = live is not None and settings["mode"] == "counter" and bool(settings.get("dials"))
    ahead = None
    if live is not None and dials:
        assert body.sensor_id is not None
        leads = list(live.wheel_leads)
        saved = await asyncio.to_thread(rt.load_sensor, body.sensor_id)
        if saved is None or _layout(saved.reading) != _layout(settings):
            # Other digits or dials, not saved yet: the lead the sensor learns again with them.
            leads = await asyncio.to_thread(rt._restore_wheel_leads, body.sensor_id, settings)
        ahead = readers.wheel_lead(leads)
    try:
        text, used = await rt.read_number(image, body.roi.normalised() if body.roi else None, settings, ahead)
    except Exception as err:  # noqa: BLE001
        raise HTTPException(503, f"Number reader unavailable: {redact(str(err))}") from err
    if live is not None and dials and live.reading_mode == "counter":
        published = live.debouncer.published
        if published is not None and readers.same_precision(published, settings):
            text = readers.settle_turning_wheel(text, float(published), settings)
    used_jpeg = await asyncio.to_thread(imaging.encode_jpeg, used, 85)
    roi = body.roi.normalised() if body.roi else None
    face = await asyncio.to_thread(meter_face, image, roi, settings)
    gauge = settings["display"] == "gauge"
    items = await _read_items(rt, image, roi, settings)
    return {
        **face,
        "image": "data:image/jpeg;base64," + base64.b64encode(data).decode(),
        "read_image": "data:image/jpeg;base64," + base64.b64encode(used_jpeg).decode(),
        "text": text.text,
        "score": round(text.score, 4),
        # A turning dial reads a needle, not a value: its position is in "needle".
        "value": None if dial else readers.format_value(readers.parse(text.text, settings), settings),
        **({"needle": (text.details or {}).get("needle")} if dial else {}),
        # A gauge: where its needle points (degrees clockwise from the top; None: none found), whether
        # that is off its scale, and how sure.
        **(_gauge_read(text) if gauge else {}),
        "items": items,
        # A mechanical counter read with another number of digits than it has wheels.
        "wrong_digit_count": readers.wrong_digit_count(text.text, settings),
        # Its pointer dials as read: where each needle was found (None: none seen) and how sure.
        "dials": _dials_read(text, settings),
    }


def _gauge_read(text: readers.Text) -> dict:
    details = text.details or {}
    return {
        "gauge_needle": details.get("needle"),
        "off_scale": bool(details.get("off_scale")),
        "certainty": details.get("certainty", 0.0),
    }


async def _read_items(rt: Runtime, image: Image.Image, roi: dict | None, settings: dict) -> list[dict]:
    """Each item of the settings as its checks read it (engine/items.py): its region in the picture, its
    text, value, how sure, a gauge's needle, a turning dial's, and a counter's pointer dials with the
    face round it to place them on. An item that cannot be read says why."""
    if not settings.get("items"):
        return []
    straightened = bool(settings.get("straighten")) and imaging.region_corners(roi) is not None
    rois = await asyncio.to_thread(item_rois, image, roi, straightened, settings["items"])
    out = []
    for item in settings["items"]:
        merged, item_roi = merge_item(item), rois.get(item["key"])
        empty = {"key": item["key"], "roi": item_roi, "text": "", "value": None, "score": 0.0}
        if item_roi is None:
            out.append({**empty, "error": "No region"})
            continue
        try:
            text, used = await rt.read_number(image, item_roi, merged)
        except Exception as err:  # noqa: BLE001 - reader missing: said for this item, the others read
            out.append({**empty, "error": redact(str(err))})
            continue
        jpeg = await asyncio.to_thread(imaging.encode_jpeg, used, 85)
        details = text.details or {}
        dial, counter = merged["display"] == "dial", merged["display"] == "counter"
        out.append(
            {
                **empty,
                "text": text.text,
                "value": None if dial else readers.format_value(readers.parse(text.text, merged), merged),
                "score": round(text.score, 4),
                "read_image": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
                **(_gauge_read(text) if merged["display"] == "gauge" else {}),
                **({"needle": details.get("needle")} if dial else {}),
                **(
                    {
                        **await asyncio.to_thread(meter_face, image, item_roi, merged),
                        "wrong_digit_count": readers.wrong_digit_count(text.text, merged),
                        "dials": _dials_read(text, merged),
                    }
                    if counter
                    else {}
                ),
            }
        )
    return out


def _dials_read(text: readers.Text, settings: dict) -> list[dict]:
    """A counter's pointer dials as read: where each needle was found (None: none seen) and how sure."""
    return [
        {"needle": row.get("needle"), "certainty": row.get("certainty", 0.0)}
        for row in (text.details or {}).get("wheels", {}).get("per_wheel", [])[int(settings["digits"]) :]
    ]


def meter_face(image: Image.Image, roi: dict | None, settings: dict) -> dict:
    """The meter face (or panel) around a reading sensor's region, straightened as it is read
    (imaging.meter_face), where pointer dials, gauges and items are placed — the picture and the part
    of the plane it shows (``face_box``, in units of the region's height). Nothing without a region
    that makes an area."""
    straightened = bool(settings.get("straighten")) and imaging.region_corners(roi) is not None
    flat = imaging.reading_plane(image, roi, straightened)
    if flat is None:
        return {}
    picture, box = imaging.meter_face(image, flat, READING["dial_reach"], READING["face_size"])
    jpeg = imaging.encode_jpeg(picture, 85)
    return {
        "face": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
        "face_box": box,
        "region_width": round(flat.width / flat.height, 4),  # the region in the same units: 0, 0 to this, 1
    }
