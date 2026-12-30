"""A reading sensor's checks against what it published before: another mode, a value confirmed in
Review during a check, the wheel lead it restores and what a turning dial sends Home Assistant."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from visionstate import readers
from visionstate.api.common import ReadingIn
from visionstate.change_limit import Watch
from visionstate.db import Prediction, ReadingWatch
from visionstate.engine.reading import forget_published
from visionstate.main import create_app
from visionstate.settings import merge_reading

from .conftest import requires_reader
from .test_dials import TWO_DIALS, StubWheels, _turning, needle_at
from .test_engine_loops import add_sensor, runtime  # noqa: F401 - the fixture
from .test_integration import wait_for
from .test_reading import DisplayCamera

READ_IN = set(ReadingIn.model_fields)


@pytest.fixture
def app_settings(tmp_path):
    from visionstate.settings import Settings

    from .conftest import MODEL_DIR

    return Settings(
        data_dir=tmp_path / "data", media_dir=tmp_path / "media", frontend_dir=tmp_path / "none",
        bundled_models_dir=MODEL_DIR,
    )  # fmt: skip


@requires_reader
def test_a_sensor_in_another_mode_does_not_judge_by_what_it_published_before(app_settings):
    """A counter made a value with a largest step went on judging by the counter's last value: every
    reading was "changed too much" until answered in Review, and after a restart again."""
    camera = DisplayCamera("00500")
    body = {"name": "Meter", "kind": "reading", "source_type": "http", "source": "x", "interval_s": 1, "debounce": 1}
    value = lambda c, sid: c.get(f"/api/v1/sensors/{sid}").json()["reading"]  # noqa: E731
    with TestClient(create_app(app_settings)) as client:
        client.app.state.runtime.grabber = camera
        sid = client.post("/api/v1/sensors", json=body).json()["id"]  # a counter
        assert wait_for(lambda: value(client, sid)["value"] == "500", timeout=60)
        camera.text = "00012"
        patched = client.patch(f"/api/v1/sensors/{sid}", json={"reading": {"mode": "value", "max_step": 5}})
        assert patched.status_code == 200
        assert wait_for(lambda: value(client, sid)["value"] == "12", timeout=60), value(client, sid)
    with TestClient(create_app(app_settings)) as client:  # and after a restart
        client.app.state.runtime.grabber = camera
        camera.text = "00014"
        assert wait_for(lambda: value(client, sid)["value"] == "14", timeout=60), value(client, sid)


def test_another_mode_starts_over_in_memory_and_in_the_database(runtime):  # noqa: F811
    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "counter", "digits": 5})
    with rt.db.session() as s:
        s.add(Prediction(sensor_id=sensor_id, state_key="reading", published_key="12.3", confidence=1.0, probs={}))
    assert rt._restore_reading(sensor_id, Watch()) == "12.3"
    with rt.db.session() as s:
        forget_published(s, sensor_id)
    assert rt._restore_reading(sensor_id, Watch()) is None
    cfg = rt.load_sensor(sensor_id)

    async def run():
        live = rt.live_state(sensor_id)
        live.reading_mode, live.reading_restored = "flow", True
        live.debouncer.published = "12.3"
        live.rate_samples.append((1.0, 12.3))
        with rt.db.session() as s:  # a check in the old mode stored its value after the change
            stored = s.get(ReadingWatch, sensor_id)
            assert stored is not None
            stored.value, stored.accepted_at = "12.3", 2e9
        await rt._start_mode(cfg)  # the first check in the new mode
        assert live.debouncer.published is None and not live.rate_samples
        assert live.reading_mode == "counter" and not live.reading_restored
        assert rt._restore_reading(sensor_id, Watch()) is None
        live.debouncer.published = "500"
        live.reading_restored = True
        await rt._start_mode(cfg)  # the same mode: kept
        assert live.debouncer.published == "500" and live.reading_restored

    asyncio.run(run())


def test_a_value_confirmed_in_review_during_a_check_stays(runtime):  # noqa: F811
    """A check that read before a value was confirmed judged by the value before it and published
    its own right after: the confirmed value was lost."""
    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "value", "display": "lcd", "digits": 4})
    cfg = rt.load_sensor(sensor_id)
    rt._send = AsyncMock()
    rt.publish_review_count = AsyncMock()
    reading = asyncio.Event()

    async def read_number(image, roi, settings, ahead=None, rest=0):
        await reading.wait()  # the user answers in Review meanwhile
        return readers.Text("1300", 0.99, {}), image

    rt.read_number = read_number

    async def run():
        live = rt.live_state(sensor_id)
        live.reading_restored = True
        live.debouncer.published = "1200"
        rt._camera_changed = AsyncMock(return_value=False)
        check = asyncio.create_task(rt._run_reading(cfg, Image.new("RGB", (32, 16))))
        await asyncio.sleep(0.05)
        await rt.anchor_reading(sensor_id, "1234", datetime.now(UTC))
        reading.set()
        await check
        assert live.debouncer.published == "1234"

    asyncio.run(run())


def test_a_check_dropped_for_a_value_confirmed_shows_no_verdict(runtime, monkeypatch):  # noqa: F811
    """Confirmed while the check encoded its picture: the check was dropped, but the page showed its
    verdict (judged by the value before) next to the value confirmed."""
    from visionstate.engine import reading as engine_reading

    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "value", "display": "lcd", "digits": 4})
    cfg = rt.load_sensor(sensor_id)
    rt._send = AsyncMock()
    rt._camera_changed = AsyncMock(return_value=False)
    live = rt.live_state(sensor_id)

    async def read_number(image, roi, settings, ahead=None, rest=0):
        return readers.Text("1300", 0.99, {}), image

    def encode(image, quality):  # the answer in Review comes meanwhile
        live.anchors += 1
        return b"jpeg"

    rt.read_number = read_number
    monkeypatch.setattr(engine_reading.imaging, "encode_jpeg", encode)

    async def run():
        live.reading_restored, live.debouncer.published = True, "1200"
        await rt._run_reading(cfg, Image.new("RGB", (32, 16)))
        assert live.reading is None and live.reading_image is None

    asyncio.run(run())


def test_a_restart_learns_the_wheel_lead_from_what_the_checks_learn_it_from(runtime):  # noqa: F811
    """After a restart the lead came from spot checks (the same standing value many times) and from
    readings marked misread too, not only the new values the running sensor learned it from."""
    rt = runtime
    reading = {"mode": "counter", "display": "counter", "counter_reader": "wheels", "digits": 3, "dials": [{"x": 0.5}]}
    sensor_id = add_sensor(rt, "reading", reading)
    settings = merge_reading(reading)
    seen = {"per_wheel": [{"top": [[0.0, 1.0]]}, {"top": [[0.0, 1.0]]}], "shift": 0.0}

    def row(text: str, top: float, **kw) -> Prediction:
        wheels = {
            "shift": 0.0,
            "per_wheel": [*seen["per_wheel"], {"top": [[top, 1.0]]}, {"needle": 5.0, "certainty": 1.0, "top": []}],
        }
        return Prediction(
            sensor_id=sensor_id, state_key="reading", published_key=text, confidence=1.0,
            probs={"text": text, "wheels": wheels}, **kw,
        )  # fmt: skip

    with rt.db.session() as s:
        s.add(row("0015", 1.5, is_change=True))  # the wheel where the value puts it: 0
        s.add(row("0025", 2.9, is_change=False))  # a spot check
        s.add(row("0035", 3.9, is_change=True, read_ok=False))  # marked misread
    assert rt._restore_wheel_leads(sensor_id, settings) == [0 - readers.default_lead()[0]]


def test_a_restart_learns_where_the_last_wheel_rests_from_rejected_readings_too(runtime):  # noqa: F811
    """Issue #105: every reading of a wheel resting too far beside its digit was unsure, so nothing
    accepted could teach it. Only what was read with the region and dials it has now counts."""
    rt = runtime
    placed = [{"x": 0.5}]
    reading = {"mode": "counter", "display": "counter", "counter_reader": "wheels", "digits": 3, "dials": placed}
    sensor_id = add_sensor(rt, "reading", reading)
    settings = merge_reading(reading)
    roi = {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.2}

    def row(needle: float, wheel: float, **other) -> Prediction:
        rows = [{"top": [[0.0, 1.0]]}, {"top": [[4.0, 1.0]]}, {"top": [[wheel, 1.0]]}]
        rows.append({"needle": needle, "certainty": 1.0, "top": []})
        probs = {"text": "0463", "roi": roi, "dials": settings["dials"], "reader": readers.wheel_reader_of(settings)}
        probs |= {"reason": "unsure", "wheels": {"shift": 0.0, "per_wheel": rows}} | other
        return Prediction(sensor_id=sensor_id, state_key="reading", confidence=0.01, probs=probs)

    with rt.db.session() as s:
        for k in range(20):
            s.add(row(3 + k / 10, 5.8))
        s.add(row(5.5, 5.3, roi=roi | {"x": 0.2}))  # the region was elsewhere
        s.add(row(5.6, 5.3, dials=[{"x": 0.7}]))
        s.add(row(5.7, 5.3, reader="wheels-v1"))
    rests = rt._restore_wheel_rests(sensor_id, roi, settings)
    assert sorted(rests) == list(range(30, 50)) and readers.wheel_rest(rests) == -2
    assert rt._restore_wheel_rests(sensor_id, None, settings) == {}


def test_a_reading_on_a_wheel_reader_that_takes_the_mean_is_sure_with_dials():
    """wheels-v1 scored a counter's wheels at one place: a last wheel still on its digit while the
    ×0.1 dial is nearly round (where the dials let it stand) made a right reading unsure."""
    picture = Image.new("RGB", (64, 32))
    wheels = StubWheels([0, 0, 2, 8])
    wheels.spec = readers.WHEEL_READERS["wheels-v1"]
    text, _ = wheels.read_counter(picture, 4, None, [needle_at(9.0)])
    assert text.text == "00289" and text.score >= 0.7


def test_a_wheel_reader_with_other_bins_fails_at_once():
    spec = readers.WHEEL_READERS["wheels-v2"]
    with pytest.raises(ValueError, match="bins"):
        type(spec)(**{**spec.__dict__, "bins": 50})


def test_a_turning_dial_does_not_send_its_needle_as_an_attribute(runtime):  # noqa: F811
    """The needle moves at every check while the dial turns: as the attribute read_text it made every
    check a new row in Home Assistant, although the flow stayed."""
    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "flow", "display": "dial"})
    cfg = rt.load_sensor(sensor_id)
    sent: list[tuple[str, object]] = []

    async def send(cfg, topic, payload, retain=False):
        sent.append((topic, payload))

    rt._send = send
    rt._send_on_change = AsyncMock()

    async def run():
        for needle in ("4.7", "5.3"):
            await rt._publish_reading(cfg, Image.new("RGB", (8, 8)), b"", readers.Text(needle, 0.9), None, None, 1.0)

    asyncio.run(run())
    attributes = [json.dumps(payload) for topic, payload in sent if topic.endswith("/attributes")]
    assert len(attributes) == 2 and attributes[0] == attributes[1] and "read_text" not in attributes[0]


def test_a_mode_changed_and_back_before_a_check_starts_over_too(runtime):  # noqa: F811
    """Value, counter, value again before a check: the database forgot the value, the next check
    saw no other mode and kept it in memory, and after a restart it was gone."""
    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "value"})
    cfg = rt.load_sensor(sensor_id)
    live = rt.live_state(sensor_id)
    live.reading_mode, live.debouncer.published, live.reading_restored = "value", "1200", True
    anchors = live.anchors
    rt.reading_mode_changed(sensor_id)
    rt.reading_mode_changed(sensor_id)
    assert live.anchors > anchors  # a check under way is dropped
    asyncio.run(rt._start_mode(cfg))
    assert live.debouncer.published is None and not live.reading_restored and live.reading_mode == "value"


def test_a_check_in_the_old_mode_stores_nothing_of_its_value(runtime):  # noqa: F811
    """A counter check under way when the sensor was made a value stored its value after the change
    forgot it: after a restart before the next check, the value sensor judged by the counter's."""
    from visionstate.db import Sensor

    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "counter"})
    with rt.db.session() as s:
        s.get(Sensor, sensor_id).reading = {"mode": "value"}
        forget_published(s, sensor_id)
    rt._count_reading(sensor_id, None, None, Watch(seen_at=3e9, accepted_at=3e9), "500", "counter")
    rt._record_reading(sensor_id, Image.new("RGB", (8, 8)), "500", 0.9, {}, True, None, "counter")
    assert rt._restore_reading(sensor_id, Watch()) is None
    rt._record_reading(sensor_id, Image.new("RGB", (8, 8)), "12", 0.9, {}, True, None, "value")
    assert rt._restore_reading(sensor_id, Watch()) == "12"


def test_a_mode_change_is_stored_for_after_a_restart(runtime):  # noqa: F811
    rt = runtime
    sensor_id = add_sensor(rt, "reading", {"mode": "counter"})
    with rt.db.session() as s:
        forget_published(s, sensor_id)
    with rt.db.session() as s:
        stored = s.get(ReadingWatch, sensor_id)
        assert stored is not None and stored.value is None and stored.accepted_at is not None


def test_a_value_of_other_decimals_does_not_settle_a_wheel_on_its_digit(runtime):  # noqa: F811
    """Dials added to a counter that published whole m³: 188 chose 187.99 over 188.99 although it
    says too little to judge by, and with nothing to judge it by the pick was published as sure."""
    rt = runtime
    sensor_id = add_sensor(rt, "reading", dict(TWO_DIALS))
    cfg = rt.load_sensor(sensor_id)
    rt._send = AsyncMock()
    rt.publish_review_count = AsyncMock()
    rt._camera_changed = AsyncMock(return_value=False)

    async def read_number(image, roi, settings, ahead=None, rest=0):
        return _turning("0018899", 8.0), image

    rt.read_number = read_number

    async def run():
        live = rt.live_state(sensor_id)
        live.reading_restored, live.debouncer.published = True, "188"
        await rt._run_reading(cfg, Image.new("RGB", (32, 16)))
        assert live.debouncer.published == "188"
        assert live.reading["text"] == "0018899" and live.reading["reason"] == "unsure"

    asyncio.run(run())


def test_the_settings_preview_reads_a_counter_as_the_sensor_does(app_settings):
    """The preview read a counter with pointer dials with the default wheel lead, not the one the
    sensor learned: it showed another value than the sensor for the same picture."""
    asked: list[object] = []
    rested: list[int] = []
    with TestClient(create_app(app_settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = DisplayCamera("00500")

        async def read_number(image, roi, reading, ahead=None, rest=0):
            asked.append(ahead)
            rested.append(rest)
            return readers.Text("0018850", 0.9, {}), image

        rt.read_number = read_number
        live = rt.live_state(99)
        live.wheel_leads.extend([1] * 60)
        live.wheel_rests.update({place: -0.2 for place in range(20, 40)})
        reading = {k: v for k, v in TWO_DIALS.items() if k in READ_IN}
        rt.load_sensor = lambda sid: SimpleNamespace(reading=merge_reading(reading), roi=None)
        rt._restore_wheel_leads = lambda sid, settings: [2] * 60  # learned with other digits
        rt._restore_wheel_rests = lambda sid, roi, settings: {}  # none kept with them
        body = {"source_type": "http", "source": "x", "reading": reading}
        assert client.post("/api/v1/preview/read", json=body | {"sensor_id": 99}).status_code == 200
        assert client.post("/api/v1/preview/read", json=body).status_code == 200
        # Other digits in the form, not saved: the lead the sensor learns again with them.
        other = body | {"sensor_id": 99, "reading": reading | {"digits": int(merge_reading(reading)["digits"]) + 1}}
        assert client.post("/api/v1/preview/read", json=other).status_code == 200
    assert asked == [readers.wheel_lead([1] * 60), None, readers.wheel_lead([2] * 60)]
    assert rested == [-2, 0, 0]
