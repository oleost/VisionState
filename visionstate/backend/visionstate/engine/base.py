"""What every part of the runtime shares: its state (set up here) and the few methods all parts use.

The parts (``checks``, ``objects``, ``reading``, ``teaching``, ``models``, ``training``,
``publishing``, ``history``, ``reminders``) are mixins of ``Runtime``. Each one inherits ``RuntimeBase`` and the
parts it uses, so what a part depends on is written in its class line.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

import numpy as np
from sqlalchemy import select

from .. import backbones, classifier, detectors, faces, imaging, plates, readers, sounds, teach
from ..db import Database, Sensor
from ..ha_events import HaEventListener
from ..lights import Lights
from ..mqtt import MqttBridge
from ..settings import RUNTIME, Settings, merge_review, merge_teach
from ..shared_frames import SharedFrames
from ..sources import CameraUses, FrameGrabber, HomeAssistant
from ..storage import Storage
from .state import LiveState, SensorConfig, SoundRecording

log = logging.getLogger(__name__)


class RuntimeBase:
    # Made by Runtime.__init__: they call back into parts that are not in the base.
    mqtt: MqttBridge
    ha_events: HaEventListener

    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.storage = Storage(settings)
        self.ha = HomeAssistant(settings)
        self.lights = Lights(lambda: self.ha)  # sensors' lights, shared by checks and open views
        self.camera_uses = CameraUses()  # ESP32 cameras of ours, set up for their sensors (sources.py)
        self.grabber = FrameGrabber(self.ha, self.camera_uses)
        self.shared_frames = SharedFrames(
            lambda kind, source, camera: self.grabber.grab(kind, source, camera=camera),
            imaging.decode,
            RUNTIME["shared_frame_window_s"],
        )
        # Sensors that may share a picture -> their camera and light (ChecksMixin._note_camera), and their light's delay
        self._camera_of: dict[int, tuple[str, str, tuple | None]] = {}
        self._light_delay_of: dict[int, float] = {}
        # (light, camera host) -> (whether the light is that camera's own flash, when looked up)
        self._own_flashes: dict[tuple[str, str], tuple[bool, float]] = {}
        # The speed test (engine/benchmark.py): the last one, and while it runs no sensor checks.
        self.benchmark = None
        self.benchmark_paused = False
        self._benchmark_task: asyncio.Task | None = None
        self._steps_running = 0
        self._retrain_after_benchmark: set[int] = set()
        self._entity_index: dict[str, set[int]] = {}  # trigger entity -> sensor ids
        # unique ID -> entity ID of our entities in Home Assistant's entity registry (empty outside HA)
        self.ha_entity_ids: dict[str, str] = {}
        self._registry_wanted = asyncio.Event()  # discovery was published: read the registry again
        self.enable_in_ha: set[str] = set()  # unique IDs just chosen: to be on (publishing._enable_chosen)
        self.global_review: dict = {}  # global review rules (DB setting "review")
        self.global_teach: dict = {}  # the user's teaching limits for all sensors (DB setting "teach")
        self.global_faces: dict = {}  # the user's face limits for all sensors (DB setting "faces")
        self.storage_rules: dict = {}  # history limits (DB setting "storage"); see storage_limits()
        self.history_trimmed = False  # frames were removed to stay under the size limit (until limits change)
        self.reminder_rules: dict = {}  # the review reminder (DB setting "reminder"); see reminder_settings()
        self.reminder_sent_at: float | None = None  # this round's last reminder (DB setting "reminder_sent_at")
        self._reminder_wanted = asyncio.Event()  # the review queue changed: look at the reminder now
        self.embedder: backbones.Embedder | None = None
        self.embedder_error = ""
        self.detector: detectors.Detector | None = None  # loaded on first use by an object sensor
        self.detector_error = ""
        self._detector_lock = asyncio.Lock()
        self._published_classes: dict[int, set[str]] = {}  # object sensor -> classes in discovery
        self.reader: readers.Reader | None = None  # loaded on first use by a reading sensor
        self.reader_error = ""
        self._reader_lock = asyncio.Lock()
        # Wheel readers by id, each loaded on first use by a counter that reads with it.
        self.wheel_readers: dict[str, readers.WheelReader] = {}
        self.wheel_reader_error = ""
        self._wheel_reader_lock = asyncio.Lock()
        # Faces (object sensors): the face model, loaded in the background when a sensor turns face
        # recognition on (engine/faces.py); the chosen recogniser (DB setting "face_model").
        self.face_model: faces.FaceModel | None = None
        self.face_choice = faces.DEFAULT_RECOGNISER
        self.face_error = ""
        self.face_progress: dict | None = None  # {"done", "total"} bytes while it downloads
        self.face_embedding: dict | None = None  # {"done", "total"} taught faces while they are embedded
        self._face_lock = asyncio.Lock()
        self._face_task: asyncio.Task | None = None
        self.face_index: faces.FaceIndex | None = None  # the people's taught faces; built on use
        self._face_generation = 0
        # Where each person is seen (their own entity, sensor.visionstate_<key>): what was last
        # published, and when and on which sensor they were last seen.
        self._person_where: dict[str, str] = {}
        self._person_last: dict[str, tuple[float, int]] = {}
        # Licence plates (object sensors): the plate model, loaded in the background when a sensor
        # turns plate reading on (engine/plates.py); the chosen one (DB setting "plate_model").
        self.plate_model: plates.PlateModel | None = None
        self.plate_choice = plates.DEFAULT_MODEL
        self.plate_error = ""
        self.plate_progress: dict | None = None  # {"done", "total"} bytes while it downloads
        self._plate_lock = asyncio.Lock()
        self._plate_task: asyncio.Task | None = None
        # Sound sensors: the sound model (loaded on first use), each sensor's head for its own sounds,
        # and the windows of its room kept as "other" (engine/sound.py).
        self.sound_model: sounds.SoundModel | None = None
        self.sound_model_error = ""
        self._sound_lock = asyncio.Lock()
        self.sound_heads: dict[int, sounds.SoundHead] = {}
        self.sound_room: dict[int, np.ndarray] = {}
        self.sound_recordings: dict[int, SoundRecording] = {}  # an own sound being recorded, per sensor
        self.heads: dict[int, classifier.Head] = {}
        # The backbone chosen (load_embedder), also while it could not be loaded: backbone_id is read
        # in async code, so not from the database.
        self.backbone_chosen = backbones.DEFAULT_BACKBONE
        self.taught: dict[int, teach.TaughtIndex] = {}  # object sensors; built on use, dropped on change
        self._taught_generation: dict[int, int] = {}  # counts changes to each sensor's taught boxes
        self.live: dict[int, LiveState] = {}
        self.training: set[int] = set()
        self._tasks: dict[int, asyncio.Task] = {}
        self._stopping: set[int] = set()  # sensors whose loop ends after the step under way (stop_loop)
        self._wake: dict[int, asyncio.Event] = {}
        self._retrain_handles: dict[int, asyncio.TimerHandle] = {}
        self._background: set[asyncio.Task] = set()
        self._sem = asyncio.Semaphore(RUNTIME["max_concurrent_inferences"])
        self._loop: asyncio.AbstractEventLoop | None = None

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
        """Run ``coro`` in the background, keeping a reference so it is not garbage-collected."""
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    def _sensor_ids(self, kind: str | None = None) -> list[int]:
        with self.db.session() as s:
            query = select(Sensor.id)
            if kind is not None:
                query = query.where(Sensor.kind == kind)
            return list(s.scalars(query))

    def load_sensor(self, sensor_id: int) -> SensorConfig | None:
        with self.db.session() as s:
            row = s.get(Sensor, sensor_id)
            return SensorConfig.from_row(row) if row else None

    def live_state(self, sensor_id: int) -> LiveState:
        live = self.live.get(sensor_id)
        if live is None:  # not setdefault: a LiveState is a lot to make on every call
            live = self.live[sensor_id] = LiveState()
        return live

    def _on_loop(self, func: Callable[..., object], *args: object) -> bool:
        """Run ``func`` on the event loop. Returns True when called from another thread (deferred).

        Sync API endpoints and ``asyncio.to_thread`` workers run in threads; asyncio objects
        (events, timers) may only be touched from the loop thread.
        """
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if self._loop is not None and running is not self._loop:
            self._loop.call_soon_threadsafe(func, *args)
            return True
        return False

    def wake(self, sensor_id: int, force: bool = False, paused_too: bool = False) -> None:
        """Let the sensor's loop look again; ``force`` checks now (a paused sensor only with ``paused_too``)."""
        if self._on_loop(self.wake, sensor_id, force, paused_too):
            return
        if force:
            live = self.live_state(sensor_id)
            live.force = True
            live.force_paused = live.force_paused or paused_too
        event = self._wake.get(sensor_id)
        if event:
            event.set()

    def review_rules(self, cfg: SensorConfig) -> dict:
        return merge_review(self.global_review, cfg.review)

    @property
    def backbone_id(self) -> str:
        """The backbone in use (or chosen, while it loads)."""
        return self.embedder.spec.id if self.embedder else self.backbone_chosen

    def teach_limits(self, cfg: SensorConfig) -> dict:
        """An object sensor's teaching limits: the backbone's defaults < global < the sensor's own."""
        return merge_teach(self.backbone_id, self.global_teach, cfg.objects.get("teach"))

    def face_limits(self, cfg: SensorConfig | None) -> dict[str, float]:
        """An object sensor's face limits: the face model's defaults < global < the sensor's own
        (``None``: the global ones)."""
        return faces.merge_limits(self.face_choice, self.global_faces, cfg.objects.get("faces") if cfg else None)
