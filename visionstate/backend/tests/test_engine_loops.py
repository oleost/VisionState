"""The sensors' loops and what they keep: deleting a sensor while it is checked, a counter whose
settings change, the entity registry, the light sweep, a failed cheap check and what Home Assistant
gets about the last trigger."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from visionstate import imaging
from visionstate.engine import runtime as runtime_module
from visionstate.engine import state as state_module
from visionstate.engine.logic import trigger_for_ha
from visionstate.mqtt import SensorDescriptor
from visionstate.settings import RUNTIME, Settings
from visionstate.sources import SourceError

from .conftest import MODEL_DIR
from .test_shared_frames import Camera, config, engine, share


@pytest.fixture
def runtime(tmp_path):
    from visionstate.db import Database
    from visionstate.engine import Runtime

    settings = Settings(
        data_dir=tmp_path / "data", media_dir=tmp_path / "media", frontend_dir=tmp_path / "none",
        bundled_models_dir=MODEL_DIR,
    )  # fmt: skip
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.init()
    yield Runtime(settings, db)
    db.engine.dispose()


def add_sensor(rt, kind: str = "single_state", reading: dict | None = None) -> int:
    from visionstate.db import Sensor, State

    with rt.db.session() as s:
        row = Sensor(slug="door", name="Door", source_type="http", source="x", interval_s=5, threshold=0.6,
                     debounce=1, kind=kind, reading=reading,
                     states=[State(key="open", name="Open", color="#fff")] if kind == "single_state" else [])  # fmt: skip
        s.add(row)
        s.flush()
        return row.id


def test_a_sensor_deleted_during_a_check_leaves_nothing_behind(runtime, monkeypatch):
    """Deleting a sensor did not wait for its loop: what a check under way did after being stopped
    (letting go of its light made its live state again) came after the clean-up, and its retrain
    and wake-up were kept."""
    rt = runtime
    sensor_id = add_sensor(rt)
    rt.mqtt.remove_discovery = AsyncMock()
    rt.publish_review_count = AsyncMock()
    rt.refresh_trigger_entities = AsyncMock()

    async def run():
        async def checking() -> None:
            try:
                await asyncio.sleep(100)
            finally:
                await asyncio.sleep(0.05)  # a check's last step: letting go of its light
                rt.live_state(sensor_id)

        rt._wake[sensor_id] = asyncio.Event()
        rt._tasks[sensor_id] = asyncio.create_task(checking())
        rt.schedule_retrain(sensor_id, delay=60)
        handle = rt._retrain_handles[sensor_id]
        await asyncio.sleep(0.01)
        await rt.sensor_deleted(sensor_id, SensorDescriptor(slug="door", name="Door", state_keys=["open"]))
        await asyncio.sleep(0.1)
        assert sensor_id not in rt.live
        assert sensor_id not in rt._wake and sensor_id not in rt._retrain_handles
        assert handle.cancelled() and sensor_id not in rt.training

    asyncio.run(run())


def test_a_sensor_is_deleted_after_what_its_check_writes(runtime):
    """Cancelled, a check waiting for a thread that writes its history returned at once: the thread
    saved the frame and the row after the sensor and its files were gone. The loop now ends after
    the step under way."""
    import time

    rt = runtime
    sensor_id = add_sensor(rt)
    written: list[float] = []

    def write() -> None:
        time.sleep(0.2)
        written.append(time.monotonic())

    async def step(sid):  # noqa: ANN001
        await asyncio.to_thread(write)  # a check's history
        return 0.01

    async def run():
        rt._sensor_step = step
        rt._wake[sensor_id] = asyncio.Event()
        rt._tasks[sensor_id] = asyncio.create_task(rt._sensor_loop(sensor_id))
        await asyncio.sleep(0.05)
        await rt.stop_loop(sensor_id)
        assert written and written[-1] <= time.monotonic()
        assert sensor_id not in rt._tasks and sensor_id not in rt._stopping
        count = len(written)
        await asyncio.sleep(0.3)
        assert len(written) == count  # no step after

    asyncio.run(run())


def test_a_counter_learns_its_wheel_lead_again_when_its_settings_change(runtime, monkeypatch):
    """A counter kept the lead learned for its old digits and dials until a restart, while a restart
    restored only what was read with the new ones: the same sensor read differently before and after."""
    from visionstate.settings import merge_reading

    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "counter", "digits": 5, "dials": [{"x": 0.5}]})
    cfg = rt.load_sensor(sensor_id)
    asked: list[dict] = []

    def restored(sid: int, settings: dict) -> list[int]:
        asked.append(settings)
        return [1, 1]

    monkeypatch.setattr(rt, "_restore_wheel_leads", restored)
    monkeypatch.setattr(rt, "_restore_wheel_rests", lambda sid, roi, settings: {30: -0.2})

    async def run():
        live = rt.live_state(sensor_id)
        await rt._relearn_wheel_leads(cfg)
        assert not asked  # not restored yet: its next check does that
        live.reading_restored = True
        live.wheel_leads.extend([3, 3, 3])  # learned for the old setup
        live.wheel_rests[50] = 0.1
        await rt._relearn_wheel_leads(cfg)
        assert list(live.wheel_leads) == [1, 1] and asked[-1]["digits"] == 5
        assert live.wheel_rests == {30: -0.2}
        cfg.reading = merge_reading({"mode": "counter", "digits": 5, "dials": []})
        await rt._relearn_wheel_leads(cfg)
        assert list(live.wheel_leads) == [] and live.wheel_rests == {}

    asyncio.run(run())


def test_entities_chosen_while_the_registry_is_read_are_not_missed(monkeypatch):
    """The registry loop cleared its wake-up after reading: discovery published while it read
    waited a whole refresh period before the entity it chose was switched on."""
    rt = object.__new__(runtime_module.Runtime)
    rt._registry_wanted = asyncio.Event()
    rt.ha_events = type("Events", (), {"url": "http://ha", "token": "t"})()
    rt.settle_entity_choices = AsyncMock()
    rt._enable_chosen = AsyncMock()
    monkeypatch.setitem(RUNTIME, "entity_registry_refresh_s", 60.0)
    monkeypatch.setitem(RUNTIME, "entity_registry_delay_s", 0.0)
    reads: list[int] = []

    async def fetch(url: str, token: str) -> list:
        reads.append(1)
        if len(reads) == 1:
            rt._registry_wanted.set()  # discovery published meanwhile
        return []

    monkeypatch.setattr(runtime_module, "fetch_registry", fetch)

    async def run():
        task = asyncio.create_task(rt._entity_registry_loop())
        await asyncio.sleep(0.2)
        task.cancel()
        assert len(reads) == 2

    asyncio.run(run())


def test_the_light_sweep_goes_on_after_an_error(monkeypatch):
    """One failed sweep ended the loop for good: a light held by a closed view stayed on."""
    obj = engine(Camera())
    swept: list[int] = []

    class Lights:
        async def sweep(self) -> None:
            swept.append(1)
            if len(swept) == 1:
                raise RuntimeError("Home Assistant went away")

    obj.lights = Lights()
    monkeypatch.setitem(RUNTIME, "light_sweep_s", 0.01)

    async def run():
        task = asyncio.create_task(obj._light_sweep_loop())
        await asyncio.sleep(0.2)
        assert not task.done()
        task.cancel()

    asyncio.run(run())
    assert len(swept) > 2


def test_a_camera_back_after_a_failed_probe_is_available_again():
    """A cheap check that could not take a frame said "camera unavailable", and when the next ones
    saw no change no check followed to set it right: the page showed the error for good."""

    async def run():
        camera = Camera()
        obj = engine(camera)
        cfg = config(1, triggers={"light_entity": "", "change_share": 0.5, "burst_duration_s": 10})
        obj.run_once = AsyncMock()
        live = obj.live_state(1)
        small = imaging.decode_for_signature(camera.data, cfg.roi)
        live.signature = imaging.region_signature(small, cfg.roi)
        sent: list[str] = []

        async def send(cfg, topic, payload, retain=False):  # noqa: ANN001
            if topic.endswith("/availability"):
                sent.append(payload)

        obj._send = send
        camera.error = SourceError("timed out")
        await obj.probe(cfg)
        assert not live.available and live.error
        camera.error = None
        await obj.probe(cfg)
        assert live.available and live.error == ""
        assert obj.run_once.await_count == 0  # nothing changed: no check
        # Home Assistant says the same as the page, also when a full check made it unavailable.
        live.available, live.error = False, "timed out"  # as run_once does
        await obj.probe(cfg)
        assert live.available and sent == ["offline", "online", "online"]
        await obj.shared_frames.close()

    asyncio.run(run())


def test_a_sensor_that_keeps_its_stream_open_does_not_share_its_camera():
    """A sensor with faces or plates on a stream that shared its camera took the shared frame, and
    its grabs no longer looked between the checks: a passing car's plate was missed."""
    obj = engine(Camera())
    obj.keeps_stream = lambda cfg: cfg.id == 2
    a, b, c = config(1), config(2), config(3)
    share(obj, a, b, c)
    assert obj.live_state(1).shares_camera and obj.live_state(3).shares_camera
    assert not obj.live_state(2).shares_camera


def test_home_assistant_gets_the_last_trigger_without_what_changes_every_time():
    """The time of the last trigger and the share of the region that changed made the attributes
    new at every trigger, and Home Assistant stored each as a row although the state stayed."""
    one = trigger_for_ha({"source": "change", "detail": "12.3% of the region changed", "at": 1.0})
    two = trigger_for_ha({"source": "change", "detail": "40.1% of the region changed", "at": 9.0})
    assert one == two == {"source": "change", "detail": "the region changed"}
    entity = {"source": "entity", "detail": "binary_sensor.gate: off → on", "at": 5.0}
    assert trigger_for_ha(entity) == {"source": "entity", "detail": "binary_sensor.gate: off → on"}
    assert trigger_for_ha(None) is None


def test_a_view_of_a_sensor_gone_makes_no_live_state(runtime):
    assert runtime.frame_for_view(999) is None
    assert 999 not in runtime.live


def test_the_backbone_in_use_is_known_without_the_database(runtime):
    """With no backbone loaded, backbone_id read the database on the event loop at every object check."""

    def no_database(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("read the database")

    runtime.embedder = None
    runtime.backbone_chosen = "dinov2-small"
    runtime.db.get_text = no_database
    assert runtime.backbone_id == "dinov2-small"


def test_a_backbone_that_fails_to_load_is_not_the_one_in_use(runtime, monkeypatch):
    """A failed change kept the new backbone as chosen while the database kept the old one: with no
    backbone loaded, the teaching limits were judged by the defaults of one not in use."""
    from visionstate import backbones

    def broken(*args, **kwargs):  # noqa: ANN002, ANN003
        raise OSError("download failed")

    other = next(b for b in backbones.BACKBONES if b != "dinov2-small")
    runtime.embedder, runtime.backbone_chosen = None, "dinov2-small"
    monkeypatch.setattr(backbones, "download", broken)
    monkeypatch.setattr(runtime, "model_path", lambda spec: None)
    with pytest.raises(OSError):
        asyncio.run(runtime.set_backbone(other))
    assert runtime.backbone_id == "dinov2-small"


def test_only_object_sensors_look_up_what_is_shared(runtime, monkeypatch):
    """Every sensor looked up the people and household cars at every pass of its loop, for nothing
    but object sensors."""
    calls: list[int] = []
    original = state_module.with_shared

    def counted(*args, **kwargs):  # noqa: ANN002, ANN003
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(state_module, "with_shared", counted)
    reading = add_sensor(runtime, "reading", {"mode": "counter"})
    assert runtime.load_sensor(reading) is not None
    assert not calls
