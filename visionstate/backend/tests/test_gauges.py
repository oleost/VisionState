"""Gauges: the needle reader's long-needle path (dials.read_long_needle, docs/GAUGE_PLAN.md)."""

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from visionstate import dials
from visionstate.db import ItemStat, ItemWatch
from visionstate.main import create_app
from visionstate.mqtt import SensorDescriptor, discovery_messages, entity_options, item_key_clashes, main_entities
from visionstate.settings import GAUGE, KIND_READING, READING

from .conftest import ASSETS, MODEL_DIR, requires_reader
from .displays import GAUGE_DRAG, GAUGE_STYLES, gauge_cut, render_gauge, render_meter, render_panel
from .test_integration import wait_for


@pytest.fixture
def settings(tmp_path):
    from visionstate.settings import Settings

    return Settings(
        data_dir=tmp_path / "data",
        media_dir=tmp_path / "media",
        frontend_dir=tmp_path / "none",
        bundled_models_dir=MODEL_DIR,
    )


ANGLES = [228.0, 250.0, 291.5, 333.0, 0.0, 47.0, 90.0, 131.0]


def angle_of(needle: dials.Needle) -> float:
    assert needle.position is not None
    return needle.position * 36


def off_by(found: float, angle: float) -> float:
    return abs((found - angle + 180) % 360 - 180)


@pytest.mark.parametrize("style", ["white", "engine"])
@pytest.mark.parametrize("angle", ANGLES)
def test_a_gauge_needle_is_read_round_its_scale(style, angle):
    """A black needle with a long counterweight on a white face, and a red needle under a large hub
    cap on a black face with white print: the tip is read, never the counterweight or the print."""
    needle = dials.read_long_needle(gauge_cut(render_gauge(angle, style)))
    assert off_by(angle_of(needle), angle) < 1.5, needle.position
    assert needle.certainty > 0.5 and needle.ends == 1


@pytest.mark.parametrize("off", [(0.1, 0.0), (0.0, -0.1), (-0.08, 0.08)])
@pytest.mark.parametrize("angle", [250.0, 20.0, 120.0])
def test_a_circle_placed_beside_the_pivot_still_reads_the_needle(angle, off):
    needle = dials.read_long_needle(gauge_cut(render_gauge(angle), off))
    assert off_by(angle_of(needle), angle) < 2.0, needle.position


def test_a_tapped_colour_reads_the_needle_not_the_drag_pointer():
    """A red drag pointer left at the highest value: without a colour a long red needle is taken
    first, so the needle's own colour, tapped, is what reads the needle."""
    picture = gauge_cut(render_gauge(300.0, drag=60.0))
    assert off_by(angle_of(dials.read_long_needle(picture)), 60.0) < 2.0
    assert off_by(angle_of(dials.read_long_needle(picture, GAUGE_STYLES["white"][2])), 300.0) < 1.5
    assert off_by(angle_of(dials.read_long_needle(picture, GAUGE_DRAG)), 60.0) < 2.0


def test_a_scale_that_runs_anticlockwise():
    needle = dials.read_long_needle(gauge_cut(render_gauge(70.0, ccw=True)), ccw=True)
    assert off_by(angle_of(needle), 70.0) < 1.5


def test_a_face_without_a_needle_has_none():
    face = Image.new("RGB", (GAUGE["size"], GAUGE["size"]), GAUGE_STYLES["white"][0])
    needle = dials.read_long_needle(face)
    assert needle.position is None and needle.certainty == 0.0


@pytest.mark.parametrize(
    ("name", "radius", "angle"),
    [
        # CC0 / public domain (tests/assets/README.md); the pivot in the middle, the angle by eye.
        ("gauge_hygrometer_ussr.jpg", 190, 32.0),  # a black needle and counterweight, uneven scale
        ("gauge_hygrometer_barigo.jpg", 165, 7.0),  # a thin needle with a tail
        ("gauge_pump_mpa.jpg", 125, 227.0),  # a wide counterweight; the needle on its stop at 0
    ],
)
def test_real_gauges(name, radius, angle):
    """Real gauges the reader we have got wrong (the counterweight, print): read within a few degrees
    of where the needle points by eye."""
    photo = Image.open(ASSETS / name).convert("RGB")
    c, m = photo.width / 2, radius * READING["dial_margin"]
    needle = dials.read_long_needle(photo.crop((c - m, c - m, c + m, c + m)).resize((GAUGE["size"],) * 2))
    assert off_by(angle_of(needle), angle) < 4.0, needle.position


# --- A gauge's scale (dials.gauge_value) ------------------------------------------------------------

SCALE = {"marks": [{"angle": 225, "value": 0}, {"angle": 135, "value": 10}]}  # 270° clockwise from lower left


@pytest.mark.parametrize(
    ("angle", "value"),
    [(225, 0.0), (0, 5.0), (135, 10.0), (270, 10 / 6), (220, 0.0), (140, 10.0), (180, None), (210, None)],
)
def test_a_value_is_where_the_needle_points_between_the_marks(angle, value):
    """Between two marks in a straight line; a little beyond an end (a stop pin) that end; in the gap
    between the ends off the scale."""
    found, off = dials.gauge_value(angle, SCALE)
    assert off == (value is None)
    assert found == (None if value is None else pytest.approx(value))


def test_an_uneven_scale_and_one_that_runs_anticlockwise():
    """A hair hygrometer's scale is crowded at its ends: more marks make it right. An anticlockwise
    scale (and values going down: a vacuum gauge) reads the same way."""
    uneven = {"marks": [{"angle": 225, "value": 0}, {"angle": 0, "value": 70}, {"angle": 135, "value": 100}]}
    assert dials.gauge_value(292.5, uneven)[0] == pytest.approx(35.0)
    assert dials.gauge_value(67.5, uneven)[0] == pytest.approx(85.0)
    vacuum = {"ccw": True, "marks": [{"angle": 135, "value": 0}, {"angle": 225, "value": -1}]}
    assert dials.gauge_value(0, vacuum)[0] == pytest.approx(-0.5)
    assert dials.gauge_marks_fit(vacuum) is None and dials.gauge_span(vacuum) == 1


@pytest.mark.parametrize(
    "marks",
    [
        [{"angle": 225, "value": 0}],
        [{"angle": 225, "value": 0}, {"angle": 135, "value": 10}, {"angle": 0, "value": 5}],  # back along the scale
        [{"angle": 225, "value": 0}, {"angle": 0, "value": 10}, {"angle": 135, "value": 5}],  # values not one way
    ],
)
def test_marks_that_make_no_scale(marks):
    assert dials.gauge_marks_fit({"marks": marks}) is not None
    assert dials.gauge_value(0, {"marks": marks}) == (None, False)


def test_the_change_that_is_sent():
    assert dials.min_change(SCALE) == pytest.approx(10 * GAUGE["min_change_share"])
    assert dials.min_change({**SCALE, "min_change": 0}) == 0


def test_a_gauge_reading_off_its_scale_is_rejected_as_such():
    from visionstate import readers
    from visionstate.engine.logic import reading_verdict
    from visionstate.settings import merge_reading

    settings = merge_reading({"mode": "value", "display": "gauge", "decimals": 1, "gauge": SCALE})
    needle = dials.read_long_needle(gauge_cut(render_gauge(180.0)))
    text = readers.gauge_text(needle, settings)
    assert text.text == "" and text.details and text.details["off_scale"]
    assert reading_verdict(text, None, None, 0.3, settings) == ("off scale", False)
    assert readers.problem_key("off scale") == "off_scale"
    needle = dials.read_long_needle(gauge_cut(render_gauge(0.0)))
    assert readers.gauge_text(needle, settings).text == "5.0"
    assert readers.parse("-0.5", {**settings, "decimals": 1}) == -0.5  # a value below zero keeps its sign


# --- Gauges and items in a reading sensor (docs/READINGS_PLAN.md) ------------------------------------


class PanelCamera:
    """A camera looking at a drawn engine panel (displays.render_panel)."""

    def __init__(self, left: float, right: float):
        self.set(left, right)

    def set(self, left: float, right: float) -> None:
        image, self.roi, self.circles = render_panel(left, right)
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=92)
        self.jpeg = buf.getvalue()

    async def grab(self, source_type, source, camera=None):
        return self.jpeg

    async def close(self):
        pass


def _square(circle: dict) -> dict:
    """The box of an item round a gauge's circle (its region: the circle inside it is read)."""
    return {"x": circle["x"] - circle["r"], "y": circle["y"] - circle["r"], "w": 2 * circle["r"], "h": 2 * circle["r"]}


def _items(circles: list[dict]) -> list[dict]:
    return [
        {"key": "oil", "name": "Oil", "mode": "value", "display": "gauge", "decimals": 1, "unit": "bar", "device_class": "pressure",
         "box": _square(circles[0]), "gauge": {**SCALE, "min_change": 0}},
        {"key": "temp", "name": "Temp", "mode": "value", "display": "gauge", "decimals": 1, "unit": "°C", "device_class": "temperature",
         "box": _square(circles[1]), "gauge": SCALE},
    ]  # fmt: skip


def test_items_are_validated(settings):
    camera = PanelCamera(0.0, 90.0)
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        body = {"name": "Panel", "kind": "reading", "source_type": "http", "source": "http://fake", "roi": camera.roi}
        reading = {"mode": "value", "display": "lcd", "decimals": 1}
        items = _items(camera.circles)

        def post(**changes):
            return client.post("/api/v1/sensors", json={**body, "reading": {**reading, **changes}})

        assert post(items=[{k: v for k, v in items[0].items() if k != "box"}]).status_code == 422  # not placed
        assert post(items=[{**items[0], "mode": "time_left", "display": "lcd"}]).status_code == 422  # no time left
        assert post(items=[{**items[0], "display": "dial"}]).status_code == 422  # a turning dial gives a flow
        assert post(items=[items[0], {**items[1], "key": "oil"}]).status_code == 422  # one key twice
        assert post(items=[{**items[0], "key": "raw"}]).status_code == 422  # the sensor's own entity
        assert post(items=[items[0], {**items[1], "key": "oil_raw"}]).status_code == 422  # another item's
        no_scale = {**items[0], "gauge": {**items[0]["gauge"], "marks": [SCALE["marks"][0]]}}
        resp = post(items=[no_scale])
        assert resp.status_code == 400 and "Oil" in resp.json()["detail"]
        assert post(display="gauge").status_code == 400  # a gauge of its own without marks
        assert post(display="gauge", mode="counter", gauge=SCALE).status_code == 422
        assert post(items=items * 7).status_code == 422  # more than READING["max_items"]


def test_item_entities_in_home_assistant():
    reading = {"mode": "value", "display": "lcd", "items": _items([{"x": -2, "y": 0.5, "r": 1}] * 2)}
    reading["items"].append({"key": "water", "name": "Water", "mode": "counter", "display": "counter", "unit": "m³",
                             "box": {"x": 2, "y": 0, "w": 3, "h": 1}})  # fmt: skip
    reading["items"].append({"key": "gas", "name": "Gas", "mode": "flow", "display": "dial", "unit": "m³",
                             "box": {"x": 6, "y": 0, "w": 1, "h": 1}})  # fmt: skip
    sensor = SensorDescriptor(slug="panel", name="Panel", state_keys=[], kind=KIND_READING, reading=reading)
    configs = dict(discovery_messages("homeassistant", sensor))
    oil = configs["homeassistant/sensor/visionstate_panel/oil/config"]
    assert oil["unique_id"] == "visionstate_panel_oil" and oil["name"] == "Oil"
    assert oil["state_topic"] == "visionstate/panel/items/oil/state"
    assert oil["unit_of_measurement"] == "bar" and oil["device_class"] == "pressure" and oil["icon"] == "mdi:gauge"
    assert configs["homeassistant/sensor/visionstate_panel/temp/config"]["device_class"] == "temperature"
    # A counter item has its rate, a turning dial its flow and whether it runs, as a sensor's own reading.
    water = configs["homeassistant/sensor/visionstate_panel/water/config"]
    assert water["state_class"] == "total_increasing" and water["icon"] == "mdi:counter"
    assert "homeassistant/sensor/visionstate_panel/water_rate/config" not in configs  # off by default, as the own
    running = configs["homeassistant/binary_sensor/visionstate_panel/gas_running/config"]
    assert running["state_topic"] == "visionstate/panel/items/gas/running" and running["name"] == "Gas running"
    # Its diagnostics are off by default, as the sensor's own.
    assert "homeassistant/sensor/visionstate_panel/oil_problem/config" not in configs
    options = {o["id"]: o for o in entity_options(sensor)}
    assert options["oil"]["default"] and not options["oil_problem"]["default"] and options["oil_raw"]["object"] == "Oil"
    chosen = SensorDescriptor(**{**sensor.__dict__, "chosen": {"oil_problem": True}})
    problem = dict(discovery_messages("homeassistant", chosen))[
        "homeassistant/sensor/visionstate_panel/oil_problem/config"
    ]
    assert problem["state_topic"] == "visionstate/panel/items/oil/problem" and "off_scale" in problem["options"]
    # On the Live tab: the sensor's value, then each item's (turned off: not there).
    assert main_entities(sensor) == [
        ("visionstate_panel_state", "sensor.panel"),
        ("visionstate_panel_oil", "sensor.panel_oil"),
        ("visionstate_panel_temp", "sensor.panel_temp"),
        ("visionstate_panel_water", "sensor.panel_water"),
        ("visionstate_panel_gas", "sensor.panel_gas"),
    ]
    without = SensorDescriptor(**{**sensor.__dict__, "chosen": {"temp": False, "water": False, "gas": False}})
    assert [uid for uid, _ in main_entities(without)] == ["visionstate_panel_state", "visionstate_panel_oil"]
    rate = SensorDescriptor(**{**sensor.__dict__, "chosen": {"water_rate": True}})
    assert (
        dict(discovery_messages("homeassistant", rate))["homeassistant/sensor/visionstate_panel/water_rate/config"][
            "state_topic"
        ]
        == "visionstate/panel/items/water/rate"
    )
    assert options["gas_running"]["default"] and not options["water_rate"]["default"] and "oil_rate" not in options
    assert (
        item_key_clashes("state", set())
        and item_key_clashes("oil_raw", {"oil"})
        and not item_key_clashes("fuel", {"oil"})
    )


def test_a_gauge_of_its_own(settings):
    """A reading sensor that is one gauge: the region drawn round it, its value where the needle points
    on the scale; a needle that moved less than its min_change sends nothing new."""
    camera = PanelCamera(0.0, 90.0)
    image, _, circles = render_panel(0.0, 90.0)
    circle = circles[0]  # the white gauge, the region round it
    unit = image.height * camera.roi["h"]
    x0, y0 = camera.roi["x"] * image.width, camera.roi["y"] * image.height
    cx, cy, r = x0 + circle["x"] * unit, y0 + circle["y"] * unit, circle["r"] * unit
    roi = {
        "x": (cx - r) / image.width,
        "y": (cy - r) / image.height,
        "w": 2 * r / image.width,
        "h": 2 * r / image.height,
    }
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        reading = {"mode": "value", "display": "gauge", "decimals": 2, "unit": "bar", "gauge": SCALE}
        preview = {"source_type": "http", "source": "http://fake", "roi": roi, "reading": reading}
        read = client.post("/api/v1/preview/read", json=preview).json()
        assert read["value"] == "5.00" and abs(read["gauge_needle"]) % 360 < 2 and not read["off_scale"]
        body = {"name": "Pump", "kind": "reading", "source_type": "http", "source": "http://fake", "roi": roi}
        resp = client.post("/api/v1/sensors", json={**body, "reading": reading, "interval_s": 1})
        assert resp.status_code == 201, resp.text
        sid = resp.json()["id"]
        view = lambda: client.get(f"/api/v1/sensors/{sid}").json()["reading"]  # noqa: E731
        assert wait_for(lambda: view()["value"] == "5.00", timeout=20), view()["last"]
        camera.set(1.0, 90.0)  # 1° on: 0.04 bar, under the 0.1 bar min_change
        assert wait_for(lambda: (view()["last"] or {}).get("value") not in (None, "5.00"), timeout=20)
        assert view()["value"] == "5.00"
        camera.set(30.0, 90.0)
        # 30° on: 6.11 bar; a drawn needle reads within a degree or two (0.07 bar).
        assert wait_for(lambda: abs(float(view()["value"]) - 6.11) < 0.1, timeout=20), view()["last"]
        rows = client.get(f"/api/v1/history?sensor={sid}").json()["items"]
        assert rows[0]["probs"]["gauge"]["marks"] == SCALE["marks"]
        region = Image.open(io.BytesIO(client.get(f"/api/v1/history/{rows[0]['id']}/image?size=region").content))
        assert region.size == (GAUGE["size"] * 2,) * 2


@requires_reader
def test_a_panel_with_items(settings):
    """An engine panel: its hour meter read as the sensor's own reading, its two gauges as items with
    their own value, entities, history, Review and removal."""
    camera = PanelCamera(0.0, 90.0)
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = camera
        sent: dict[str, object] = {}

        async def publish(topic, payload, retain=False):
            sent[topic] = payload

        rt.mqtt.publish = publish
        reading = {"mode": "value", "display": "lcd", "decimals": 1, "unit": "h", "items": _items(camera.circles)}
        preview = {"source_type": "http", "source": "http://fake", "roi": camera.roi, "reading": reading}
        read = client.post("/api/v1/preview/read", json=preview).json()
        assert read["value"] == "1234.5"
        assert [i["key"] for i in read["items"]] == ["oil", "temp"]
        assert [float(i["value"]) for i in read["items"]] == pytest.approx([5.0, 8.33], abs=0.1)
        body = {"name": "Panel", "kind": "reading", "source_type": "http", "source": "http://fake", "roi": camera.roi}
        chosen = {"oil_problem": True}
        resp = client.post("/api/v1/sensors", json={**body, "reading": reading, "interval_s": 1, "ha_entities": chosen})
        assert resp.status_code == 201, resp.text
        sid = resp.json()["id"]
        view = lambda: client.get(f"/api/v1/sensors/{sid}").json()["reading"]  # noqa: E731
        assert wait_for(lambda: view()["item_states"].get("temp", {}).get("value"), timeout=30), view()
        assert float(view()["item_states"]["temp"]["value"]) == pytest.approx(8.33, abs=0.1)
        oil_value = view()["item_states"]["oil"]["value"]
        assert view()["value"] == "1234.5" and float(oil_value) == pytest.approx(5.0, abs=0.1)
        assert wait_for(lambda: sent.get("visionstate/panel/items/oil/state") == oil_value, timeout=10)
        assert sent["visionstate/panel/state"] == "1234.5" and sent["visionstate/panel/items/oil/problem"] == "ok"
        # What the reader saw of each item, for the Live tab; none for an item that is not there.
        image = client.get(f"/api/v1/sensors/{sid}/reading/items/oil/image")
        assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
        assert client.get(f"/api/v1/sensors/{sid}/reading/items/nothing/image").status_code == 404
        history = client.get(f"/api/v1/history?sensor={sid}").json()["items"]
        oil = next(row for row in history if row["state_key"] == "oil")
        # Read in its own region (its box in the picture), straightened: what the history's pictures cut.
        assert oil["probs"]["item_name"] == "Oil" and oil["probs"]["straighten"]
        assert oil["probs"]["roi"]["w"] < camera.roi["w"] / 2  # its box: a square in the panel's region
        region = Image.open(io.BytesIO(client.get(f"/api/v1/history/{oil['id']}/image?size=region").content))
        assert region.size == (GAUGE["size"] * 2,) * 2

        # The oil gauge's needle in the gap between the ends of its scale: rejected, to Review, the value stays.
        camera.set(180.0, 90.0)
        assert wait_for(lambda: sent.get("visionstate/panel/items/oil/problem") == "off_scale", timeout=20)
        assert view()["item_states"]["oil"]["value"] == oil_value and view()["value"] == "1234.5"
        queue = client.get("/api/v1/review").json()["items"]
        asked = next(row for row in queue if row["state_key"] == "oil")
        assert asked["probs"]["reason"] == "off scale"
        # Confirmed as 4.2 in Review: the item's value, not the sensor's.
        answer = client.post(f"/api/v1/review/{asked['id']}", json={"action": "misread", "value": "4.2"})
        assert answer.status_code == 200, answer.text
        assert wait_for(lambda: sent.get("visionstate/panel/items/oil/state") == "4.2", timeout=10)
        assert view()["value"] == "1234.5"

        # An item removed: its entities go from Home Assistant.
        kept = {**reading, "items": reading["items"][:1]}
        assert client.patch(f"/api/v1/sensors/{sid}", json={"reading": kept}).status_code == 200
        assert wait_for(lambda: sent.get("homeassistant/sensor/visionstate_panel/temp/config") == "", timeout=10)
        assert sent.get("visionstate/panel/items/temp/state") == ""
        assert sent.get("homeassistant/sensor/visionstate_panel/oil/config") not in (None, "")


@requires_reader
def test_a_counter_as_an_item(settings):
    """A counter with pointer dials read as an item (its box: the counter's window, its dials placed in its
    own plane) goes the way of a sensor's own counter: its value with the dials' decimals, its own limit
    (a whole m³ more in a second is rejected for it alone), rate, Quality, advice and export."""

    class Camera:
        jpeg = b""

        def show(self, value: float) -> None:
            buf = io.BytesIO()
            render_meter(value)[0].save(buf, format="JPEG", quality=92)
            self.jpeg = buf.getvalue()

        async def grab(self, source_type, source, camera=None):
            return self.jpeg

        async def close(self):
            pass

    image, roi, placed = render_meter(187.79)
    width = roi["w"] * image.width / (roi["h"] * image.height)  # the window in units of its height
    counter = {"mode": "counter", "display": "counter", "digits": 5, "decimals": 0, "dials": placed}
    counter |= {"change_limit": "fixed", "max_rate": 1000, "unit": "m³", "device_class": "water"}
    # The sensor's own reading is the counter; its item the same window, read in its own region.
    item = {**counter, "key": "copy", "name": "Copy", "box": {"x": 0, "y": 0, "w": round(width, 4), "h": 1}}
    camera = Camera()
    camera.show(187.79)
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = camera
        sent: dict[str, object] = {}

        async def publish(topic, payload, retain=False):
            sent[topic] = payload

        rt.mqtt.publish = publish
        reading = {**counter, "items": [item]}
        preview = {"source_type": "http", "source": "http://fake", "roi": roi, "reading": reading}
        read = client.post("/api/v1/preview/read", json=preview).json()
        assert read["items"][0]["value"] == read["value"] == "187.7900", read["items"][0]
        assert read["items"][0]["face"] and len(read["items"][0]["dials"]) == 4  # where its dials are placed
        body = {"name": "Water", "kind": "reading", "source_type": "http", "source": "http://fake", "roi": roi}
        resp = client.post("/api/v1/sensors", json=body | {"interval_s": 1, "debounce": 1, "reading": reading})
        assert resp.status_code == 201, resp.text
        sid = resp.json()["id"]
        view = lambda: client.get(f"/api/v1/sensors/{sid}").json()["reading"]  # noqa: E731
        copy = lambda: view()["item_states"].get("copy", {})  # noqa: E731
        assert wait_for(lambda: copy().get("value") == "187.7900", timeout=20), copy()
        camera.show(187.81)
        assert wait_for(lambda: copy().get("value") == "187.8100", timeout=20), copy()
        assert len(rt.live_state(sid).items["copy"].rate_samples) >= 2  # its rate: sent once 30 s apart
        # A whole m³ more at once: over the item's own limit, rejected and held; Review moves it on.
        camera.show(188.81)
        assert wait_for(lambda: (copy().get("last") or {}).get("reason") == "changed too much", timeout=20), copy()
        assert copy()["value"] == "187.8100"
        live = rt.live_state(sid).items["copy"]
        assert live.watch.held
        quality = client.get(f"/api/v1/sensors/{sid}/reading-quality?item=copy").json()
        assert quality["periods"][0]["reads"] > 0 and quality["periods"][0]["by_reason"].get("changed too much")
        asked = next(r for r in quality["items"] if r["probs"].get("reason") == "changed too much")
        assert client.post(f"/api/v1/review/{asked['id']}", json={"action": "read_ok"}).status_code == 200
        assert wait_for(lambda: copy().get("value") == "188.8100", timeout=20), copy()
        assert client.get(f"/api/v1/sensors/{sid}/reading-quality?item=nothing").status_code == 404
        advice = {a["key"] for a in client.get(f"/api/v1/sensors/{sid}/advice").json()["items"]}
        assert advice == {"threshold", "item:copy"}
        applied = client.post(f"/api/v1/sensors/{sid}/advice/item:copy", json={"threshold": 0.5})
        assert applied.status_code == 200 and view()["items"][0]["threshold"] == 0.5
        export = client.get(f"/api/v1/sensors/{sid}/reading-export?item=copy")
        assert export.status_code == 200 and "water-copy" in export.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
            readings = json.loads(archive.read("readings.json"))
        assert readings["settings"]["dials"] == placed and readings["readings"][0]["straightened"]

        # Made a value: it starts over (nothing to judge the new readings by), the sensor's own goes on.
        own = view()["value"]
        changed = {**reading, "items": [{**item, "mode": "value", "display": "lcd", "dials": [], "threshold": 0.5}]}
        assert client.patch(f"/api/v1/sensors/{sid}", json={"reading": changed}).status_code == 200
        assert wait_for(lambda: rt.live_state(sid).items["copy"].reading_mode == "value", timeout=20)
        assert view()["value"] == own
        # Removed: its days and limit go, so a new item with its key starts over.
        assert client.patch(f"/api/v1/sensors/{sid}", json={"reading": counter}).status_code == 200
        with rt.db.session() as s:
            assert not s.scalars(select(ItemStat).where(ItemStat.sensor_id == sid)).all()
            assert not s.scalars(select(ItemWatch).where(ItemWatch.sensor_id == sid)).all()


@requires_reader
def test_a_dial_both_a_digit_of_its_counter_and_a_flow_of_its_own(settings):
    """The ×0.1 dial of a water meter is a digit of its counter (``dials``: one value with the wheels)
    and may also be a turning dial item (its own entity: a flow, never added to the counter's value),
    read from the same picture."""

    class Camera:
        jpeg = b""

        def show(self, value: float) -> None:
            buf = io.BytesIO()
            render_meter(value)[0].save(buf, format="JPEG", quality=92)
            self.jpeg = buf.getvalue()

        async def grab(self, source_type, source, camera=None):
            return self.jpeg

        async def close(self):
            pass

    _, roi, placed = render_meter(187.79)
    first = placed[0]  # the ×0.1 dial: a tenth of a m³ a number, a whole m³ a turn
    sweep = {"key": "flow", "name": "Flow", "mode": "flow", "display": "dial", "unit": "m³", "per_turn": 1}
    sweep["box"] = {
        "x": first["x"] - first["r"],
        "y": first["y"] - first["r"],
        "w": 2 * first["r"],
        "h": 2 * first["r"],
    }
    reading = {"mode": "counter", "display": "counter", "digits": 5, "decimals": 0, "dials": placed, "items": [sweep]}
    reading |= {"change_limit": "fixed", "max_rate": 1000}
    camera = Camera()
    camera.show(187.79)
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = camera
        sent: dict[str, object] = {}

        async def publish(topic, payload, retain=False):
            sent[topic] = payload

        rt.mqtt.publish = publish
        read = client.post(
            "/api/v1/preview/read",
            json={"source_type": "http", "source": "http://fake", "roi": roi, "reading": reading},
        ).json()
        assert read["value"] == "187.7900" and read["items"][0]["needle"] == pytest.approx(7.9, abs=0.2)
        body = {"name": "Water", "kind": "reading", "source_type": "http", "source": "http://fake", "roi": roi}
        resp = client.post("/api/v1/sensors", json=body | {"interval_s": 1, "debounce": 1, "reading": reading})
        assert resp.status_code == 201, resp.text
        sid = resp.json()["id"]
        view = lambda: client.get(f"/api/v1/sensors/{sid}").json()["reading"]  # noqa: E731
        flow = lambda: float(view()["item_states"].get("flow", {}).get("value") or 0)  # noqa: E731
        at = lambda: (view()["item_states"].get("flow", {}).get("last") or {}).get("at")  # noqa: E731
        # The meter runs: 0.02 m³ a check, the ×0.1 dial a fifth of a number on.
        value = 187.79
        for _ in range(40):
            seen = at()
            value = round(value + 0.02, 2)
            camera.show(value)
            wait_for(lambda seen=seen: at() != seen, timeout=10)
            if flow() > 0:
                break
        assert flow() > 0, view()["item_states"]
        assert sent["visionstate/water/items/flow/running"] == "ON"
        # The counter goes on with its own value, the dial as its first decimal; the flow is not in it.
        assert wait_for(lambda: abs(float(view()["value"] or 0) - value) < 0.03, timeout=20), (view()["value"], value)
        assert float(view()["value"]) < 188
