"""What VisionState sends Home Assistant when entities go, the MQTT bridge that must not end, keys
that would share an entity with a sensor's own, and exports and uploads that are partly broken."""

import asyncio
import io
import json
import struct
import zipfile

import pytest
from fastapi import HTTPException

from visionstate import bundle, mqtt
from visionstate.api.sounds import own_sound
from visionstate.api.teach import import_custom, own_label
from visionstate.mqtt import MqttBridge, key_clashes, reading_entity, topics
from visionstate.settings import RUNTIME, merge_objects

from .test_home_assistant_tab import counter, settings_in
from .test_reading_export import FRAME, add, export, setup  # noqa: F401 - the fixture


class Bridge(MqttBridge):
    """A bridge that keeps what it publishes, and the commands that reach it."""

    def __init__(self, tmp_path):
        self.commands: list[tuple[str, str, str]] = []

        async def on_command(slug: str, command: str, payload: str) -> None:
            self.commands.append((slug, command, payload))

        async def on_connect() -> None:
            pass

        super().__init__(settings_in(tmp_path), on_command, on_connect)
        self.published: list[tuple[str, object]] = []

    async def publish(self, topic, payload, retain=False):
        self.published.append((topic, payload))


def test_taking_a_sensor_out_of_home_assistant_sends_no_command_to_itself(tmp_path):
    """Its entities' topics were emptied, its button's and pause switch's commands too: the empty
    messages came back to the bridge as commands, and a paused sensor checked."""
    bridge = Bridge(tmp_path)
    t = topics("meter")
    gone = bridge.removals(counter(), counter(in_ha=False))
    assert t["classify"] not in gone and t["enabled_set"] not in gone and t["state"] in gone

    async def run():
        await bridge.remove_discovery(counter())
        await bridge._dispatch(t["classify"], b"")  # cleared by a tool, or by us before 0.16.0b27
        await bridge._dispatch(t["enabled_set"], b"")
        await bridge._dispatch(t["classify"], b"PRESS")

    asyncio.run(run())
    emptied = {topic for topic, payload in bridge.published if payload == ""}
    assert t["classify"] not in emptied and t["enabled_set"] not in emptied and t["state"] in emptied
    assert bridge.commands == [("meter", "classify", "PRESS")]


def test_a_restored_backup_empties_the_values_of_the_entities_it_turned_off(tmp_path):
    """A restore emptied only the configs of entities gone: turned on again, they showed the value
    from before it."""
    bridge = Bridge(tmp_path)
    asyncio.run(bridge.remove_stale(counter(chosen={"rate": True}), counter(chosen={"rate": False})))
    assert (topics("meter")["rate"], "") in bridge.published


def test_the_mqtt_bridge_goes_on_after_any_error_finding_its_broker(tmp_path, monkeypatch):
    """An answer from the Supervisor without a broker (data: null) raised outside the loop's error
    handling and ended the bridge: no value reached Home Assistant until the app restarted."""
    asked: list[int] = []

    async def resolve(settings):
        asked.append(1)
        raise TypeError("'NoneType' object is not subscriptable")

    monkeypatch.setattr(mqtt, "resolve_config", resolve)
    monkeypatch.setitem(RUNTIME, "mqtt_reconnect_s", 0.01)
    bridge = Bridge(tmp_path)

    async def run():
        bridge.start()
        await asyncio.sleep(0.2)
        assert bridge._task is not None and not bridge._task.done()
        await bridge.stop()

    asyncio.run(run())
    assert len(asked) > 2 and "NoneType" in bridge.last_error


def test_a_supervisor_answer_without_a_broker_is_no_broker(tmp_path, monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {"data": None}

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return Response()

    settings = settings_in(tmp_path)
    monkeypatch.setattr(type(settings), "is_supervised", property(lambda self: True))
    monkeypatch.setattr(mqtt.httpx, "AsyncClient", Client)
    assert asyncio.run(mqtt.resolve_config(settings)) is None


def test_no_new_key_takes_the_id_of_a_sensors_own_entity():
    """An own label "Frame" or "Car count" got the key of the sensor's last frame or of the car's
    count: choosing one away in Home Assistant took both away."""
    stored = merge_objects({"classes": ["car", "person"]})
    for name, taken in (("Frame", "frame"), ("Plate", "plate"), ("Car count", "car_count"), ("Car snapshot", None)):
        label = own_label(stored, name, "car", set())
        assert label["key"] != taken and not key_clashes(label["key"], {"car", "person"}), name
    assert own_label(stored, "Van", "car", set())["key"] == "van"
    # A label from an export with such a key is left out, as one with an object's key.
    assert import_custom([{"key": "frame", "name": "Frame", "parent": "car"}]) == []
    sound = {"sounds": [], "custom": []}
    assert own_sound(sound, "Frame")["key"] != "frame"


def test_entities_without_a_mode_are_a_counters():
    """mqtt.py fell back to a plain value: a counter without a stored mode lost total_increasing,
    and with it the Energy dashboard."""
    t = topics("meter")
    assert reading_entity({}, t)["state_class"] == "total_increasing"
    assert reading_entity({"mode": "value"}, t)["state_class"] == "measurement"


def test_one_unreadable_frame_leaves_out_one_reading_not_the_export(setup):  # noqa: F811
    """A frame cut off by a power cut (or removed meanwhile) made every export fail with a 500."""
    db, storage, sid, made, tmp_path = setup
    add(db, sid, made, [{"hour": 1, "ok": True}, {"hour": 2, "ok": True}])
    broken = storage.history_path(sid, "broken.jpg")
    broken.write_bytes(storage.history_path(sid, FRAME).read_bytes()[:100])
    from visionstate.db import Prediction

    with db.session() as s:
        row = s.query(Prediction).filter_by(sensor_id=sid).order_by(Prediction.id).first()
        assert row is not None
        row.frame = "broken.jpg"
    manifest, shared = export(db, storage, sid, tmp_path)
    assert len(manifest["readings"]) == 1 and len(shared) == 1


def _broken_zip(path, *, flag: int = 0, method: int | None = None) -> None:
    """A bundle whose manifest is marked encrypted (``flag``) or packed in a way zipfile can not read."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(bundle.MANIFEST, json.dumps({"schema": 1, "sensor": {}}))
    data = bytearray(buffer.getvalue())
    for signature, offset in ((b"PK\x01\x02", 8), (b"PK\x03\x04", 6)):  # central directory, local header
        at = data.index(signature)
        bits, packed = struct.unpack_from("<HH", data, at + offset)
        struct.pack_into("<HH", data, at + offset, bits | flag, packed if method is None else method)
    path.write_bytes(bytes(data))


@pytest.mark.parametrize("broken", [{"flag": 1}, {"method": 99}], ids=["encrypted", "unknown packing"])
def test_a_bundle_that_can_not_be_read_is_a_broken_bundle(tmp_path, broken):
    """An encrypted bundle, or one packed in a way zipfile does not know, was a server error."""
    path = tmp_path / "sensor.zip"
    _broken_zip(path, **broken)
    with pytest.raises(ValueError, match="can not be read"):
        bundle.read_manifest(path)


def test_a_bundle_with_damaged_data_is_a_broken_bundle(tmp_path):
    """Damaged packed data (a download cut short) raised zlib.error, which no import or restore
    took for a broken file: a server error."""
    from visionstate import backup

    for name, read in ((bundle.MANIFEST, bundle.read_manifest), (backup.MANIFEST, None)):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(name, json.dumps({"schema": 1, "format": 1, "sensor": {}, "pad": "x" * 500}))
        data = bytearray(buffer.getvalue())
        start = data.index(b"PK\x03\x04") + 30 + len(name)
        data[start : start + 20] = b"\xff" * 20  # the packed data, not the headers
        path = tmp_path / "broken.zip"
        path.write_bytes(bytes(data))
        with pytest.raises(ValueError, match="can not be read"):
            if read is not None:
                read(path)
            else:
                with zipfile.ZipFile(path) as archive:
                    backup.read_manifest(archive)


def test_an_own_sound_that_would_share_an_entity_gets_another_key():
    with pytest.raises(HTTPException):
        own_sound({"sounds": [], "custom": [{"key": "x", "name": "Frame"}]}, "frame")
    assert own_sound({"sounds": [], "custom": []}, "Enabled")["key"] == "enabled_2"


def test_object_entity_ids():
    assert mqtt.object_entity_ids("car") == {"car", "car_count", "car_snapshot", "car_identified"}
    assert key_clashes("car_count", {"car"}) and not key_clashes("van", {"car"})
    assert key_clashes("frame", set()) and key_clashes("frame", set(), objects=False)
    assert not key_clashes("car_count", {"car"}, objects=False)  # a sound has no count
