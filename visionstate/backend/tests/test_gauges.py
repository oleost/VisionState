"""Gauges: the needle reader's long-needle path (dials.read_long_needle, docs/GAUGE_PLAN.md)."""

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from visionstate import dials
from visionstate.main import create_app
from visionstate.settings import GAUGE, READING

from .conftest import ASSETS, MODEL_DIR, requires_reader
from .displays import GAUGE_DRAG, GAUGE_STYLES, gauge_cut, render_gauge, render_panel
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


def test_only_a_gauge_reads_below_zero():
    from visionstate import readers
    from visionstate.settings import merge_reading

    gauge = merge_reading({"mode": "value", "display": "gauge", "decimals": 1})
    led = merge_reading({"mode": "value", "display": "led", "decimals": 0})
    assert readers.parse("-0.5", gauge) == -0.5  # a vacuum gauge
    assert readers.parse("-235", led) == 235  # a lit border read as a minus sign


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


# --- Gauges as reading sensors, and an engine panel as several sensors on one camera ----------------------


class PanelCamera:
    """A camera looking at a drawn engine panel (displays.render_panel); counts the pictures it was asked for."""

    def __init__(self, left: float, right: float):
        self.grabs = 0
        self.set(left, right)

    def set(self, left: float, right: float) -> None:
        self.image, self.roi, self.circles = render_panel(left, right)
        buf = io.BytesIO()
        self.image.save(buf, format="JPEG", quality=92)
        self.jpeg = buf.getvalue()

    def gauge_roi(self, n: int) -> dict:
        """A region drawn round the panel's gauge ``n`` (its circles are in units of the display region's height)."""
        circle, image, roi = self.circles[n], self.image, self.roi
        unit = image.height * roi["h"]
        x0, y0 = roi["x"] * image.width, roi["y"] * image.height
        cx, cy, r = x0 + circle["x"] * unit, y0 + circle["y"] * unit, circle["r"] * unit
        return {
            "x": (cx - r) / image.width,
            "y": (cy - r) / image.height,
            "w": 2 * r / image.width,
            "h": 2 * r / image.height,
        }

    async def grab(self, source_type, source, camera=None):
        self.grabs += 1
        return self.jpeg

    async def close(self):
        pass


def test_a_gauge_sensor_is_validated(settings):
    camera = PanelCamera(0.0, 90.0)
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        body = {
            "name": "Pump",
            "kind": "reading",
            "source_type": "http",
            "source": "http://fake",
            "roi": camera.gauge_roi(0),
        }

        def post(**reading):
            return client.post("/api/v1/sensors", json={**body, "reading": {"mode": "value", **reading}})

        assert post(display="gauge").status_code == 400  # no marks: no scale
        one_mark = {"marks": SCALE["marks"][:1]}
        assert post(display="gauge", gauge=one_mark).status_code == 400
        assert post(display="gauge", mode="counter", gauge=SCALE).status_code == 422  # a gauge gives a value
        made = post(display="gauge", gauge=SCALE)
        assert made.status_code == 201 and made.json()["threshold"] == GAUGE["threshold"]  # its own default
        assert post(display="lcd").json()["threshold"] != GAUGE["threshold"]


def test_a_gauge_of_its_own(settings):
    """A reading sensor that is one gauge: the region drawn round it, its value where the needle points
    on the scale; a needle that moved less than its min_change sends nothing new to Home Assistant."""
    camera = PanelCamera(0.0, 90.0)
    roi = camera.gauge_roi(0)  # the white gauge
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = camera
        sent: list[str] = []

        async def publish(topic, payload, retain=False):
            sent.append(topic)

        rt.mqtt.publish = publish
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
        assert wait_for(lambda: "visionstate/pump/attributes" in sent, timeout=10)
        sent.clear()
        camera.set(1.0, 90.0)  # 1° on: 0.04 bar, under the 0.1 bar min_change
        assert wait_for(lambda: (view()["last"] or {}).get("value") not in (None, "5.00"), timeout=20)
        assert view()["value"] == "5.00"
        # Nothing that would be a new row in Home Assistant: no read text in the attributes, no pictures.
        quiet = {"visionstate/pump/attributes", "visionstate/pump/image", "visionstate/pump/reader_image"}
        assert not quiet & set(sent), sent
        camera.set(30.0, 90.0)
        # 30° on: 6.11 bar; a drawn needle reads within a degree or two (0.07 bar).
        assert wait_for(lambda: abs(float(view()["value"]) - 6.11) < 0.1, timeout=20), view()["last"]
        rows = client.get(f"/api/v1/history?sensor={sid}").json()["items"]
        assert rows[0]["probs"]["gauge"]["marks"] == SCALE["marks"]
        region = Image.open(io.BytesIO(client.get(f"/api/v1/history/{rows[0]['id']}/image?size=region").content))
        assert region.size == (GAUGE["size"] * 2,) * 2


@requires_reader
def test_an_engine_panel_as_three_sensors_on_one_camera(settings):
    """An engine panel is a sensor per thing read: its hour meter and its two gauges, each with its own
    region. Checked at the same moments, they share one picture from the camera (shared_frames.py)."""
    camera = PanelCamera(0.0, 90.0)
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = camera
        common = {"kind": "reading", "source_type": "http", "source": "http://fake", "interval_s": 2, "debounce": 1}
        gauge = {"mode": "value", "display": "gauge", "decimals": 1, "unit": "bar", "gauge": SCALE}
        sensors = {
            "Hours": {"roi": camera.roi, "reading": {"mode": "value", "display": "lcd", "decimals": 1, "unit": "h"}},
            "Oil": {"roi": camera.gauge_roi(0), "reading": gauge},
            "Coolant": {"roi": camera.gauge_roi(1), "reading": gauge},
        }
        ids = {}
        for name, own in sensors.items():
            resp = client.post("/api/v1/sensors", json={**common, "name": name, **own})
            assert resp.status_code == 201, resp.text
            ids[name] = resp.json()["id"]
        value = lambda name: client.get(f"/api/v1/sensors/{ids[name]}").json()["reading"]["value"]  # noqa: E731
        assert wait_for(lambda: all(value(n) for n in ids), timeout=30), {n: value(n) for n in ids}
        assert value("Hours") == "1234.5"
        assert float(value("Oil")) == pytest.approx(5.0, abs=0.1) and float(value("Coolant")) == pytest.approx(
            8.3, abs=0.1
        )
        # From now on: every check of the three, and the pictures the camera was asked for.
        checks = 0
        run_once = rt.run_once

        async def counted(*args, **kwargs):
            nonlocal checks
            checks += 1
            return await run_once(*args, **kwargs)

        rt.run_once = counted
        grabs = camera.grabs
        assert wait_for(lambda: checks >= 12, timeout=30)
        assert camera.grabs - grabs <= checks / 2, (camera.grabs - grabs, checks)  # mostly one picture for three
