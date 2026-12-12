"""What the engine knows about a sensor: its settings (a snapshot of the row) and its live state."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from functools import cached_property

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from .. import detectors, sounds
from ..change_limit import Watch
from ..db import Person, Sample, Sensor, Setting
from ..mqtt import SensorDescriptor, muted_topics
from ..settings import (
    FACE_UNKNOWN_KEY,
    FACES,
    KIND_OBJECTS,
    KIND_READING,
    KIND_SOUND,
    KIND_STATES,
    READING,
    RUNTIME,
    SOUND,
    TEACH,
    active_custom,
    face_burst_on,
    faces_on,
    merge_objects,
    merge_reading,
    merge_sound,
    merge_triggers,
    plate_burst_on,
    plates_on,
)
from ..sources import AudioStream
from ..turns import Turns


@dataclass
class SensorConfig:
    """Plain snapshot of a sensor row, safe to use outside a DB session."""

    id: int
    slug: str
    name: str
    source_type: str
    source: str
    roi: dict | None
    interval_s: float
    threshold: float
    debounce: int
    enabled: bool
    states: list[dict]
    triggers: dict = field(default_factory=lambda: merge_triggers(None))
    review: dict = field(default_factory=dict)  # sensor overrides only; see Runtime.review_rules
    kind: str = KIND_STATES
    objects: dict = field(default_factory=lambda: merge_objects(None))  # object sensors only
    reading: dict = field(default_factory=lambda: merge_reading(None))  # reading sensors only
    sound: dict = field(default_factory=lambda: merge_sound(None))  # sound sensors only
    entity_prefix: bool = False  # see db.Sensor.entity_prefix
    publish: bool = True  # see db.Sensor.publish
    in_ha: bool = True  # see db.Sensor.in_ha
    ha_entities: dict | None = field(default_factory=dict)  # see db.Sensor.ha_entities
    frame_size: list | None = None  # see db.Sensor.frame_size
    # Object sensors: car -> the car whose look it shares (the "cars" setting); its taught boxes
    # count as that car's when boxes are recognised, so sharing a look is undone by unsharing it.
    car_looks: dict[str, str] = field(default_factory=dict)

    @property
    def state_keys(self) -> list[str]:
        return [s["key"] for s in self.states]

    @property
    def is_objects(self) -> bool:
        return self.kind == KIND_OBJECTS

    @property
    def is_reading(self) -> bool:
        return self.kind == KIND_READING

    @property
    def is_sound(self) -> bool:
        return self.kind == KIND_SOUND

    @property
    def sound_keys(self) -> list[str]:
        """What a sound sensor reports: the model's sounds it listens for, then its own sounds."""
        if not self.is_sound:
            return []
        own = [c["key"] for c in self.sound["custom"]]
        return [*(k for k in self.sound["sounds"] if k in sounds.SOUNDS), *own]

    @property
    def sound_names(self) -> dict[str, str]:
        """Sound key -> its name (the model's, or the own sound's)."""
        return {**{k: s.name for k, s in sounds.SOUNDS.items()}, **{c["key"]: c["name"] for c in self.sound["custom"]}}

    @property
    def custom_labels(self) -> list[dict]:
        """Own labels in use (object sensors): {key, name, parent}."""
        return active_custom(self.objects) if self.is_objects else []

    @property
    def parents(self) -> dict[str, str]:
        """Own label -> the class it is a kind of."""
        return {label["key"]: label["parent"] for label in self.custom_labels}

    @property
    def plates_on(self) -> bool:
        """An object sensor that reads licence plates."""
        return self.is_objects and plates_on(self.objects)

    @property
    def faces_on(self) -> bool:
        """An object sensor that recognises people by their face."""
        return self.is_objects and faces_on(self.objects)

    @property
    def face_burst_on(self) -> bool:
        """Checks more often while looking for a face, and looks on the stream between the checks."""
        return self.is_objects and face_burst_on(self.objects)

    @property
    def plate_burst_on(self) -> bool:
        """Checks more often while reading a plate, and reads on the stream between the checks."""
        return self.is_objects and plate_burst_on(self.objects)

    @property
    def object_keys(self) -> list[str]:
        """What an object sensor reports: its classes, then its own labels (and, recognising
        faces, the unknown person)."""
        unknown = [FACE_UNKNOWN_KEY] if self.faces_on else []
        return [*self.objects["classes"], *(label["key"] for label in self.custom_labels), *unknown]

    @property
    def descriptor(self) -> SensorDescriptor:
        names = detectors.LABELS.by_key
        objects = (
            [(k, names[k].name, names[k].icon) for k in self.objects["classes"] if k in names]
            + [(c["key"], c["name"], names[c["parent"]].icon) for c in self.custom_labels if c["parent"] in names]
            + ([(FACE_UNKNOWN_KEY, "Unknown person", "mdi:account-question")] if self.faces_on else [])
            if self.is_objects
            else []
        )
        reading = self.reading if self.is_reading else None
        heard = []
        for key in self.sound_keys:
            spec = sounds.SOUNDS.get(key)
            name = self.sound_names[key]
            heard.append((key, name, spec.icon, spec.device_class) if spec else (key, name, "mdi:ear-hearing", "sound"))
        return SensorDescriptor(
            self.slug,
            self.name,
            self.state_keys,
            self.kind,
            objects,
            reading,
            self.entity_prefix,
            self.in_ha,
            self.ha_entities,
            heard,
            self.plates_on,
            [c["key"] for c in self.custom_labels if c.get("car")] if self.plates_on else [],
        )

    @cached_property
    def muted_topics(self) -> set[str]:
        """Where nothing is sent: the topics of the entities it does not have in Home Assistant."""
        return muted_topics(self.descriptor)

    @classmethod
    def from_row(cls, row: Sensor) -> SensorConfig:
        """A snapshot of the row; settings stored as JSON are filled with their defaults."""
        return cls(
            id=row.id,
            slug=row.slug,
            name=row.name,
            source_type=row.source_type,
            source=row.source,
            roi=row.roi,
            interval_s=row.interval_s,
            threshold=row.threshold,
            debounce=row.debounce,
            enabled=row.enabled,
            states=[{"id": s.id, "key": s.key, "name": s.name, "color": s.color} for s in row.states],
            triggers=merge_triggers(row.triggers),
            review=dict(row.review or {}),
            kind=row.kind or KIND_STATES,
            objects=(
                with_shared(merge_objects(row.objects), object_session(row), row.id)
                if row.kind == KIND_OBJECTS
                else merge_objects(row.objects)
            ),
            reading=merge_reading(row.reading),
            sound=merge_sound(row.sound),
            entity_prefix=bool(row.entity_prefix),
            publish=bool(row.publish),
            in_ha=row.in_ha is not False,
            ha_entities=row.ha_entities,
            frame_size=row.frame_size,
            car_looks=car_looks(object_session(row)) if row.kind == KIND_OBJECTS else {},
        )


def car_looks(session: Session | None) -> dict[str, str]:
    """Each car that shares another car's look -> that car."""
    if session is None:
        return {}
    return {c["key"]: c["look"] for c in household_cars(session) if c.get("look")}


def household_cars(session: Session) -> list[dict]:
    """The household's cars (the "cars" setting): {key, name, plate, parent} each."""
    row = session.get(Setting, "cars")
    return [dict(c) for c in row.value] if row is not None and isinstance(row.value, list) else []


def with_shared(objects: dict, session: Session | None, sensor_id: int | None = None) -> dict:
    """An object sensor's settings with what every sensor shares among its own labels: the people
    (db.Person) while it recognises faces, {key, name, parent "person", face True}, and the
    household's cars (the "cars" setting), {key, name, parent, car True, look (a car whose look it
    shares)}: every car while it reads plates, otherwise the cars whose look was taught on this
    sensor (``sensor_id``; a car whose look another car shares, when that one was). Each one is
    an entity of the sensor and a name its boxes can get."""
    if session is None:
        return objects
    custom = [c for c in objects["custom"] if not c.get("face") and not c.get("car")]
    if faces_on(objects):
        custom += [
            {"key": p.key, "name": p.name, "parent": "person", "face": True}
            for p in session.scalars(select(Person).order_by(Person.created_at))
        ]
    cars = household_cars(session)
    if cars and not plates_on(objects):
        taught = (
            set(
                session.scalars(
                    select(Sample.object_label)
                    .where(Sample.sensor_id == sensor_id, Sample.object_label.in_([c["key"] for c in cars]))
                    .distinct()
                )
            )
            if sensor_id is not None
            else set()
        )
        # A car that shares another car's look is that car here (its boxes are taught as it).
        looks = {c["key"]: c["look"] for c in cars if c.get("look")}
        taught = {looks.get(key, key) for key in taught}
        cars = [c for c in cars if c["key"] in taught and not c.get("look")]
    custom += [
        {"key": c["key"], "name": c["name"], "parent": c.get("parent", "car"), "car": True}
        | ({"look": c["look"]} if c.get("look") else {})
        for c in cars
    ]
    return {**objects, "custom": custom}


class Debouncer:
    """Only changes the published value after ``required`` consecutive equal results."""

    def __init__(self) -> None:
        self.published: str | None = None
        self.candidate: str | None = None
        self.count = 0

    def update(self, value: str, required: int) -> bool:
        if value == self.candidate:
            self.count += 1
        else:
            self.candidate, self.count = value, 1
        if self.published is None or (self.count >= required and value != self.published):
            changed = value != self.published
            self.published = value
            return changed
        return False


@dataclass
class ItemLive:
    """What the checks know about one item of a reading sensor (docs/READINGS_PLAN.md §8): the same
    as its own reading keeps in LiveState, under the same names, so engine/reading.py reads either."""

    debouncer: Debouncer = field(default_factory=Debouncer)
    top: str | None = None
    confidence: float = 0.0
    error: str = ""
    changes: deque = field(default_factory=lambda: deque(maxlen=50))
    reading: dict | None = None
    reading_image: bytes | None = None
    reading_restored: bool = False
    reading_mode: str | None = None
    anchors: int = 0  # values confirmed in Review: a check under way ends
    reads: deque = field(default_factory=deque)
    rate_samples: deque = field(default_factory=deque)
    watch: Watch = field(default_factory=Watch)
    wheel_leads: deque = field(default_factory=lambda: deque(maxlen=READING["dial_wheel_lead_samples"]))
    turns: Turns = field(default_factory=Turns)


@dataclass
class ObjectTrack:
    """Published state of one object class of an object sensor."""

    on: bool = False
    count: int = 0  # published count; kept while "on" until the object has cleared
    streak: int = 0  # checks in a row with the object present
    misses: int = 0  # checks in a row without it (see DETECTION["clear_misses"])
    last_seen: float = 0.0
    score: float = 0.0  # best confidence in the last check


@dataclass
class FaceBurst:
    """Checks every FACES["burst_interval_s"] while a person nobody is named for is there (logic.steer_face_burst)."""

    until: float = 0.0  # running until then (at most); 0: not running
    idle: int = 0  # checks in a row without a usable face or the person coming closer
    absent: int = 0  # checks in a row without a person
    best_height: float = 0.0  # the tallest person box (share of the frame) of this burst
    best_face: float = 0.0  # the widest face (pixels) of this burst
    last_height: float = 0.0  # the tallest person box of the last check
    spent: bool = False  # this visit had its burst: none again until the person has gone or comes closer
    low_height: float = 0.0  # spent: the smallest person box since (coming closer than that starts one again)
    started: float = 0.0  # when the burst (the last one) started
    named: bool = False  # someone was named on this visit (nothing asked about then)
    # The best look at a face during it: (rank, frame, what the check found); kept in the history
    # when the burst ends without anyone named or a usable face kept (engine.objects.note_look).
    best_look: tuple | None = None
    # The closest name it never confirmed: (similarity, frame, what the check found); asked about
    # when the burst ends without anyone named.
    pending: tuple | None = None


@dataclass
class SoundRecording:
    """An own sound being recorded from a sound sensor's stream (Start, Stop), then trimmed."""

    id: str
    stream: AudioStream  # sample numbers belong to this stream: one opened again ends the recording
    start: int  # the stream's sample number at Start
    started: float = field(default_factory=time.monotonic)
    stop_s: float | None = None  # seconds from Start to Stop, once stopped
    samples: np.ndarray | None = None  # Start to record_after_s after Stop, speech silenced
    muted_s: int = 0  # seconds of it silenced as speech


@dataclass
class SoundTrack:
    """What a sound sensor publishes for one sound, and the windows that decide it (logic.hear)."""

    on: bool = False
    recent: deque = field(default_factory=lambda: deque(maxlen=SOUND["of_windows"]))  # passed its threshold
    last_heard: float = 0.0  # last window above the lower threshold while on
    score: float = 0.0  # the last window's score
    best: float = 0.0  # the best score since it was heard (for the history)
    row: int | None = None  # the history row of the time it began to be heard
    held: bool = False  # the last window: the model held back by a clip that is not this sound (sounds.correct)
    held_count: int = 0  # times it was held back since the app started (once per sound, through its pauses)
    held_at: float = 0.0  # when a window last held it back (it stays held back through pauses)


@dataclass
class SoundLive:
    """A sound sensor between two windows: its stream, levels, sounds and clips still to cut."""

    stream: AudioStream | None = None  # while the sensor listens
    consumed: int = 0  # the stream's samples looked at
    levels: deque = field(default_factory=lambda: deque(maxlen=SOUND["live_levels"]))  # dBFS per hop, newest last
    background: deque = field(
        default_factory=lambda: deque(maxlen=int(SOUND["background_s"] / SOUND["hop_s"]))
    )  # levels the background is learned from
    line: float | None = None  # the level a window must reach to be analysed
    analysed: bool = False  # the newest hop's window was loud enough and analysed
    scores: dict[str, float] = field(default_factory=dict)  # the last analysed window's, per sound
    tracks: dict[str, SoundTrack] = field(default_factory=dict)
    clips: list[dict] = field(default_factory=list)  # {"row", "start", "end", "key"}: cut once received
    # History rows whose clip is not stored yet -> the best score to ask about once it is (None: no question).
    clip_pending: dict[int, float | None] = field(default_factory=dict)
    room_at: float = 0.0  # when a window of the room was last kept as "other" (own sounds)
    # Per sound, a sound almost heard (SOUND["near_share"]): its track at that lower line, where it
    # began (sample number), and whether the sound was heard meanwhile (then it was no near miss).
    near: dict[str, dict] = field(default_factory=dict)
    near_rows: set[int] = field(default_factory=set)  # history rows of near misses whose clip is on its way
    reported: bool = False  # "no sound" is in the log, until sound comes back
    silent_hops: int = 0  # hops in a row of digital silence (SOUND["dead_silence_s"])


@dataclass
class LiveState:
    frames: deque = field(default_factory=lambda: deque(maxlen=RUNTIME["frame_cache_size"]))
    shares_camera: bool = False  # another sensor uses this camera now (ChecksMixin._note_camera)
    debouncer: Debouncer = field(default_factory=Debouncer)
    probs: dict[str, float] = field(default_factory=dict)
    top: str | None = None
    confidence: float = 0.0
    available: bool | None = None
    error: str = ""
    failure: str = ""  # the unexpected error last logged by the sensor's loop (logged once)
    last_run: float | None = None
    last_flag: float = 0.0
    changes: deque = field(default_factory=lambda: deque(maxlen=50))
    force: bool = False
    force_paused: bool = False  # the forced check was asked for by the user: also when paused
    plate_burst_until: float = 0.0  # reading a plate (logic.steer_plate_burst)
    plate_burst_started: float = 0.0  # when it started (PLATES["burst_max_s"])
    plate_burst_rest_until: float = 0.0  # a burst that ran too long: none again before then
    vehicles_seen: list = field(default_factory=list)  # (box, when) of the last minute's vehicles (the same)
    burst_until: float = 0.0
    face_burst: FaceBurst = field(default_factory=FaceBurst)
    # The looks at faces a stream saw between the last two checks (sources.Look, best first):
    # recognised too by the check that grabbed them (FacesMixin.apply_faces), then let go.
    face_looks: list = field(default_factory=list)
    plate_looks: list = field(default_factory=list)  # the same for plates (PlatesMixin._plates_between)
    # What the stream's scan did since the last check, for the debug log: frames it was asked to
    # look at, left alone as the models were busy with checks, and plates the finder found.
    scan_counts: dict = field(default_factory=lambda: {"frames": 0, "busy": 0, "plates": 0})
    last_probe: float = 0.0
    signature: np.ndarray | None = None  # region thumbnail of the last classified frame
    change_score: float | None = None  # last measured difference, shown in the UI for tuning
    last_trigger: dict | None = None  # {"source": ..., "detail": ..., "at": epoch seconds}
    light_off_task: asyncio.Task | None = None  # lets go of the light after a burst of checks
    light_error: str = ""  # why the light could not be switched (shown in the sensor's settings)
    light_error_entity: str = ""  # the light that error was about (a light chosen since: not shown)
    frame_id: str | None = None  # the frame the last check analysed (still in ``frames`` for a while)
    tracks: dict[str, ObjectTrack] = field(default_factory=dict)  # object sensors, per class
    detections: list[dict] = field(default_factory=list)  # object sensors, last check
    taught_seen: list = field(default_factory=list)  # object sensors: the last check's embedded crops (teach.Seen)
    # Object sensors: the frames the last checks analysed, so a box can be taught a while after
    # it was shown (``frames`` turns over quickly); classes filtered away in the last check and
    # when each was last stored in the history.
    analysed: deque = field(default_factory=lambda: deque(maxlen=TEACH["frames_kept"]))
    filtered_keys: set[str] = field(default_factory=set)
    filtered_logged: dict[str, float] = field(default_factory=dict)
    recheck_at: float = 0.0  # an object that was there went missing: check again then (0: no)
    asked: dict[str, list[float]] = field(
        default_factory=dict
    )  # own label/person -> when the review asked (this cooldown)
    # Faces: what the face search gave for the last person boxes it looked at ("ok" or the
    # problem: "none", "cut", "small", "turned", "unsure", "poor"), for "a usable face in 9 of 40".
    face_stats: deque = field(default_factory=lambda: deque(maxlen=FACES["stats_window"]))
    face_frame: tuple[int, int] | None = None  # the size of the last frame looked at for faces
    face_min_px: float | None = None  # the smallest face (its width) it was looked at with
    face_logged: tuple[float, float] = (0.0, 0.0)  # when a face nobody is named for was last kept, and its width
    plate_events: dict[str, float] = field(default_factory=dict)  # car key or plate announced -> when last seen
    plate_frame: tuple[int, int] | None = None  # the size of the last frame its plates were looked for in
    # car key -> how it is known (plates.identified_by), and when its look was last learned or checked
    car_identified: dict[str, str | None] = field(default_factory=dict)
    plate_learned: dict[str, float] = field(default_factory=dict)
    # Reading sensors: the last read {"text", "score", "value", "reason", "at"} and the image
    # the reader saw (JPEG), shown in the UI so a bad region or display setting is easy to spot.
    reading: dict | None = None
    reading_image: bytes | None = None
    reading_restored: bool = False  # last published value loaded from the history after a restart
    reading_mode: str | None = None  # the mode its last check read with (a new one starts over)
    anchors: int = 0  # values confirmed in Review (engine.reading.anchor_reading): a check under way ends
    # Reading sensors, for the diagnostic entities: (time, accepted) of the last day's readings,
    # and (time, value) of accepted readings of a counter for its rate (see readers.counter_rate).
    reads: deque = field(default_factory=deque)
    rate_samples: deque = field(default_factory=deque)
    watch: Watch = field(default_factory=Watch)  # counters: how much the value may go up next
    # Counters with pointer dials: how far the last wheel was seen ahead of the ×0.1 dial in the
    # last accepted new values (readers.lead_sample), restored from the history after a restart.
    wheel_leads: deque = field(default_factory=lambda: deque(maxlen=READING["dial_wheel_lead_samples"]))
    turns: Turns = field(default_factory=Turns)  # turning dials: the turns counted (turns.py)
    # Reading sensors: the camera's picture has another size than the region was drawn on
    # ({"from": [w, h], "to": [w, h], "since": epoch seconds}); readings are held until it is
    # back or the user accepts it (engine/reading.py).
    camera_changed: dict | None = None
    items: dict[str, ItemLive] = field(default_factory=dict)  # a reading sensor's items, by key
    sound: SoundLive | None = None  # sound sensors, while they listen
    # Sent to Home Assistant when it changed: topic -> (what it showed, when), see PublishingMixin._send_on_change.
    sent_on_change: dict[str, tuple[object, float]] = field(default_factory=dict)

    def remember(self, data: bytes) -> str:
        frame_id = f"{time.time_ns():x}"
        self.frames.append((frame_id, data))
        return frame_id

    def frame(self, frame_id: str | None) -> bytes | None:
        for fid, data in reversed(self.frames):
            if frame_id is None or fid == frame_id:
                return data
        return None

    def analysed_frame(self, frame_id: str) -> bytes | None:
        """A frame a recent check analysed (or any frame still cached)."""
        for fid, data in reversed(self.analysed):
            if fid == frame_id:
                return data
        return self.frame(frame_id)
