"""The runtime engine: lifecycle, sensors and triggers; the rest comes from the mixins."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from sqlalchemy import select

from .. import backbones, classifier, detectors, faces, plates, readers
from ..db import Database, Sensor
from ..ha_events import HaEventListener, enable_entities, fetch_registry, our_enabled, our_entity_ids
from ..mqtt import MqttBridge, SensorDescriptor
from ..settings import KIND_OBJECTS, KIND_READING, KIND_SOUND, KIND_STATES, RUNTIME, Settings, merge_triggers
from .benchmark import BenchmarkMixin
from .history import HistoryMixin
from .logic import entity_triggers
from .reminders import RemindersMixin
from .sound import room_path
from .state import SensorConfig

log = logging.getLogger(__name__)


class Runtime(BenchmarkMixin, HistoryMixin, RemindersMixin):
    """Runs every sensor, trains heads and publishes results; one instance per app.

    The parts live in mixins, one file each, on top of ``RuntimeBase`` (base.py: the shared state).
    Each part inherits the parts it uses, so BenchmarkMixin brings in the checks, ChecksMixin objects, reading, teaching,
    models, training and publishing; HistoryMixin the clean-up; RemindersMixin the review reminder.
    """

    def __init__(self, settings: Settings, db: Database):
        super().__init__(settings, db)
        self.mqtt = MqttBridge(settings, self._on_command, self._on_connect)
        self.ha_events = HaEventListener(settings, self._on_ha_state)
        # Done once MQTT is connected (a restored backup: the entities the data before it had).
        self.on_first_connect: list[Callable[[MqttBridge], Awaitable[None]]] = []

    async def start(self) -> None:
        """Load the settings and the backbone, retrain outdated heads, start every sensor's loop,
        MQTT, the Home Assistant event stream and the housekeeping loops."""
        self._loop = asyncio.get_running_loop()
        self.global_review = await asyncio.to_thread(self.db.get_dict, "review")
        self.global_teach = await asyncio.to_thread(self.db.get_dict, "teach")
        self.global_faces = await asyncio.to_thread(self.db.get_dict, "faces")
        self.storage_rules = await asyncio.to_thread(self.db.get_dict, "storage")
        self.reminder_rules = await asyncio.to_thread(self.db.get_dict, "reminder")
        self.reminder_sent_at = await asyncio.to_thread(self.db.get_setting, "reminder_sent_at")
        await asyncio.to_thread(self.benchmark_delete_downloads)  # a speed test that never ended
        # Keep the models this installation uses, even when a later release recommends others.
        await asyncio.to_thread(self._pin_setting, "backbone", backbones.DEFAULT_BACKBONE)
        await asyncio.to_thread(self._pin_setting, "detector", detectors.DEFAULT_DETECTOR)
        await asyncio.to_thread(self._pin_setting, "reader", readers.DEFAULT_READER)
        self.face_choice = await asyncio.to_thread(self.db.get_text, "face_model", faces.DEFAULT_RECOGNISER)
        if self.face_choice not in faces.RECOGNISERS:
            self.face_choice = faces.DEFAULT_RECOGNISER
        self.plate_choice = await asyncio.to_thread(self.db.get_text, "plate_model", plates.DEFAULT_MODEL)
        if self.plate_choice not in plates.MODELS:
            self.plate_choice = plates.DEFAULT_MODEL
        threads = await asyncio.to_thread(self.db.get_setting, "inference_threads", RUNTIME["inference_threads"])
        backbones.set_threads(threads if isinstance(threads, int) else RUNTIME["inference_threads"])
        backbone_id = await asyncio.to_thread(self.db.get_text, "backbone", backbones.DEFAULT_BACKBONE)
        try:
            await self.load_embedder(backbone_id)
        except Exception as err:  # noqa: BLE001
            log.exception("Could not load backbone %s", backbone_id)
            self.embedder_error = str(err)
        for sensor_id in await asyncio.to_thread(self._sensor_ids, KIND_STATES):
            if await asyncio.to_thread(self.heads_load, sensor_id):
                log.info("Sensor %s: model from another version, retraining from stored images", sensor_id)
                self.schedule_retrain(sensor_id, delay=0)
        await asyncio.to_thread(self.adopt_car_labels)  # own labels of a vehicle kind: cars of the household
        await asyncio.to_thread(self.restore_last_seen)  # "last seen" survives an update or restart
        for sensor_id in await asyncio.to_thread(self._sensor_ids):
            self._start_loop(sensor_id)
        await self.faces_settled()  # sensors that recognise faces: load the face model in the background
        await self.plates_settled()  # sensors that read plates: the plate model, the same way
        self._spawn(self.sound_settled())  # sound sensors with own sounds: their heads
        await self.refresh_trigger_entities()
        self.ha_events.start()
        self.mqtt.start()
        self._spawn(self._cleanup_loop())
        self._spawn(self._light_sweep_loop())
        self._spawn(self._reminder_loop())
        if self.ha_events.enabled:
            self._spawn(self._entity_registry_loop())

    async def _on_connect(self) -> None:
        """MQTT (re)connected: every sensor's entities, then each person's own entity."""
        await self._on_mqtt_connect()
        await self.publish_people()
        actions, self.on_first_connect = self.on_first_connect, []
        for action in actions:
            await action(self.mqtt)

    async def stop(self) -> None:
        for sensor_id in list(self.live):
            self.stop_listening(sensor_id)
        for handle in self._retrain_handles.values():
            handle.cancel()
        for task in [*self._tasks.values(), *self._background]:
            task.cancel()
        await self.shared_frames.close()
        await self.mqtt.stop()
        await self.ha_events.stop()
        await self.grabber.close()
        await self.ha.close()

    def release(self) -> None:
        """After ``stop``, when another runtime takes over in this process (a restored backup):
        let go of the models, the sensors' heads and the frames kept in memory, and give the
        memory back, so two sets of models are never loaded at once."""
        self.embedder = self.detector = self.reader = None
        self.wheel_readers.clear()
        self.face_model = self.face_index = None
        self.plate_model = None
        self.sound_model = None
        self.sound_heads.clear()
        self.sound_room.clear()
        self.heads.clear()
        self.taught.clear()
        self.live.clear()
        backbones.release_memory()

    async def _entity_registry_loop(self) -> None:
        """Keeps ha_entity_ids up to date: now and then, and shortly after discovery was published."""
        last_error = ""
        while True:
            # Cleared before reading, not after: discovery published while it is read asks again.
            self._registry_wanted.clear()
            try:
                registry = await fetch_registry(self.ha_events.url, self.ha_events.token)
                self.ha_entity_ids = our_entity_ids(registry)
                await self.settle_entity_choices(our_enabled(registry))
                await self._enable_chosen(registry)
                last_error = ""
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - keep the last known IDs and try again later
                error = str(err) or type(err).__name__
                if error != last_error:
                    log.warning("Could not read the entity IDs from Home Assistant: %s", error)
                last_error = error
            try:
                await asyncio.wait_for(self._registry_wanted.wait(), timeout=RUNTIME["entity_registry_refresh_s"])
            except TimeoutError:
                continue
            await asyncio.sleep(RUNTIME["entity_registry_delay_s"])  # let Home Assistant create the entities

    async def _enable_chosen(self, registry: list[dict]) -> None:
        """Entities just ticked on a sensor's Home Assistant tab are on there, once. Home Assistant
        gives a removed entity that comes back what it had, so one that was switched off stays off.
        One switched off there later is the user's own choice and is left alone."""
        found = [e for e in registry if e.get("unique_id") in self.enable_in_ha]
        off = [e["entity_id"] for e in found if e.get("disabled_by")]
        if off:
            await enable_entities(self.ha_events.url, self.ha_events.token, off)
            log.info("Switched on in Home Assistant, as chosen: %s", ", ".join(off))
        self.enable_in_ha -= {e["unique_id"] for e in found}

    def _start_loop(self, sensor_id: int) -> None:
        self._wake.setdefault(sensor_id, asyncio.Event())
        if sensor_id not in self._tasks or self._tasks[sensor_id].done():
            self._tasks[sensor_id] = asyncio.create_task(self._sensor_loop(sensor_id), name=f"sensor-{sensor_id}")

    async def sensor_created(self, sensor_id: int) -> None:
        cfg = await asyncio.to_thread(self.load_sensor, sensor_id)
        if cfg:
            await self.publish_discovery(cfg)
        self._start_loop(sensor_id)
        await self.refresh_trigger_entities()
        if cfg and cfg.is_objects:
            await self.faces_settled()  # made with face recognition on (the wizard)
            await self.plates_settled()
        if cfg and cfg.is_sound:
            await self.train_sound_head(cfg)  # imported with own sounds or taught built-in ones

    async def sensor_updated(self, sensor_id: int, retrain: bool) -> None:
        cfg = await asyncio.to_thread(self.load_sensor, sensor_id)
        if cfg is None:
            return
        await self.publish_discovery(cfg)
        if retrain:
            self.schedule_retrain(sensor_id, delay=0)
        self.taught.pop(sensor_id, None)  # own labels or classes may have changed
        self.live_state(sensor_id).signature = None  # the region may have moved
        await self.refresh_trigger_entities()
        if cfg.is_objects:
            await self.faces_settled()
            await self.plates_settled()
        if cfg.kind == KIND_READING:
            await self.release_wheel_readers()  # a counter may read with another one now
            await self._relearn_wheel_leads(cfg)
        if cfg.is_sound:
            await self.train_sound_head(cfg)  # own sounds, or learning the room, may have changed
        self.wake(sensor_id)

    async def _relearn_wheel_leads(self, cfg: SensorConfig) -> None:
        """A counter's settings changed: how far its last wheel runs ahead of its dial, and where it
        rests (_restore_wheel_rests: only from readings of the region it has now), is learned
        again from the values it accepted with as many digits and dials as it has now (as after a
        restart: _restore_wheel_leads), not kept from what it had before (another meter, other dials).
        Another mode is its check's to see (engine.reading._start_mode): one may be under way already."""
        live = self.live.get(cfg.id)
        if live is None or not live.reading_restored:
            return  # restored at its next check
        settings = cfg.reading
        leads: list[int] = []
        rests: dict[int, float] = {}
        if settings["mode"] == "counter" and settings.get("dials"):
            leads = await asyncio.to_thread(self._restore_wheel_leads, cfg.id, settings)
            rests = await asyncio.to_thread(self._restore_wheel_rests, cfg.id, cfg.roi, settings)
        live.wheel_leads.clear()
        live.wheel_leads.extend(leads)
        live.wheel_rests.clear()
        live.wheel_rests.update(rests)

    async def stop_loop(self, sensor_id: int) -> None:
        """End a sensor's loop after the step under way, before the sensor is deleted: cancelled, a
        check waiting for a thread that writes its history (or anything else) returned at once and
        the thread wrote after the sensor's files were gone. Cancelled only when it takes longer
        than RUNTIME["delete_wait_s"]."""
        task = self._tasks.get(sensor_id)
        if task is None:
            return
        self._stopping.add(sensor_id)
        try:
            event = self._wake.get(sensor_id)
            if event:
                event.set()
            done, _ = await asyncio.wait({task}, timeout=RUNTIME["delete_wait_s"])
            if not done:
                task.cancel()
                await asyncio.wait({task}, timeout=RUNTIME["delete_wait_s"])
        finally:
            self._stopping.discard(sensor_id)
            if task.done():
                self._tasks.pop(sensor_id, None)

    async def sensor_deleted(self, sensor_id: int, descriptor: SensorDescriptor) -> None:
        """Stop a deleted sensor and remove everything of it: entities, files, its head; free
        the detector or reader when no sensor uses it any more. Its loop is waited for (up to
        RUNTIME["delete_wait_s"]), so that a check under way does not leave anything behind."""
        task = self._tasks.pop(sensor_id, None)
        if task:
            task.cancel()
            await asyncio.wait({task}, timeout=RUNTIME["delete_wait_s"])
        handle = self._retrain_handles.pop(sensor_id, None)
        if handle:
            handle.cancel()
        self.training.discard(sensor_id)
        self._wake.pop(sensor_id, None)
        self.stop_listening(sensor_id)
        self.sound_recordings.pop(sensor_id, None)
        self._taught_generation.pop(sensor_id, None)
        self.live.pop(sensor_id, None)  # after its loop ended: a check's last step lets go of its light
        self._camera_of.pop(sensor_id, None)
        self._light_delay_of.pop(sensor_id, None)
        self.sound_heads.pop(sensor_id, None)
        self.sound_room.pop(sensor_id, None)
        room_path(self.settings.heads_dir, sensor_id).unlink(missing_ok=True)
        self.heads.pop(sensor_id, None)
        self.taught.pop(sensor_id, None)
        self._person_last = {k: v for k, v in self._person_last.items() if v[1] != sensor_id}
        self._published_classes.pop(sensor_id, None)
        classifier.head_path(self.settings.heads_dir, sensor_id).unlink(missing_ok=True)
        classifier.legacy_path(self.settings.heads_dir, sensor_id).unlink(missing_ok=True)
        await self.mqtt.remove_discovery(descriptor)
        await asyncio.to_thread(self.storage.delete_sensor, sensor_id)
        await self.publish_review_count()
        await self.refresh_trigger_entities()
        if descriptor.kind == KIND_OBJECTS and not await asyncio.to_thread(self._sensor_ids, KIND_OBJECTS):
            self.detector = None  # the last object sensor is gone: free the memory
        if descriptor.kind == KIND_OBJECTS:
            await self.faces_settled()
            await self.plates_settled()
        if descriptor.kind == KIND_READING and not await asyncio.to_thread(self._sensor_ids, KIND_READING):
            self.reader = None
        if descriptor.kind == KIND_READING:
            await self.release_wheel_readers()
        if descriptor.kind == KIND_SOUND and not await asyncio.to_thread(self._sensor_ids, KIND_SOUND):
            self.sound_model = None
        await asyncio.to_thread(backbones.release_memory)

    def set_global_review(self, rules: dict) -> None:
        self.global_review = dict(rules)
        self.db.set_setting("review", self.global_review)

    def set_global_teach(self, limits: dict) -> None:
        """The user's teaching limits for all sensors; only the ones set (not None) are kept."""
        self.global_teach = {k: v for k, v in limits.items() if v is not None}
        self.db.set_setting("teach", self.global_teach)

    def set_global_faces(self, limits: dict) -> None:
        """The user's face limits for all sensors; only the ones set (not None) are kept."""
        self.global_faces = {k: v for k, v in limits.items() if v is not None}
        self.db.set_setting("faces", self.global_faces)

    def _trigger_index(self) -> dict[str, set[int]]:
        index: dict[str, set[int]] = {}
        with self.db.session() as s:
            for row in s.scalars(select(Sensor)):
                for entity in merge_triggers(row.triggers)["entities"]:
                    index.setdefault(entity, set()).add(row.id)
        return index

    async def refresh_trigger_entities(self) -> None:
        self._entity_index = await asyncio.to_thread(self._trigger_index)
        self.ha_events.set_entities(set(self._entity_index))

    def start_burst(self, cfg: SensorConfig, source: str, detail: str) -> None:
        """Check now, then keep checking at the burst pace for the configured duration (on the loop)."""
        if not cfg.enabled:
            return
        live = self.live_state(cfg.id)
        now = time.time()
        live.burst_until = now + cfg.triggers["burst_duration_s"]
        live.last_trigger = {"source": source, "detail": detail, "at": now}
        self.wake(cfg.id, force=True)

    async def _on_ha_state(self, entity_id: str, old: str | None, new: str | None) -> None:
        for sensor_id in self._entity_index.get(entity_id, set()):
            cfg = await asyncio.to_thread(self.load_sensor, sensor_id)
            if cfg is None or not entity_triggers(cfg.triggers, entity_id, new):
                continue
            log.debug("Sensor %s triggered by %s: %s -> %s", sensor_id, entity_id, old, new)
            self.start_burst(cfg, "entity", f"{entity_id}: {old} → {new}")
