"""Export and import of sensors as portable ZIP bundles."""

from __future__ import annotations

import json
import logging
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from sqlalchemy import Table, bindparam, case, func, literal_column, select
from sqlalchemy.orm import Session

from .db import Database, Face, Person, Prediction, Sample, Sensor, Setting
from .redact import has_credentials, redact
from .settings import EXPORT_STRIP_CREDENTIALS, UPLOAD_LIMITS, VERSION
from .storage import Storage

log = logging.getLogger(__name__)

BUNDLE_SCHEMA = 1
MANIFEST = "manifest.json"
BACKUP_MANIFEST = "backup.json"  # a backup of everything (backup.py), not a sensor


def _with_taught_cars(s: Session, sensor: Sensor) -> dict | None:
    """An object sensor's settings, with the household's cars whose look was taught on it among its
    own labels (as plain own labels: an import makes them cars again, or finds the car of that
    key), so its taught boxes keep their label. Their plates stay in the backup, not here."""
    if sensor.objects is None:
        return None
    row = s.get(Setting, "cars")
    cars = row.value if row is not None and isinstance(row.value, list) else []
    taught = set(s.scalars(select(Sample.object_label).where(Sample.sensor_id == sensor.id).distinct()))
    labels = [
        {"key": c["key"], "name": c["name"], "parent": c.get("parent", "car")} for c in cars if c["key"] in taught
    ]
    if not labels:
        return sensor.objects
    return {**sensor.objects, "custom": [*(sensor.objects.get("custom") or []), *labels]}


def export_sensor(db: Database, storage: Storage, sensor_id: int, target: Path, include_faces: bool = False) -> str:
    """Writes a bundle for one sensor to ``target``; returns the suggested download filename.

    The faces taught on this sensor go along only with ``include_faces`` (the user ticks it), with
    the names of their people; their embeddings never do (an import computes them again)."""
    with db.session() as s:
        sensor = s.get(Sensor, sensor_id)
        if sensor is None:
            raise KeyError(sensor_id)
        key_by_state = {st.id: st.key for st in sensor.states}
        manifest = {
            "schema": BUNDLE_SCHEMA,
            "app_version": VERSION,
            "exported_at": datetime.now(UTC).isoformat(),
            "sensor": {
                "slug": sensor.slug,
                "name": sensor.name,
                "kind": sensor.kind,
                "source_type": sensor.source_type,
                "source": redact(sensor.source) if EXPORT_STRIP_CREDENTIALS else sensor.source,
                "source_redacted": EXPORT_STRIP_CREDENTIALS and has_credentials(sensor.source),
                "roi": sensor.roi,
                "interval_s": sensor.interval_s,
                "threshold": sensor.threshold,
                "debounce": sensor.debounce,
                "triggers": sensor.triggers,
                "review": sensor.review,
                "objects": _with_taught_cars(s, sensor),
                "reading": sensor.reading,
                "sound": sensor.sound,
                "entity_prefix": sensor.entity_prefix,
                "publish": sensor.publish,
                "in_ha": sensor.in_ha,
                "ha_entities": sensor.ha_entities,
                "states": [{"key": st.key, "name": st.name, "color": st.color} for st in sensor.states],
            },
            "samples": [],
            "faces": [],
        }
        samples = s.scalars(select(Sample).where(Sample.sensor_id == sensor_id)).all()
        query = select(Face, Person).join(Person, Face.person_id == Person.id).where(Face.sensor_id == sensor_id)
        taught_faces = [(face, person) for face, person in s.execute(query).all()] if include_faces else []
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for face, person in taught_faces:
                path = storage.face_path(face.filename)
                if not path.exists():
                    continue
                archive.write(path, f"faces/{face.filename}")
                manifest["faces"].append(
                    {
                        "file": face.filename,
                        "person": person.key,
                        "name": person.name,
                        "origin": face.origin,
                        "is_night": face.is_night,
                        "face": face.face,
                        "created_at": face.created_at.isoformat(),
                    }
                )
            for sample in samples:
                path = storage.sample_path(sensor_id, sample.filename)
                if not path.exists():
                    continue
                archive.write(path, f"samples/{sample.filename}")
                manifest["samples"].append(
                    {
                        "file": sample.filename,
                        "labels": [key_by_state[lab.state_id] for lab in sample.labels if lab.state_id in key_by_state],
                        "origin": sample.origin,
                        "use_roi": sample.use_roi,
                        "is_night": sample.is_night,
                        "width": sample.width,
                        "height": sample.height,
                        "created_at": sample.created_at.isoformat(),
                        # object sensors: a taught box (see db.Sample)
                        **(
                            {
                                "object_label": sample.object_label,
                                "detected": sample.detected,
                                "box": sample.box,
                                "score": sample.score,
                            }
                            if sample.object_label is not None
                            else {}
                        ),
                    }
                )
            archive.writestr(MANIFEST, json.dumps(manifest, indent=2))
        return f"visionstate-{sensor.slug}.zip"


READINGS_FORMAT = 11  # readings.json; 2 added per-reading reader details, "meter", unchecked readings;
# 3: unchecked rejected readings too, the camera picture's size; 4: where the region is in the image;
# 5: the wheels' "confidence_rule" ("p" as the confidence counts it; readings without it: the decoder's);
# 6: "straightened" (the region read upright, its perspective undone, and so is the image);
# 7: pointer dials (each dial's picture, its needle in "wheels"), "dials" in "settings" ("fraction" in
# 0.12.0b1 only: the last wheel's tenth as one more digit); 8: "seconds" since the sensor was made (was:
# since the export's oldest reading), "only_new", the rejected ones before the accepted ones, these spread
# over their time when not all fit); 9: a turning dial's "per_turn", "ccw" and "flow_window_s" in "settings";
# 10: with pointer dials "ahead" in "wheels" (how far the last wheel may be ahead of the ×0.1 dial);
# 11: and "rest" (how far beside its digit a last wheel that does not follow that dial rests)

READINGS_README = """Readings from a VisionState reading sensor
==========================================

Every image is only the region the sensor reads (a display or counter, with a little room
around it) — not the whole camera picture. readings.json lists for each image what the reader
read, the value it made of it, why it was rejected (if it was), and the answer given in
VisionState: "read correctly", "misread" (with the right value when it was entered), or
"unchecked" (nobody checked it: the reader's value, not confirmed by a person; "rejected" says
whether it was accepted). The checked readings come first, then the rejected ones nobody checked,
each newest first, then the accepted ones nobody checked — when not all of them fit, a few from
all through their time. "only_new": true when the export holds only the readings not exported
before (or answered since they were).

Per reading it also says which reader read it ("reader"; null for readings from before
VisionState 0.8.0, beta 0.7.1b5), the app version ("app"), whether the whole picture was greyscale (an
infrared or night camera), whether VisionState had switched the sensor's light on ("lamp") and
the size of the whole camera picture in pixels ("frame_size"; a camera that changes its size after
a restart moves what the region shows).
For the wheel reader, "wheels" says where it saw each wheel (positions 0.0-9.9, as seen in the
image), how sure it was ("p"), its most likely positions, the common shift of all wheels and the
value with the last wheel's fraction. A counter with pointer dials has one more digit in "read"
per dial: "dials"
lists each dial's picture as it was read (straightened, 0 at the top; "ccw": it turns
anticlockwise), the first ×0.1 of the last wheel, and the rows of "per_wheel" after the wheels are
the dials, with "needle" where the needle was found (null: none seen) and "certainty", and
"ahead" how far (in tenths of a digit; the second near the end of a digit) the last wheel was allowed to
be ahead of where the ×0.1 dial puts it, and "rest" how far (in digits; below 0: before it) beside its
digit a last wheel rests that stands still while that dial turns: VisionState learns both from each
meter's readings.
"confidence_rule" says how the reading's confidence was made
of the wheels' "p": "mean" (their geometric mean) or "weakest" (the smallest; "p" is then the
probability that the wheel stands near that position). Readings made before VisionState 0.10.1
(beta 0.10.1b3) have no "confidence_rule": their "p" is always the "mean" kind, whichever rule
made the confidence. "second_look": the first reading of the picture was rejected, and this one was
taken because several readings with the region moved a little agreed on it ("looks": how many there
were, "agreed": how many read this value, "against": how many were as sure of one that does not fit);
the image is cut as it was read then. "seconds" is the time since the sensor was made (no time of day): sorted
by it, the readings are in the order they were made, also across several exports of one sensor
(a reading in two exports has the same "seconds" in both). VisionState
keeps only the readings that changed the value, the rejected ones and spot checks, so a reading
that only repeated the last value is not in it.

A turning dial ("mode": "flow") is read as its needle's position: "read" is 0.0-9.9 in the way
it turns ("ccw" in "settings": anticlockwise), "value" the flow then, over about
"flow_window_s", in the flow unit VisionState gives "unit" (ft³ → ft³/min, m³ → m³/h, kWh → kW);
one turn is "per_turn" of "unit". A reading is kept when the dial starts or stops running ("0").

The file stays under 24 MB (GitHub takes files up to 25 MB): the readings that did not fit
are counted in "left_out" — an export of the new readings later holds them.

The reader does not learn from these answers by itself. Shared, they help make reading better
for everyone: what goes wrong on which kind of display or meter.

To share: attach this file to a post in GitHub Discussions or an issue at
https://github.com/oleost/VisionState — say what the display or meter is, if it is not in
readings.json ("meter"). Look through the images first; share only what you are happy to make
public. By sharing it you release the images and data as public domain (see LICENSE.txt).

Each image is cut with the region the reading was made in ("region": "as read"), with a margin
that is cut off where the region comes near the edge of the camera picture: "box" is the region
inside the image, in pixels (left, top, right, bottom). A reading made with the region
straightened ("straightened": true: the sensor turned it upright and undid its perspective, as the
reader saw it) has an image straightened the same way, with the margin around it (black where it
is outside the camera picture). Readings
from before VisionState 0.8.0 (beta 0.7.1b2) are cut with the region the sensor has now ("region":
"current"): if the region was moved since, those images may not show the display at all.
"""

READINGS_LICENSE = """CC0 1.0 Universal (public domain dedication)

By sharing this file, you dedicate the images and data in it to the public domain under
CC0 1.0: anyone may copy, change and use them, for any purpose, without asking.
Full text: https://creativecommons.org/publicdomain/zero/1.0/
"""

ANSWERS = {True: "read correctly", False: "misread", None: "unchecked"}


def _spread(n: int) -> list[int]:
    """0 … n-1 in an order whose every beginning is spread evenly over all of them (the bits of
    each index reversed): when only some fit, they still cover the whole time, not its newest part."""
    bits = max(1, (n - 1).bit_length())
    return sorted(range(n), key=lambda i: int(f"{i:0{bits}b}"[::-1], 2))


def _mark(text: str | None) -> list | None:
    """What a reading's answer was when it was last exported (``probs["shared"]``), if it was."""
    return json.loads(text) if text else None


def _readings_to_share(s: Session, sensor_id: int, only_new: bool) -> tuple[list[int], int]:
    """The ids of a sensor's readings to export, in the order they go in, and how many were exported
    before. Decided on a few columns, so a sensor with tens of thousands of readings needs no more
    memory than one with a hundred: the checked readings, then the rejected ones nobody checked,
    each newest first, then the accepted ones nobody checked, spread over their time. ``only_new``:
    only those not exported yet, or answered since they were (their answer is new)."""
    query = (
        select(
            Prediction.id,
            Prediction.read_ok,
            Prediction.correct_value,
            Prediction.published_key.is_(None),
            func.json_extract(Prediction.probs, "$.shared"),
        )
        .where(Prediction.sensor_id == sensor_id, Prediction.frame.is_not(None))
        .order_by(Prediction.created_at.desc(), Prediction.id.desc())
    )
    checked: list[int] = []
    rejected: list[int] = []
    accepted: list[int] = []
    before = 0
    for pid, ok, right, was_rejected, text in s.execute(query):
        # Compared here, not in SQL: SQLite's json_array() makes a stored true 1, a JSON true stays true.
        mark = _mark(text)
        before += mark is not None
        if only_new and mark == [ok, right]:
            continue
        (checked if ok is not None else rejected if was_rejected else accepted).append(pid)
    return [*checked, *rejected, *(accepted[i] for i in _spread(len(accepted)))], before


def readings_to_share(db: Database, sensor_id: int) -> dict:
    """How many of a reading sensor's readings an export of the new ones would hold ("new", before
    it is full), and how many went into an export before ("shared")."""
    with db.session() as s:
        new, shared = _readings_to_share(s, sensor_id, only_new=True)
    return {"new": len(new), "shared": shared}


def mark_shared(db: Database, shared: list[tuple[int, list]]) -> None:
    """Notes in each exported reading what its answer was (``probs["shared"]``: [read_ok,
    correct_value]), once the export was sent: an export of the new ones leaves it out until it is
    answered (again)."""
    table = cast(Table, Prediction.__table__)
    # Details stored as SQL NULL or as JSON null become an object holding only the mark.
    details = case((func.json_type(table.c.probs) == "object", table.c.probs), else_=literal_column("'{}'"))
    marked = func.json_set(details, "$.shared", func.json(bindparam("mark")))
    update = table.update().where(table.c.id == bindparam("pid")).values(probs=marked)
    with db.session() as s:
        for start in range(0, len(shared), 500):
            chunk = shared[start : start + 500]
            s.connection().execute(update, [{"pid": pid, "mark": json.dumps(mark)} for pid, mark in chunk])


def _rows(db: Database, ids: list[int]):
    """The readings of ``ids`` in that order, read from the database a few at a time."""
    from .settings import READING

    size = READING["export_load_rows"]
    for start in range(0, len(ids), size):
        chunk = ids[start : start + size]
        with db.session() as s:
            found = {row.id: row for row in s.scalars(select(Prediction).where(Prediction.id.in_(chunk)))}
        yield from (found[pid] for pid in chunk if pid in found)


def export_readings(
    db: Database, storage: Storage, sensor_id: int, target: Path, reader: str, meter: str = "", only_new: bool = False
) -> tuple[str, list[tuple[int, list]]]:
    """Writes a reading sensor's readings to share to ``target`` (one ZIP).

    The readings checked by hand come first, each newest first, then the rejected ones nobody
    checked, then the accepted ones nobody checked (both marked "unchecked"), spread over their time
    when not all fit; every image is the region crop of the stored frame. The ZIP stays under
    ``READING["export_max_mb"]``; the readings that did not fit are counted. ``meter``: what the
    user says the meter is. ``only_new``: only the readings not exported yet or answered since.
    Returns the suggested download filename and, for ``mark_shared`` once it was sent, each exported
    reading with its answer; raises LookupError when there is nothing to export.
    """
    from . import dials, imaging, readers
    from .settings import READING, merge_reading

    with db.session() as s:
        sensor = s.get(Sensor, sensor_id)
        if sensor is None:
            raise KeyError(sensor_id)
        settings = merge_reading(sensor.reading)
        wheels = readers.uses_wheels(settings)
        ids, _ = _readings_to_share(s, sensor_id, only_new)
        current = sensor.roi
        slug = sensor.slug
        made = sensor.created_at
    budget = READING["export_max_mb"] * 1_000_000
    items: list[dict] = []
    shared: list[tuple[int, list]] = []
    listed = 0  # length of the readings so far in readings.json
    left_out = 0
    with target.open("wb") as file, zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive:
        place = {pid: i for i, pid in enumerate(ids)}
        for row in _rows(db, ids):
            if not row.frame or not (path := storage.history_path(sensor_id, row.frame)).exists():
                continue
            details = row.probs or {}
            try:
                frame = imaging.decode(path.read_bytes())
            except (OSError, ValueError) as err:  # removed meanwhile, or cut off (a power cut): left out
                log.warning("Reading %d left out of the export: its frame could not be read: %s", row.id, err)
                continue
            # Cut with the region it was read in; rows from before that was kept use today's region.
            region_then = "roi" in details
            roi = details["roi"] if region_then else current
            corners = imaging.region_corners(roi) if details.get("straighten") else None
            if corners:  # read straightened: so is the image, with the same margin
                cut, placed = imaging.straightened_box(frame, corners, READING["export_margin"])
                image, inside = imaging.encode_jpeg(cut), list(placed)
            else:
                box = imaging.region_box(roi, READING["export_margin"])
                image = imaging.encode_jpeg(imaging.crop_box(frame, box))
                # Where the region read sits in the image: the margin is cut off at the frame's edges.
                width, height = frame.size
                read, scale = imaging.region_box(roi), (width, height, width, height)
                inside = [int(read[i] * scale[i]) - int(box[i % 2] * scale[i]) for i in range(4)]
            placed = details.get("dials") or []
            flat = imaging.reading_plane(frame, roi, bool(corners)) if placed else None
            size = (READING["dial_size"], READING["dial_size"])
            dial_images = [
                imaging.encode_jpeg(flat.crop(frame, dials.dial_box(d, flat.height), size)) for d in placed if flat
            ]
            # Room for readings.json still to come: it compresses to well under a fifth.
            weight = len(image) + sum(len(d) for d in dial_images)
            if items and file.tell() + weight + listed // 4 + 100_000 > budget:
                left_out = len(ids) - place[row.id]  # full: this one and every one after it
                break
            name = f"images/{len(items) + 1:04d}.jpg"
            archive.writestr(name, image, compress_type=zipfile.ZIP_STORED)  # JPEG does not shrink
            dial_files = []
            for k, (dial, jpeg) in enumerate(zip(placed, dial_images, strict=False)):
                dial_files.append(
                    {"file": f"images/{len(items) + 1:04d}-dial{k + 1}.jpg", "ccw": bool(dial.get("ccw"))}
                )
                archive.writestr(dial_files[-1]["file"], jpeg, compress_type=zipfile.ZIP_STORED)
            items.append(
                {
                    "file": name,
                    "read": details.get("text"),
                    "value": details.get("value"),
                    "rejected": details.get("reason"),
                    "confidence": round(row.confidence, 4),
                    "answer": ANSWERS[row.read_ok],
                    "right_value": row.correct_value,
                    "date": row.created_at.date().isoformat(),  # the day only
                    # since the sensor was made: the same in every export, so several go together
                    "seconds": round((row.created_at - made).total_seconds()),
                    "region": "as read" if region_then else "current",
                    "straightened": bool(corners),
                    "box": inside,
                    "reader": details.get("reader"),
                    "app": details.get("app"),
                    "greyscale": imaging.is_night(frame),
                    "frame_size": list(frame.size),
                    "lamp": details.get("lamp"),
                    **({"wheels": details["wheels"]} if "wheels" in details else {}),
                    **({"second_look": details["second_look"]} if "second_look" in details else {}),
                    **({"dials": dial_files} if dial_files else {}),
                }
            )
            listed += len(json.dumps(items[-1]))
            shared.append((row.id, [row.read_ok, row.correct_value]))
        if not items:
            raise LookupError("No new readings since the last export" if only_new else "No readings to export yet")
        manifest = {
            "format": READINGS_FORMAT,
            "app_version": VERSION,
            "reader": readers.wheel_reader_of(settings) if wheels else reader,
            "meter": meter.strip()[: READING["export_meter_max_chars"]] or None,
            # How the sensor reads; nothing about where it is (no camera, name or region position).
            "settings": {
                k: settings[k]
                for k in (
                    "mode",
                    "display",
                    "digits",
                    "counter_reader",
                    "wheel_boxes",
                    "decimals",
                    "dials",
                    "unit",
                    "max_step",
                    "change_limit",
                    "max_rate",
                    *(("per_turn", "ccw", "flow_window_s") if settings["mode"] == "flow" else ()),
                )
            },
            "only_new": only_new,
            "left_out": left_out,
            "readings": items,
        }
        archive.writestr("readings.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        archive.writestr("README.txt", READINGS_README)
        archive.writestr("LICENSE.txt", READINGS_LICENSE)
    return f"visionstate-readings-{slug}.zip", shared


def read_manifest(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        if MANIFEST not in archive.namelist():
            if BACKUP_MANIFEST in archive.namelist():
                raise ValueError("This is a backup of everything: restore it under Settings → Backup")
            raise ValueError("Not a VisionState bundle (manifest.json missing)")
        info = archive.getinfo(MANIFEST)
        if info.file_size > UPLOAD_LIMITS["max_manifest_mb"] * 1_000_000:
            raise ValueError("manifest.json is too large")
        manifest = json.loads(read_member(archive, info))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sensor"), dict):
        raise ValueError("Not a VisionState bundle (no sensor in manifest.json)")
    schema = manifest.get("schema", 0)
    if not isinstance(schema, int):
        raise ValueError("Not a VisionState bundle (bad schema in manifest.json)")
    if schema > BUNDLE_SCHEMA:
        raise ValueError("Bundle was created by a newer VisionState version")
    return manifest


def read_sample_bytes(path: Path, filename: str, folder: str = "samples") -> bytes:
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo(f"{folder}/{filename}")
        if info.file_size > UPLOAD_LIMITS["max_zip_member_mb"] * 1_000_000:
            raise ValueError(f"{filename} is too large")
        return read_member(archive, info)


# What zipfile raises for a member it can not read: encrypted (RuntimeError), packed in a way it does
# not know (NotImplementedError), its data damaged (zlib.error) or cut off (EOFError).
UNREADABLE = (RuntimeError, NotImplementedError, zlib.error, EOFError)


def read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """A file of an uploaded ZIP; one it can not read (UNREADABLE) is a ValueError, which the
    import and the restore answer as a broken file."""
    try:
        return archive.read(info)
    except UNREADABLE as err:
        raise ValueError(f"{info.filename} can not be read: {err or type(err).__name__}") from err
