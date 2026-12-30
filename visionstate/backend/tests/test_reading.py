"""Reading sensors: parsing, plausibility, decoding, the reader on drawn displays, and the API."""

import dataclasses
import io
import json
import math
import shutil
import sqlite3
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pydantic import ValidationError
from sqlalchemy import select

from visionstate import imaging, readers
from visionstate.api.common import ReadingIn
from visionstate.db import Database, Prediction, Sensor, keep_change_step, keep_text_reader, keep_wheel_reader
from visionstate.main import create_app
from visionstate.mqtt import SensorDescriptor, discovery_messages
from visionstate.readers import counter_line, decode, format_value, implausible, parse, wrong_digit_count
from visionstate.settings import COUNTER_LIMIT, KIND_READING, READING, VERSION, merge_reading

from .conftest import ASSETS, MODEL_DIR, requires_reader
from .displays import counter_box, counter_positions, render, render_counter, turned
from .test_integration import wait_for


def cfg(**values) -> dict:
    return merge_reading(values)


# --- interpretation ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "settings", "expected"),
    [
        ("74590", cfg(), 74590),
        ("0123456.7", cfg(decimals=1), 123456.7),
        ("1.6.89", cfg(mode="value", decimals=3), 1.689),  # stray dot ignored: decimals decide
        ("1,799", cfg(mode="value", decimals=3), 1.799),
        ("2:38", cfg(mode="time_left"), 158),
        ("0:07", cfg(mode="time_left"), 7),
        ("45", cfg(mode="time_left"), 45),
        ("2:75", cfg(mode="time_left"), None),  # not a time
        ("", cfg(), None),
        (".:", cfg(), None),
    ],
)
def test_parse(text, settings, expected):
    assert parse(text, settings) == expected


def test_implausible_readings():
    counter = cfg(mode="counter", max_step=10)  # a counter's limit is change_limit's, not max_step
    assert implausible(100, None, counter, 10) is None  # nothing to compare with yet
    assert implausible(99, 100, counter, 10) == "went down"
    assert implausible(111, 100, counter, 10) == "changed too much"
    assert implausible(105, 100, counter, 10) is None
    assert implausible(1000, 100, counter) is None  # no limit
    value = cfg(mode="value")
    assert implausible(1.2, 1.9, value) is None  # values may go down, no step limit set
    assert implausible(1.2, 1.9, cfg(mode="value", max_step=0.5)) == "changed too much"


def test_counter_digit_count():
    counter = cfg(display="counter", digits=7)
    assert not wrong_digit_count("0089932", counter)
    assert wrong_digit_count("089932", counter)  # a wheel was missed
    assert wrong_digit_count("00899321", counter)  # a divider read as a digit
    assert not wrong_digit_count("12", cfg(digits=7))  # other displays may show any number of digits


def test_individual_wheel_crop_changes_only_its_model_inputs_and_preview():
    reader = readers.WheelReader.__new__(readers.WheelReader)
    reader.spec = readers.WHEEL_READERS["wheels-v2"]
    rng = np.random.default_rng(42)
    frame = Image.fromarray(rng.integers(0, 256, size=(100, 190, 3), dtype=np.uint8))
    region = (9, 5, 171, 95)
    coords = (0.62, 0.14, 0.84, 0.89)
    settings = ReadingIn(digits=6, wheel_boxes={"4": coords})
    wheel_boxes = ReadingIn.model_validate_json(settings.model_dump_json()).wheel_boxes
    default, default_context = reader.inputs(frame, 6, region)
    cells, context = reader.inputs(frame, 6, region, wheel_boxes)
    kept = [0, 1, 2, 3, 5]
    np.testing.assert_array_equal(cells[kept], default[kept])
    np.testing.assert_array_equal(context[kept], default_context[kept])
    crop = readers.wheel_box_pixels(region, coords)
    np.testing.assert_array_equal(cells[4], readers.wheel_cells(frame.crop(crop), 1, 32, 48)[0])
    np.testing.assert_array_equal(context[4], readers.wheel_context_cells(frame, crop, 1, 64, 48, 0.5)[0])
    preview = reader.cells_image(frame, 6, region, wheel_boxes=wheel_boxes)
    left = 2 * 4 * (32 + 2)
    np.testing.assert_array_equal(np.asarray(preview)[::2, left : left + 64 : 2, 0], (cells[4] * 255).astype(np.uint8))


@pytest.mark.parametrize("boxes", [{"6": (0, 0, 1, 1)}, {"4": (0.8, 0, 0.7, 1)}, {"4": (0, -0.1, 1, 1)}])
def test_invalid_individual_wheel_crops_are_rejected(boxes):
    with pytest.raises(ValidationError, match="valid wheel index and ordered edges"):
        ReadingIn(digits=6, wheel_boxes=boxes)


def test_counter_line_keeps_the_middle_of_every_cell():
    # Seven cells of 20 px: white wheels with a black divider between them.
    image = Image.new("RGB", (140, 30), "black")
    for i in range(7):
        image.paste(Image.new("RGB", (14, 30), "white"), (i * 20 + 3, 0))
    line = counter_line(image, 7)
    assert line.size == (7 * 14, 30)
    assert np.asarray(line).min() == 255  # no divider left


def test_counter_positions_follow_the_wheel_rule():
    assert counter_positions(89932, 7) == [0, 0, 8, 9, 9, 3, 2]
    # While the last wheel goes 9 -> 0 the wheel to its left turns with it, and so on up the row.
    assert counter_positions(89999.5, 7) == pytest.approx([0, 0, 8.5, 9.5, 9.5, 9.5, 9.5])


def test_format_value():
    assert format_value(1.5, cfg(decimals=3)) == "1.500"
    assert format_value(158.0, cfg(mode="time_left")) == "158"
    assert format_value(None, cfg()) is None


def test_ctc_decode_merges_repeats_and_drops_blanks():
    chars = ["", "1", "2"]
    steps = [0, 1, 1, 0, 1, 2, 2, 0]  # "1", blank, "1", "2" -> "112"
    probs = np.full((len(steps), 3), 0.05)
    for i, c in enumerate(steps):
        probs[i, c] = 0.9
    text = decode(probs, chars)
    assert text.text == "112" and text.score == pytest.approx(0.9)


def test_segments_handles_flat_and_large_images():
    # One brightness level (no threshold exists) and a large image (integer overflow before).
    assert readers.segments(Image.new("RGB", (40, 20), (255, 0, 0)), light_digits=True).size == (40, 20)
    big = render("88", "led", digit_height=600)
    mask = np.asarray(readers.segments(big, light_digits=True).convert("L"))
    assert 0.05 < (mask < 128).mean() < 0.6  # the lit segments, not the whole panel


# --- Home Assistant discovery ------------------------------------------------------------------------


def test_discovery_for_reading_sensor():
    def entity(reading):
        sensor = SensorDescriptor("meter", "Meter", [], KIND_READING, [], merge_reading(reading))
        return dict(discovery_messages("homeassistant", sensor))["homeassistant/sensor/visionstate_meter/state/config"]

    counter = entity({"mode": "counter", "unit": "kWh", "device_class": "energy", "decimals": 1})
    assert counter["state_class"] == "total_increasing" and counter["unit_of_measurement"] == "kWh"
    assert counter["device_class"] == "energy" and counter["suggested_display_precision"] == 1
    timer = entity({"mode": "time_left"})
    assert (timer["device_class"], timer["unit_of_measurement"], timer["state_class"]) == (
        "duration",
        "min",
        "measurement",
    )
    price = entity({"mode": "value", "device_class": "monetary", "unit": "NOK"})
    assert "state_class" not in price  # Home Assistant rejects measurement for money


def test_discovery_writes_the_unit_as_home_assistant_takes_it():
    """Home Assistant refuses a unit its device class does not take ("m3" for water): the entity
    would be missing. Clear spellings are corrected, otherwise the device class is left out."""

    def configs(reading):
        sensor = SensorDescriptor("meter", "Meter", [], KIND_READING, [], merge_reading(reading), chosen=None)
        return {topic.split("/")[-2]: payload for topic, payload in discovery_messages("homeassistant", sensor)}

    water = configs({"mode": "counter", "unit": "m3", "device_class": "water"})
    assert (water["state"]["unit_of_measurement"], water["state"]["device_class"]) == ("m³", "water")
    assert (water["rate"]["unit_of_measurement"], water["rate"]["device_class"]) == ("m³/h", "volume_flow_rate")
    energy = configs({"mode": "counter", "unit": " kwh ", "device_class": "energy"})["state"]
    assert (energy["unit_of_measurement"], energy["device_class"]) == ("kWh", "energy")
    # The case that says nothing is corrected: 0.17.0b1 left out the device class of every unit
    # starting with m or M, so "mcf" gas fell out of the Energy dashboard.
    for unit, device_class, sent in (
        ("mcf", "gas", "MCF"),
        ("Mcf", "water", "MCF"),
        ("M3", "water", "m³"),
        ("ml", "volume", "mL"),
        ("MMHG", "pressure", "mmHg"),
        ("MBAR", "pressure", ""),
    ):
        state = configs({"mode": "counter", "unit": unit, "device_class": device_class})["state"]
        assert (state["unit_of_measurement"], state.get("device_class")) == (
            (sent, device_class) if sent else (unit, None)
        ), unit
    # "mwh" could be MWh or mWh, "MPa" and "mpa" are no millipascal (mPa), "Mbar" is megabar, "ML"
    # megalitre, "dm³" is no water unit: sent without the device class.
    for unit, device_class in (
        ("mwh", "energy"),
        ("MPa", "pressure"),
        ("mpa", "pressure"),
        ("Mbar", "pressure"),
        ("ML", "volume"),
        ("mv", "voltage"),
        ("dm³", "water"),
    ):
        state = configs({"mode": "counter", "unit": unit, "device_class": device_class})["state"]
        assert state["unit_of_measurement"] == unit and "device_class" not in state
        assert state["state_class"] == "total_increasing"
    # Left alone: what Home Assistant already takes, so no entity changes its unit.
    plain = configs({"mode": "counter", "unit": "m3"})
    assert plain["state"]["unit_of_measurement"] == "m3" and plain["rate"]["unit_of_measurement"] == "m3/h"
    assert configs({"mode": "value", "unit": "kr", "device_class": "monetary"})["state"]["unit_of_measurement"] == "kr"
    no_unit = configs({"mode": "counter", "device_class": "water"})["state"]
    assert no_unit["device_class"] == "water" and "unit_of_measurement" not in no_unit


def test_diagnostic_entities_of_reading_sensors():
    """Raw reading, problem, accepted share for every reading sensor; a rate for counters only.

    There when chosen on the sensor's Home Assistant tab (here: everything from before the tab),
    and the rate in the unit Home Assistant expects.
    """

    def configs(reading):
        sensor = SensorDescriptor("meter", "Meter", [], KIND_READING, [], merge_reading(reading), chosen=None)
        return {topic.split("/")[-2]: payload for topic, payload in discovery_messages("homeassistant", sensor)}

    counter = configs({"mode": "counter", "unit": "m³", "device_class": "water"})
    for key in ("raw", "problem", "accepted", "rate", "reader_image"):
        assert "enabled_by_default" not in counter[key], key
    assert counter["reader_image"]["image_topic"] == "visionstate/meter/reader_image"
    assert counter["reader_image"]["entity_category"] == "diagnostic"
    assert counter["problem"]["options"][0] == "ok" and counter["problem"]["device_class"] == "enum"
    assert counter["accepted"]["unit_of_measurement"] == "%"
    assert (counter["rate"]["unit_of_measurement"], counter["rate"]["device_class"]) == ("m³/h", "volume_flow_rate")
    assert "entity_category" not in counter["rate"]  # a measurement for automations, not a diagnostic
    # Decimals down to the smallest rise over the window (0.001 m³ in 15 min = 0.004 m³/h), so
    # Home Assistant does not show a slow flow as 0.
    assert counter["rate"]["suggested_display_precision"] == 0
    precise = configs({"mode": "counter", "unit": "m³", "decimals": 3, "rate_window_min": 15})["rate"]
    assert precise["suggested_display_precision"] == 3
    litres = configs({"mode": "counter", "unit": "L", "decimals": 0, "rate_window_min": 15})["rate"]
    assert litres["suggested_display_precision"] == 2  # 1 L in 15 min = 0.067 L/min
    kwh = configs({"mode": "counter", "unit": "kWh"})["rate"]
    assert (kwh["unit_of_measurement"], kwh["device_class"]) == ("kW", "power")
    assert configs({"mode": "counter", "unit": "L"})["rate"]["unit_of_measurement"] == "L/min"
    gallons = configs({"mode": "counter", "unit": "gal"})["rate"]
    assert (gallons["unit_of_measurement"], gallons["device_class"]) == ("gal/min", "volume_flow_rate")
    # Home Assistant takes no ft³/h: cubic feet go per minute, CCF (100 ft³) too.
    ccf = configs({"mode": "counter", "unit": "CCF", "device_class": "gas"})["rate"]
    assert (ccf["unit_of_measurement"], ccf["device_class"]) == ("ft³/min", "volume_flow_rate")
    kilos = configs({"mode": "counter", "unit": "kg"})["rate"]
    assert kilos["unit_of_measurement"] == "kg/h" and "device_class" not in kilos
    for mode in ("value", "time_left"):
        assert "rate" not in configs({"mode": mode}) and "problem" in configs({"mode": mode})


def test_settling_last_wheel_and_right_values():
    counter = merge_reading({"mode": "counter", "decimals": 3})
    # One step of the last digit below the value: the last wheel turning, not a rejection.
    assert readers.settling(629.078, 629.079, counter)
    assert not readers.settling(629.077, 629.079, counter)  # two steps: a real "went down"
    assert not readers.settling(629.079, 629.079, counter) and not readers.settling(629.08, 629.079, counter)
    assert readers.settling(12344, 12345, merge_reading({"mode": "counter", "decimals": 0}))
    assert not readers.settling(5.5, 5.6, merge_reading({"mode": "value", "decimals": 1}))
    assert not readers.settling(None, 5.6, counter) and not readers.settling(5.5, None, counter)

    # The right value someone types: as written with a point or comma, digits as the meter shows them.
    assert readers.right_value("0629558", counter) == pytest.approx(629.558)
    assert readers.right_value("629558", counter) == pytest.approx(629.558)
    assert readers.right_value(" 629.558 ", counter) == pytest.approx(629.558)
    assert readers.right_value("629,558", counter) == pytest.approx(629.558)
    assert readers.right_value("12", merge_reading({"mode": "value", "decimals": 0})) == 12
    assert readers.right_value("abc", counter) is None and readers.right_value("1.2.3", counter) is None
    timer = merge_reading({"mode": "time_left"})
    assert readers.right_value("1:25", timer) == 85 and readers.right_value("85", timer) == 85
    assert readers.right_value("1:75", timer) is None and readers.right_value("1.5", timer) is None


def test_problem_accepted_share_and_rate():
    from collections import deque

    assert readers.problem_key(None) == "ok" and readers.problem_key("went down") == "went_down"
    reads = deque([(0, True), (100, False), (200, True), (300, True)])
    assert readers.accepted_share(reads, 300, 1000) == 75.0
    assert readers.accepted_share(reads, 1150, 1000) == 100.0 and len(reads) == 2  # the old ones dropped
    assert readers.accepted_share(deque(), 0, 10) is None

    # 0.003 m³ in 15 minutes = 0.012 m³/h; the window keeps one older sample as the start.
    samples = deque([(0, 629.0), (600, 629.549), (900, 629.551), (1500, 629.552)])
    assert readers.counter_rate(samples, 1500, 900, 30) == pytest.approx(0.003 * 3600 / 900)
    assert samples[0] == (600, 629.549)
    # Readings far apart (only on triggers): the average since the previous one.
    assert readers.counter_rate(deque([(0, 10.0), (7200, 12.0)]), 7200, 900, 30) == pytest.approx(1.0)
    assert readers.counter_rate(deque([(0, 10.0), (10, 10.5)]), 10, 900, 30) is None  # too close together
    assert readers.counter_rate(deque([(0, 10.0)]), 0, 900, 30) is None


# --- with the real reader ---------------------------------------------------------------------------------


@requires_reader
@pytest.mark.parametrize(
    ("text", "style"), [("74590", "lcd"), ("0123456.7", "lcd"), ("2:38", "led"), ("0:07", "led"), ("98765", "led")]
)
def test_reader_reads_drawn_displays(text, style):
    """Guards against a broken model file and preprocessing bugs (faint unlit segments included)."""
    spec = readers.READERS[readers.DEFAULT_READER]
    reader = readers.Reader(spec, MODEL_DIR / spec.filename)
    result, _ = reader.read_display(render(text, style), "auto")
    assert result.text == text and result.score > 0.8


def counter_region(image: Image.Image, digits: int, taller: float = 0.0) -> Image.Image:
    """The counter window of a drawn meter, optionally a taller region around it."""
    box = counter_box(digits)
    top = box["y"] - box["h"] * taller / 2
    return image.crop(
        (
            round(box["x"] * image.width),
            round(top * image.height),
            round((box["x"] + box["w"]) * image.width),
            round((top + box["h"] * (1 + taller)) * image.height),
        )
    )


@requires_reader
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (89932, "0089932"),
        (7, "0000007"),
        (1234567, "1234567"),
        (89949.8, "0089950"),  # two wheels almost turned over
        (90099.9, "0090100"),  # four wheels almost turned over
    ],
)
@pytest.mark.parametrize("taller", [0.0, 0.25])
def test_reader_reads_drawn_counters(value, expected, taller):
    """Rolling digit wheels: dividers and the half digits above and below must not be read."""
    spec = readers.READERS[readers.DEFAULT_READER]
    reader = readers.Reader(spec, MODEL_DIR / spec.filename)
    result, used = reader.read_display(counter_region(render_counter(value), 7, taller), "counter", 7)
    assert result.text == expected and result.score > 0.8
    assert used.width < counter_region(render_counter(value), 7).width  # the dividers are gone


def wheel_logp(value: float, digits: int) -> np.ndarray:
    """Log probabilities that put every wheel exactly where ``value`` turns it."""
    logp = np.full((digits, 100), -30.0)
    for i, position in enumerate(counter_positions(value, digits)):
        logp[i, round(position * 10) % 100] = 0.0
    return logp


@pytest.mark.parametrize("value", [89932.0, 89939.5, 89949.8, 90099.9, 1234567.0, 9999999.9, 0.0, 0.3])
def test_wheel_value_follows_the_wheels(value):
    """The wheels to the left only turn while their right neighbour passes 9: the value is consistent."""
    found, score = readers.wheel_value(wheel_logp(value, 7))
    assert found == pytest.approx(value) and score == pytest.approx(0.0)


def test_wheel_value_prefers_a_consistent_reading():
    # The last wheel at 9.8 turns the second-to-last one 0.8 of the way from 4 to 5. Taken on its
    # own that wheel looks a little more like a 5 (89950 + 9.8 = too high by ten); together with
    # the last wheel it can only be 4.8.
    logp = wheel_logp(89949.8, 7)
    logp[5] = np.log(np.full(100, 1e-6))
    logp[5, 48], logp[5, 50] = np.log(0.4), np.log(0.6)
    found, _ = readers.wheel_value(logp)
    assert found == pytest.approx(89949.8)


@requires_reader
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (89932, "0089932"),
        (7, "0000007"),
        (1234567, "1234567"),
        (89949.8, "0089950"),  # two wheels almost turned over
        (90099.9, "0090100"),  # four wheels almost turned over
        (89949.3, "0089949"),  # the last wheel a third of the way
        (629999.6, "0630000"),  # five wheels past half way
    ],
)
@pytest.mark.parametrize("taller", [0.0, 0.25])
@pytest.mark.parametrize("reader_id", list(readers.WHEEL_READERS))
def test_wheel_reader_reads_drawn_counters(value, expected, taller, reader_id):
    spec = readers.WHEEL_READERS[reader_id]
    reader = readers.WheelReader(spec, MODEL_DIR / spec.filename)
    result, used = reader.read_counter(counter_region(render_counter(value), 7, taller), 7)
    assert result.text == expected and result.score > 0.8
    assert used.width > used.height  # the cells side by side


class ContextSession:
    """A model with the second input of a wheel reader with context, made from one without it: it
    reads the cells alone and keeps the shapes it was fed (no such model is in the registry)."""

    def __init__(self, inner):
        self.inner, self.fed = inner, []

    def get_inputs(self):
        return [*self.inner.get_inputs(), SimpleNamespace(name="context")]

    def get_outputs(self):
        return self.inner.get_outputs()

    def run(self, names, feed):
        self.fed.append({k: v.shape for k, v in feed.items()})
        cells = self.inner.get_inputs()[0].name
        return self.inner.run(names, {cells: feed[cells]})


@requires_reader
def test_a_wheel_reader_with_context_is_given_the_wheels_around_each_cell(monkeypatch):
    v1 = readers.WHEEL_READERS["wheels-v1"]
    spec = dataclasses.replace(v1, context=0.5, context_width=64)
    with pytest.raises(ValueError, match="takes 1 inputs"):  # a model without the second input
        readers.WheelReader(spec, MODEL_DIR / v1.filename)
    real = readers.cpu_session
    monkeypatch.setattr(readers, "cpu_session", lambda path: ContextSession(real(path)))
    reader = readers.WheelReader(spec, MODEL_DIR / v1.filename)
    frame = render_counter(89932.0)
    box = imaging.pixel_box(frame, imaging.region_box(counter_box(7)))
    result, used = reader.read_counter(frame, 7, box)
    assert result.text == "0089932" and result.score > 0.8
    assert sorted(reader.session.fed[-1].values()) == [(7, 1, 48, 32), (7, 1, 48, 64)]
    # What the reader saw: the cells side by side at twice the size, one wheel per field (without
    # the neighbours, which would show every wheel twice).
    assert used.size == ((7 * (32 + 2) - 2) * 2, 48 * 2)
    # The cells are the region's, cut out or not; their neighbours come from the frame around it.
    region = frame.crop(box)
    (cut, cut_context), (cells, context) = reader.inputs(region, 7), reader.inputs(frame, 7, box)
    assert np.array_equal(cut, cells)
    assert not np.array_equal(cut_context[-1], context[-1]) and np.array_equal(cut_context[3], context[3])
    # A region at the picture's edge: beyond it, the edge is repeated.
    for edge in ((0, box[1], box[2], box[3]), (box[0], box[1], frame.width, box[3])):
        assert reader.inputs(frame, 7, edge)[1].shape == (7, 48, 64)


def test_a_wheel_reader_registry_mistake_fails_at_once():
    v1 = readers.WHEEL_READERS["wheels-v1"]
    with pytest.raises(ValueError, match="confidence"):
        dataclasses.replace(v1, confidence="best")
    with pytest.raises(ValueError, match="context"):
        dataclasses.replace(v1, context=0.5)


def test_the_weakest_wheel_is_the_confidence_of_a_wheel_reader_that_says_so():
    """One unclear wheel among clear ones: the mean hides it, the weakest wheel does not."""
    spec = readers.WHEEL_READERS["wheels-v1"]
    weakest = dataclasses.replace(spec, confidence="weakest")
    probs = np.full((4, 100), 1e-6)
    for k, b in enumerate([10, 20, 30]):
        probs[k, b] = 1.0
    probs[3, 40], probs[3, 75] = 0.5, 0.5  # the last wheel: 4.0 or 7.5
    probs /= probs.sum(axis=1, keepdims=True)
    at, shift = [10, 20, 30, 40], 0
    logp = readers.WheelReader.with_slack(probs)
    reader = object.__new__(readers.WheelReader)
    reader.spec = weakest
    p = reader.wheel_p(probs, logp, at, shift)
    assert reader.confidence(0.0, p) == pytest.approx(0.5, abs=0.01) == min(p)
    assert p[:3] == pytest.approx([1.0] * 3, abs=0.01)
    reader.spec = spec
    assert reader.confidence(4 * math.log(0.84), reader.wheel_p(probs, logp, at, shift)) == pytest.approx(0.84)
    assert reader.wheel_p(probs, logp, at, shift)[3] == pytest.approx(0.5, abs=0.01)


@requires_reader
@pytest.mark.parametrize(
    ("asset", "expected"),
    [
        ("counter_red.jpg", "0632289"),
        # The second-to-last wheel half way from 8 to 9 while the last shows 0; read as text it was 0632550.
        ("counter_turning.jpg", "0632590"),
    ],
)
@pytest.mark.parametrize("reader_id", list(readers.WHEEL_READERS))
def test_wheel_reader_reads_a_real_meter(asset, expected, reader_id):
    """Issue #40: an ESP32 camera with its flash on a water meter with red decimal wheels."""
    spec = readers.WHEEL_READERS[reader_id]
    reader = readers.WheelReader(spec, MODEL_DIR / spec.filename)
    result, _ = reader.read_counter(Image.open(ASSETS / asset).convert("RGB"), 7)
    assert result.text == expected and result.score > 0.8
    # How it was read, kept with the reading for exports: every wheel's position and probability.
    assert result.details is not None
    wheels = result.details["wheels"]
    assert round(wheels["value"]) == int(expected) and wheels["log_p"] < 0 and abs(wheels["shift"]) <= 0.2
    assert len(wheels["per_wheel"]) == 7 and wheels["confidence_rule"] == spec.confidence
    if spec.confidence == "weakest":  # the export shows the probabilities the confidence was made of
        assert result.score == pytest.approx(min(w["p"] for w in wheels["per_wheel"]), abs=1e-4)
    for wheel in wheels["per_wheel"]:
        assert 0.0 <= wheel["at"] <= 9.9 and 0.0 < wheel["p"] <= 1.0
        assert len(wheel["top"]) == 3 and wheel["top"][0][1] >= wheel["top"][1][1] >= wheel["top"][2][1]


def test_counters_made_before_the_wheel_reader_keep_the_text_reader(tmp_path):
    path = tmp_path / "old.db"
    Database(path).init()
    con = sqlite3.connect(path)
    row = (
        "INSERT INTO sensor (slug, name, kind, source_type, source, interval_s, threshold, debounce, enabled, "
        "entity_prefix, publish, created_at, reading) VALUES (?, ?, 'reading', 'http', 'x', 30, 0.7, 2, 1, 0, 1, "
        "'2026-10-01', ?)"
    )
    con.execute(row, ("old", "Old counter", json.dumps({"mode": "counter", "display": "counter", "digits": 7})))
    con.execute(
        row, ("new", "New counter", json.dumps({"display": "counter", "digits": 7, "counter_reader": "wheels"}))
    )
    con.execute(row, ("lcd", "Display", json.dumps({"mode": "counter", "display": "auto"})))
    con.execute("PRAGMA user_version = 11")  # as a database of 0.7.1b3 and older
    con.commit()
    con.close()
    db = Database(path)
    db.init()
    with db.session() as s:
        readers_by_slug = {r.slug: merge_reading(r.reading)["counter_reader"] for r in s.query(Sensor)}
    # The display keeps no stored choice: should it become a counter, it gets the wheel reader.
    assert readers_by_slug == {"old": "ocr", "new": "wheels", "lcd": "wheels"}
    assert keep_text_reader({"display": "counter"}) == {"display": "counter", "counter_reader": "ocr"}
    assert keep_text_reader(None) is None


def test_counters_made_before_they_named_a_wheel_reader_keep_wheels_v1(tmp_path):
    path = tmp_path / "old.db"
    Database(path).init()
    con = sqlite3.connect(path)
    row = (
        "INSERT INTO sensor (slug, name, kind, source_type, source, interval_s, threshold, debounce, enabled, "
        "entity_prefix, publish, created_at, reading) VALUES (?, ?, 'reading', 'http', 'x', 30, 0.7, 2, 1, 0, 1, "
        "'2026-10-01', ?)"
    )
    con.execute(row, ("water", "Water", json.dumps({"display": "counter", "digits": 8, "counter_reader": "wheels"})))
    con.execute(row, ("gas", "Gas", json.dumps({"display": "counter", "digits": 7, "counter_reader": "ocr"})))
    con.execute(row, ("lcd", "Display", json.dumps({"mode": "counter", "display": "auto"})))
    con.execute("PRAGMA user_version = 15")  # as a database of 0.10.0
    con.commit()
    con.close()
    db = Database(path)
    db.init()
    with db.session() as s:
        chosen = {r.slug: readers.wheel_reader_of(merge_reading(r.reading)) for r in s.query(Sensor)}
    # A counter read as text keeps wheels-v1 too, should it be switched to the wheel reader; the
    # display keeps no stored choice: should it become a counter, it gets the default.
    assert chosen == {"water": "wheels-v1", "gas": "wheels-v1", "lcd": readers.DEFAULT_WHEEL_READER}
    assert keep_wheel_reader({"display": "counter", "wheel_reader": "x"}) == {"display": "counter", "wheel_reader": "x"}
    assert keep_wheel_reader(None) is None


def test_counters_keep_their_change_limit_as_a_rate(tmp_path):
    path = tmp_path / "old.db"
    Database(path).init()
    con = sqlite3.connect(path)
    row = (
        "INSERT INTO sensor (slug, name, kind, source_type, source, interval_s, threshold, debounce, enabled, "
        "entity_prefix, publish, created_at, reading) VALUES (?, ?, 'reading', 'http', 'x', ?, 0.7, 2, 1, 0, 1, "
        "'2026-10-01', ?)"
    )
    con.execute(row, ("water", "Water", 60, json.dumps({"mode": "counter", "decimals": 3, "max_step": 0.04})))
    con.execute(row, ("gas", "Gas", 30, json.dumps({"mode": "counter", "max_step": 0})))
    con.execute(row, ("price", "Price", 60, json.dumps({"mode": "value", "max_step": 5})))
    con.execute("PRAGMA user_version = 13")  # as a database of 0.9.0
    con.commit()
    con.close()
    db = Database(path)
    db.init()
    with db.session() as s:
        kept = {r.slug: merge_reading(r.reading) for r in s.query(Sensor)}
    # The change per reading stays exactly that; no limit stays no limit; values keep max_step.
    assert (kept["water"]["change_limit"], kept["water"]["max_step"]) == ("step", 0.04)
    assert kept["gas"]["change_limit"] == "off"
    assert kept["price"]["max_step"] == 5
    assert keep_change_step({"mode": "counter", "change_limit": "auto"}) == {
        "mode": "counter",
        "change_limit": "auto",
    }


def test_darkest_turns_coloured_digits_as_dark_as_black_ones():
    image = Image.new("RGB", (3, 1))
    image.putpixel((0, 0), (200, 30, 35))  # red digit
    image.putpixel((1, 0), (25, 25, 25))  # black digit
    image.putpixel((2, 0), (235, 235, 230))  # white wheel
    red, black, white = (readers.darkest(image).getpixel((x, 0))[0] for x in range(3))
    assert abs(red - black) < 20 and white > 200
    plain = [readers.plain(image).getpixel((x, 0))[0] for x in range(3)]
    assert plain[0] - plain[1] > 40  # in a plain grey image red stays much lighter than black


@requires_reader
def test_reader_reads_red_wheels_of_a_real_meter():
    """A water meter's red decimal wheels (issue #40): the "9"s were read as "5"s in plain grey."""
    spec = readers.READERS[readers.DEFAULT_READER]
    reader = readers.Reader(spec, MODEL_DIR / spec.filename)
    result, _ = reader.read_display(Image.open(ASSETS / "counter_red.jpg").convert("RGB"), "counter", 7)
    assert result.text == "0632289"


class CounterCamera:
    """A camera looking at a mechanical counter whose value the test changes."""

    def __init__(self, value: float):
        self.value = value
        self.wider = 0  # pixels added on the right: a camera that came back with another picture size

    async def grab(self, source_type, source, camera=None):
        image = render_counter(self.value)
        if self.wider:
            wide = Image.new("RGB", (image.width + self.wider, image.height), (40, 40, 40))
            wide.paste(image, (0, 0))
            image = wide
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=92)
        return buf.getvalue()

    async def close(self):
        pass


class DisplayCamera:
    """A camera looking at a display whose text the test changes."""

    def __init__(self, text: str, style: str = "lcd"):
        self.text, self.style = text, style

    async def grab(self, source_type, source, camera=None):
        buf = io.BytesIO()
        render(self.text, self.style).save(buf, format="JPEG", quality=92)
        return buf.getvalue()

    async def close(self):
        pass


@pytest.fixture
def settings(tmp_path):
    from visionstate.settings import Settings

    return Settings(
        data_dir=tmp_path / "data",
        media_dir=tmp_path / "media",
        frontend_dir=tmp_path / "none",
        bundled_models_dir=MODEL_DIR,
    )


def test_preview_and_saved_sensor_keep_individual_wheel_crops(settings):
    wheel_boxes = {"4": [0.7, 0.02, 0.85, 0.98]}
    reader = SimpleNamespace(spec=readers.WHEEL_READERS["wheels-v2"])

    def read_counter(image, digits, box, needles, crops, ahead=None, rest=0):
        assert crops and list(crops["4"]) == wheel_boxes["4"]
        return readers.Text("128825", 0.9), image

    reader.read_counter = read_counter
    with TestClient(create_app(settings)) as client:
        runtime = client.app.state.runtime
        runtime.grabber = CounterCamera(128825)
        runtime.wheel_readers[reader.spec.id] = reader
        body = {
            "source_type": "http",
            "source": "http://fake",
            "reading": {"display": "counter", "digits": 6, "wheel_reader": reader.spec.id, "wheel_boxes": wheel_boxes},
        }
        preview = client.post("/api/v1/preview/read", json=body)
        assert preview.status_code == 200 and preview.json()["text"] == "128825"
        created = client.post("/api/v1/sensors", json={**body, "name": "Water", "kind": "reading"})
        assert created.status_code == 201
        sid = created.json()["id"]
        stored = client.get(f"/api/v1/sensors/{sid}").json()
        assert stored["reading"]["wheel_boxes"] == wheel_boxes

        # A sensor's export carries them to its copy.
        exported = client.get(f"/api/v1/sensors/{sid}/export")
        imported = client.post("/api/v1/import", files={"file": ("b.zip", exported.content, "application/zip")})
        assert imported.status_code == 201, imported.text
        copy = client.get(f"/api/v1/sensors/{imported.json()['id']}").json()
        assert copy["reading"]["wheel_boxes"] == wheel_boxes

        # Fewer wheels than a crop's wheel: refused, the stored crops stay as they were.
        fewer = {**stored["reading"], "digits": 4}
        assert client.patch(f"/api/v1/sensors/{sid}", json={"reading": fewer}).status_code == 422
        assert client.get(f"/api/v1/sensors/{sid}").json()["reading"]["wheel_boxes"] == wheel_boxes


@requires_reader
def test_reading_sensor_flow(settings):
    camera = DisplayCamera("0012345.6")
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = camera
        assert rt.reader is None  # not loaded without reading sensors
        body = {
            "name": "Power meter",
            "kind": "reading",
            "source_type": "http",
            "source": "http://fake",
            "reading": {
                "mode": "counter",
                "decimals": 1,
                "unit": "kWh",
                "device_class": "energy",
                "change_limit": "off",
            },
            "interval_s": 1,
            "debounce": 1,
        }
        assert client.post("/api/v1/sensors", json={**body, "reading": {"mode": "sideways"}}).status_code == 422
        assert (
            client.post("/api/v1/sensors", json={**body, "states": [{"name": "A"}, {"name": "B"}]}).status_code == 400
        )
        sent: dict[str, object] = {}  # what goes to MQTT, last payload per topic

        async def publish(topic, payload, retain=False):
            sent[topic] = payload

        rt.mqtt.publish = publish
        diagnostics = {"raw": True, "problem": True, "accepted": True, "reader_image": True, "rate": True}
        resp = client.post("/api/v1/sensors", json={**body, "ha_entities": diagnostics})
        assert resp.status_code == 201, resp.text
        sid = resp.json()["id"]
        base = "visionstate/power_meter"
        # Nothing read yet: nothing to export.
        assert client.get(f"/api/v1/sensors/{sid}/reading-export").status_code == 404

        def view():
            return client.get(f"/api/v1/sensors/{sid}").json()

        assert wait_for(lambda: view()["reading"]["value"] == "12345.6", timeout=60)
        assert wait_for(lambda: sent.get(f"{base}/problem") == "ok", timeout=10)
        assert sent[f"{base}/raw"] == "12345.6" and sent[f"{base}/accepted"] == "100"
        assert sent[f"{base}/reader_image"][:2] == b"\xff\xd8"  # what the reader saw, as a JPEG
        assert view()["status"] == "ok"
        assert client.get(f"/api/v1/sensors/{sid}/reading/image").status_code == 200

        # One step of the last digit lower: the last wheel turning. The value stays, without a
        # rejection, a history row or a review item.
        camera.text = "0012345.5"
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: (view()["reading"]["last"] or {}).get("settling"), timeout=30)
        assert view()["reading"]["last"]["reason"] is None and view()["reading"]["value"] == "12345.6"
        assert client.get("/api/v1/review").json()["total"] == 0
        assert client.get(f"/api/v1/sensors/{sid}/reading-quality").json()["periods"][0]["rejected"] == 0
        assert sent[f"{base}/problem"] == "ok"

        # A counter never goes down: the lower reading is rejected and the value stays.
        camera.text = "0012300.0"
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: (view()["reading"]["last"] or {}).get("reason") == "went down", timeout=30)
        assert view()["reading"]["value"] == "12345.6"
        assert wait_for(lambda: sent.get(f"{base}/problem") == "went_down", timeout=10)
        assert sent[f"{base}/raw"] == "12300.0" and float(sent[f"{base}/accepted"]) < 100

        camera.text = "0012346.1"
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: view()["reading"]["value"] == "12346.1", timeout=30)
        # The counter went up 0.5 kWh: a rate in kW once two accepted readings are far enough apart.
        rt.live[sid].rate_samples[0] = (rt.live[sid].rate_samples[0][0] - 3600, 12345.6)
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: f"{base}/rate" in sent, timeout=30)
        assert 0 < float(sent[f"{base}/rate"]) <= 0.5

        def history():
            return client.get("/api/v1/history", params={"sensor": sid, "limit": 200}).json()["items"]

        # Rows are written right after a value is published, so wait for the latest one.
        assert wait_for(lambda: any(h["published_key"] == "12346.1" for h in history()), timeout=10)
        history = history()
        accepted = [h["published_key"] for h in history if h["published_key"]]
        rejected = [h["probs"]["reason"] for h in history if not h["published_key"]]
        assert accepted[:2] == ["12346.1", "12345.6"] and rejected == ["went down"]

        # Every rejected reading waits in the review queue; the answer says whether the reader misread.
        queue = client.get("/api/v1/review").json()
        assert queue["total"] == 1
        item = queue["items"][0]
        assert item["review_reason"] == "rejected" and item["sensor"]["kind"] == "reading"
        assert item["sensor"]["reading"]["unit"] == "kWh"
        assert client.post(f"/api/v1/review/{item['id']}", json={"action": "confirm"}).status_code == 400
        assert client.post(f"/api/v1/review/{item['id']}", json={"action": "misread", "value": "x"}).status_code == 400
        answer = client.post(f"/api/v1/review/{item['id']}", json={"action": "misread", "value": "12300,04"})
        assert answer.status_code == 200, answer.text
        assert client.get("/api/v1/review").json()["total"] == 0

        # The quality tab: counts per period and per day, the reasons, and what was verified.
        quality = client.get(f"/api/v1/sensors/{sid}/reading-quality").json()
        today = quality["periods"][0]
        assert today["days"] == 1 and today["rejected"] == 1 and today["by_reason"] == {"went down": 1}
        assert today["reads"] == today["accepted"] + 1 and today["reads"] >= 3
        assert len(quality["daily"]) == 30 and quality["daily"][-1]["rejected"] == 1
        assert quality["verified"]["misread_rejected"] == 1 and quality["verified"]["waiting"] == 0
        verified = next(i for i in quality["items"] if i["id"] == item["id"])
        assert verified["read_ok"] is False and verified["correct_value"] == "12300.0"

        # Export to share: only the region of each verified reading, what was read, the answer, CC0.
        export = client.get(f"/api/v1/sensors/{sid}/reading-export")
        assert export.status_code == 200
        assert 'filename="visionstate-readings-power_meter.zip"' in export.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
            assert {"README.txt", "LICENSE.txt", "readings.json"} <= set(archive.namelist())
            assert "CC0" in archive.read("LICENSE.txt").decode()
            manifest = json.loads(archive.read("readings.json"))
            assert manifest["settings"]["unit"] == "kWh" and "source" not in manifest["settings"]
            entry = manifest["readings"][0]  # the checked ones come first
            assert (entry["read"], entry["rejected"], entry["answer"], entry["right_value"]) == (
                "0012300.0",
                "went down",
                "misread",
                "12300.0",
            )
            assert Image.open(archive.open(entry["file"])).format == "JPEG"
        assert client.get(f"/api/v1/sensors/{sid}/quality").status_code == 400  # the state sensors' tab

        # "Dismiss all" empties one sensor's part of the queue; the counts and earlier answers stay.
        camera.text = "0012300.0"
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: client.get("/api/v1/review").json()["total"] >= 1, timeout=30)
        camera.text = "0012346.1"
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: (view()["reading"]["last"] or {}).get("reason") is None, timeout=30)
        queue = client.get("/api/v1/review").json()
        assert queue["sensors"] == [{"id": sid, "name": "Power meter", "count": queue["total"]}]
        # One sensor's items only; the counts per sensor stay those of the whole queue.
        assert client.get("/api/v1/review", params={"sensor": sid}).json() == {**queue, "sensor_name": "Power meter"}
        other = client.get("/api/v1/review", params={"sensor": 9999}).json()
        assert other == {"total": 0, "items": [], "sensors": queue["sensors"], "sensor_name": None}
        assert client.post("/api/v1/review/sensors/9999/dismiss").status_code == 404
        dismissed = client.post(f"/api/v1/review/sensors/{sid}/dismiss").json()["dismissed"]
        assert dismissed == queue["total"]
        assert client.get("/api/v1/review").json() == {"total": 0, "items": [], "sensors": []}
        quality = client.get(f"/api/v1/sensors/{sid}/reading-quality").json()
        assert quality["periods"][0]["rejected"] == 1 + dismissed
        assert quality["verified"]["misread_rejected"] == 1 and quality["verified"]["waiting"] == 0

        # A verified reading is kept like a training image, whatever the history limits say.
        rt.set_storage_limits({"history_days": 1, "history_max_gb": 0.000001})
        rt.cleanup_history()
        kept = [h["id"] for h in client.get("/api/v1/history", params={"sensor": sid, "limit": 200}).json()["items"]]
        assert kept == [item["id"]]
        rt.set_storage_limits({})

        # Training endpoints do not apply.
        assert client.post(f"/api/v1/sensors/{sid}/capture", json={"state_key": "x"}).status_code == 400

        # Wizard preview: the frame, the image the reader used, the text and the value.
        camera.text, camera.style = "1:05", "led"
        preview = client.post(
            "/api/v1/preview/read",
            json={"source_type": "http", "source": "http://fake", "reading": {"mode": "time_left"}},
        ).json()
        assert preview["text"] == "1:05" and preview["value"] == "65"
        assert preview["read_image"].startswith("data:image/jpeg;base64,")

        # Export and import keep the kind and the settings.
        exported = client.get(f"/api/v1/sensors/{sid}/export")
        imported = client.post("/api/v1/import", files={"file": ("b.zip", exported.content, "application/zip")})
        assert imported.status_code == 201, imported.text
        copy = client.get(f"/api/v1/sensors/{imported.json()['id']}").json()
        assert copy["kind"] == "reading" and copy["reading"]["unit"] == "kWh"

        # The reader is released once the last reading sensor is gone.
        for sensor_id in (sid, copy["id"]):
            assert client.delete(f"/api/v1/sensors/{sensor_id}").status_code == 204
        assert rt.reader is None


@requires_reader
def test_restart_keeps_checking_against_the_last_value(settings):
    """After a restart a counter must not accept a lower value just because memory is empty."""
    camera = DisplayCamera("00500")
    body = {"name": "Water", "kind": "reading", "source_type": "http", "source": "x", "interval_s": 1, "debounce": 1}
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        sid = client.post("/api/v1/sensors", json=body).json()["id"]
        assert wait_for(lambda: client.get(f"/api/v1/sensors/{sid}").json()["reading"]["value"] == "500", timeout=60)
    camera.text = "00400"
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        assert wait_for(
            lambda: (client.get(f"/api/v1/sensors/{sid}").json()["reading"]["last"] or {}).get("reason") == "went down",
            timeout=60,
        )
        assert client.get(f"/api/v1/sensors/{sid}").json()["reading"]["value"] == "500"


@requires_reader
def test_counter_limit_over_time(settings):
    """A counter's limit: a misread that repeats stays out, time the app was down lets the value
    on, a jump while watching waits for Review however many readings agree, and a value confirmed
    in Review is the new last value."""
    camera = DisplayCamera("00500")
    reading = {"mode": "counter", "change_limit": "fixed", "max_rate": 360}  # 0.1 a second
    body = {"name": "Meter", "kind": "reading", "source_type": "http", "source": "x", "interval_s": 1, "debounce": 1}
    body["reading"] = reading
    sent: dict[str, object] = {}

    async def publish(topic, payload, retain=False):
        sent[topic] = payload

    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber = camera
        rt.mqtt.publish = publish
        sid = client.post("/api/v1/sensors", json=body).json()["id"]

        def view():
            return client.get(f"/api/v1/sensors/{sid}").json()["reading"]

        def last():
            return view()["last"] or {}

        assert wait_for(lambda: view()["value"] == "500", timeout=60)
        assert view()["limit"]["allowed"] is not None and view()["limit"]["needed"] == COUNTER_LIMIT["min_days"]

        # The 100 wheel read a step on, again and again: rejected, and the limit does not grow. It
        # waits in Review once, counting the repeats; every one is counted in the quality tab.
        camera.text = "00600"
        assert wait_for(lambda: last().get("value") == "600" and last().get("reason") == "changed too much", 30)
        held = rt.live[sid].watch.budget_s

        def queue():
            return client.get("/api/v1/review").json()

        assert wait_for(lambda: queue()["total"] and queue()["items"][0]["probs"].get("repeats", 0) >= 3, 30)
        waiting = queue()
        assert waiting["total"] == 1 and waiting["items"][0]["probs"]["value"] == "600"
        assert waiting["items"][0]["probs"]["last_seen"] > waiting["items"][0]["created_at"]
        quality = client.get(f"/api/v1/sensors/{sid}/reading-quality").json()["periods"][0]
        assert quality["by_reason"]["changed too much"] >= 4
        history = client.get("/api/v1/history", params={"sensor": sid, "limit": 200}).json()["items"]
        assert sum(1 for h in history if (h["probs"] or {}).get("value") == "600") == 1
        assert view()["value"] == "500" and view()["limit"]["held"]
        assert rt.live[sid].watch.budget_s == held
        # Skipped, it no longer waits: the next one is queued again.
        first = waiting["items"][0]["id"]
        assert client.post(f"/api/v1/review/{first}", json={"action": "skip"}).status_code == 200
        assert wait_for(lambda: queue()["total"] == 1 and queue()["items"][0]["id"] != first, timeout=30)

        # The app was down for an hour: the counter went on, and that rise is accepted.
        camera.text = "00650"
        assert wait_for(lambda: last().get("value") == "650", timeout=30)
        rt.live[sid].watch.seen_at -= 3600
        assert wait_for(lambda: view()["value"] == "650", timeout=30)

        # A real jump while it was watching: rejected however many readings agree, until Review.
        camera.text = "00800"
        assert wait_for(lambda: last().get("value") == "800", timeout=30)
        assert wait_for(lambda: client.get("/api/v1/review").json()["items"][0]["probs"]["value"] == "800", 30)
        sure = rt.live[sid].watch.seen_at
        assert wait_for(lambda: rt.live[sid].watch.seen_at >= sure + 5, timeout=30)  # several more readings
        assert last().get("reason") == "changed too much" and view()["value"] == "650"
        assert sent.get("visionstate/meter/state") == "650"

        # Read lower (650 < 700 < 800): confirmed in Review, it becomes the last value.
        camera.text = "00700"
        assert wait_for(lambda: last().get("value") == "700", timeout=30)
        assert wait_for(lambda: client.get("/api/v1/review").json()["items"][0]["probs"]["value"] == "700", 30)
        newest = client.get("/api/v1/review").json()["items"][0]
        assert newest["probs"]["reason"] == "changed too much"
        assert client.post(f"/api/v1/review/{newest['id']}", json={"action": "read_ok"}).status_code == 200
        assert wait_for(lambda: view()["value"] == "700", timeout=30)
        assert wait_for(lambda: sent.get("visionstate/meter/state") == "700", timeout=10)
    # After a restart it goes on from the confirmed value (which is not in the history as a value).
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera

        def first():  # the first reading after the restart (none yet: {})
            return client.get(f"/api/v1/sensors/{sid}").json()["reading"]["last"] or {}

        assert wait_for(lambda: "at" in first(), timeout=60)
        assert first()["reason"] is None
        assert client.get(f"/api/v1/sensors/{sid}").json()["reading"]["value"] == "700"


@requires_reader
def test_counter_sensor_flow(settings):
    """A counter read as text (OCR): a wrong number of digits is rejected, the export, the preview."""
    camera = CounterCamera(89932)
    reading = {
        "mode": "counter",
        "display": "counter",
        "digits": 7,
        "decimals": 3,
        "unit": "m³",
        "counter_reader": "ocr",
        "change_limit": "off",  # the counter jumps between checks seconds apart
        "straighten": False,  # the bounding box: its export's margin stops at the frame's edge
    }
    body = {
        "name": "Water meter",
        "kind": "reading",
        "source_type": "http",
        "source": "http://fake",
        "roi": counter_box(7),
        "reading": reading,
        "interval_s": 1,
        "debounce": 1,
    }
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        assert client.post("/api/v1/sensors", json={**body, "reading": {**reading, "digits": 0}}).status_code == 422
        resp = client.post("/api/v1/sensors", json=body)
        assert resp.status_code == 201, resp.text
        sid = resp.json()["id"]

        def view():
            return client.get(f"/api/v1/sensors/{sid}").json()

        assert wait_for(lambda: view()["reading"]["value"] == "89.932", timeout=60)
        assert view()["reading"]["digits"] == 7

        camera.value = 89941
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: view()["reading"]["value"] == "89.941", timeout=30)

        # Told the counter has eight wheels, the seven digits read are rejected and the value stays.
        patched = client.patch(f"/api/v1/sensors/{sid}", json={"reading": {**reading, "digits": 8}})
        assert patched.status_code == 200, patched.text
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: (view()["reading"]["last"] or {}).get("reason") == "wrong digit count", timeout=30)
        assert view()["reading"]["value"] == "89.941"

        # The export to share holds only the counter's window (plus a margin), not the whole frame.
        # The review item is stored after the rejection is published: wait for it.
        assert wait_for(lambda: client.get("/api/v1/review").json()["total"] == 1, timeout=30)
        item = client.get("/api/v1/review").json()["items"][0]
        client.post(f"/api/v1/review/{item['id']}", json={"action": "read_ok"})
        export = client.get(f"/api/v1/sensors/{sid}/reading-export")
        with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
            entry = json.loads(archive.read("readings.json"))["readings"][0]
            assert entry["answer"] == "read correctly" and entry["rejected"] == "wrong digit count"
            crop = Image.open(archive.open(entry["file"]))
        frame = render_counter(89941)
        box = counter_box(7)
        assert crop.width < frame.width * box["w"] * 1.4 and crop.height < frame.height * box["h"] * 1.4
        assert entry["region"] == "as read"
        # "box" is the region inside the image: the margin around it on every side.
        left, top, right, bottom = entry["box"]
        assert 0 < left < right < crop.width and 0 < top < bottom < crop.height
        assert abs((right - left) - frame.width * box["w"]) <= 1 and abs((bottom - top) - frame.height * box["h"]) <= 1

        # Moving the region later does not change how earlier readings are cut: they keep theirs.
        assert item["probs"]["roi"] == view()["roi"]
        moved = {**box, "x": 0.0, "w": box["w"] / 2}
        assert client.patch(f"/api/v1/sensors/{sid}", json={"roi": moved}).status_code == 200

        def export_entry():
            with zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/sensors/{sid}/reading-export").content)) as archive:
                entry = json.loads(archive.read("readings.json"))["readings"][0]
                return entry, Image.open(archive.open(entry["file"])).size

        assert export_entry() == ({**entry}, crop.size)
        with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
            manifest = json.loads(archive.read("readings.json"))
        assert manifest["reader"] == readers.DEFAULT_READER and manifest["settings"]["counter_reader"] == "ocr"
        # A reading from before the region was kept is cut with the region the sensor has now.
        with client.app.state.runtime.db.session() as s:
            row = s.get(Prediction, item["id"])
            assert row is not None
            row.probs = {k: v for k, v in row.probs.items() if k != "roi"}
        old, size = export_entry()
        assert old["region"] == "current" and size[0] < crop.size[0]
        assert old["box"][0] == 0  # the region starts at the frame's edge: no margin on the left
        assert client.patch(f"/api/v1/sensors/{sid}", json={"roi": box}).status_code == 200

        preview = {"source_type": "http", "source": "http://fake", "roi": counter_box(7)}
        good = client.post("/api/v1/preview/read", json={**preview, "reading": reading}).json()
        assert good["text"] == "0089941" and good["value"] == "89.941" and good["wrong_digit_count"] is False
        bad = client.post("/api/v1/preview/read", json={**preview, "reading": {**reading, "digits": 8}}).json()
        assert bad["wrong_digit_count"] is True


class NoticeHa:
    """Home Assistant stand-in that records the notifications."""

    enabled = True

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def call_service(self, domain, service, data):
        self.calls.append((service, data))

    async def app_path(self):
        return "/app/abc_visionstate"

    async def close(self):
        pass


@requires_reader
def test_camera_changed_holds_readings(settings):
    """A camera that comes back with another picture size holds the readings until it is checked."""
    camera = CounterCamera(89931)
    reading = {
        "mode": "counter",
        "display": "counter",
        "digits": 7,
        "decimals": 3,
        "change_limit": "off",
    }
    body = {
        "name": "Water meter",
        "kind": "reading",
        "source_type": "http",
        "source": "http://fake",
        "roi": counter_box(7),
        "reading": reading,
        "interval_s": 3600,
        "debounce": 1,
    }
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.grabber, rt.ha = camera, NoticeHa()
        sid = client.post("/api/v1/sensors", json=body).json()["id"]

        def view():
            return client.get(f"/api/v1/sensors/{sid}").json()["reading"]

        def check() -> None:
            at = (view()["last"] or {}).get("at")
            client.post(f"/api/v1/sensors/{sid}/classify")
            assert wait_for(lambda: (view()["last"] or {}).get("at") != at, timeout=30)

        def history() -> list[dict]:
            return client.get("/api/v1/history", params={"sensor": sid}).json()["items"]

        assert wait_for(lambda: view()["value"] == "89.931", timeout=60)
        with rt.db.session() as s:
            assert s.get(Sensor, sid).frame_size == [800, 360]

        # Another size: not read, the value stays, the frame is kept once, Home Assistant is told.
        camera.wider, camera.value = 400, 89990
        rows = len(history())
        check()
        check()
        got = view()
        assert got["value"] == "89.931" and got["last"]["reason"] == "camera changed"
        assert got["camera_changed"]["from"] == [800, 360] and got["camera_changed"]["to"] == [1200, 360]
        assert wait_for(lambda: len(history()) == rows + 1)
        service, data = rt.ha.calls[-1]
        assert service == "create" and "800×360 to 1200×360" in data["message"]
        assert data["notification_id"] == READING["camera_notification_id"] + "water_meter"
        quality = client.get(f"/api/v1/sensors/{sid}/reading-quality").json()
        assert quality["verified"]["waiting"] == 0  # nothing to review: the card on the sensor asks

        # Back to its size: reading again by itself, the notification goes.
        camera.wider = 0
        check()
        assert view()["camera_changed"] is None and view()["value"] == "89.990"
        assert rt.ha.calls[-1][0] == "dismiss"

        # Changed again, and the user says the region is still right: the new size is the one.
        camera.wider, camera.value = 400, 89995
        check()
        assert view()["camera_changed"] is not None
        assert client.post(f"/api/v1/sensors/{sid}/accept-picture").status_code == 200
        assert wait_for(lambda: view()["camera_changed"] is None, timeout=30)
        assert rt.ha.calls[-1][0] == "dismiss"
        with rt.db.session() as s:
            assert s.get(Sensor, sid).frame_size == [1200, 360]

        # A new region is drawn on the picture as it is now.
        client.patch(f"/api/v1/sensors/{sid}", json={"roi": {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5}})
        with rt.db.session() as s:
            assert s.get(Sensor, sid).frame_size is None


@requires_reader
def test_wheel_counter_sensor_flow(settings):
    """A counter read with the wheel reader (the default): turning wheels, the preview, the export."""
    camera = CounterCamera(89949.8)
    # The counter jumps between checks seconds apart: no limit.
    reading = {
        "mode": "counter",
        "display": "counter",
        "digits": 7,
        "decimals": 3,
        "unit": "m³",
        "change_limit": "off",
    }
    body = {
        "name": "Gas meter",
        "kind": "reading",
        "source_type": "http",
        "source": "http://fake",
        "roi": counter_box(7),
        "reading": reading,
        "interval_s": 1,
        "debounce": 1,
    }
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        bad = client.post("/api/v1/sensors", json={**body, "reading": {**reading, "counter_reader": "abacus"}})
        assert bad.status_code == 422
        assert client.get("/api/v1/config").json()["counter_readers"] == ["wheels", "ocr"]
        resp = client.post("/api/v1/sensors", json=body)
        assert resp.status_code == 201, resp.text
        sid = resp.json()["id"]

        def view():
            return client.get(f"/api/v1/sensors/{sid}").json()

        # Two wheels almost turned over: the wheels together read 89.950.
        assert wait_for(lambda: view()["reading"]["value"] == "89.950", timeout=60)
        assert view()["reading"]["counter_reader"] == "wheels"
        # A new counter stores the default, so a later default never changes it.
        assert view()["reading"]["wheel_reader"] == readers.DEFAULT_WHEEL_READER
        status = client.get("/api/v1/status").json()
        assert status["wheel_readers"] == [readers.DEFAULT_WHEEL_READER] and status["wheel_reader_error"] == ""
        assert status["reader"] is None  # only a counter read with the wheel reader: no text reader loaded
        models = client.get("/api/v1/settings").json()
        assert models["wheel_reader"] == readers.DEFAULT_WHEEL_READER
        assert models["wheel_readers_in_use"] == [readers.DEFAULT_WHEEL_READER]
        assert [m["id"] for m in models["wheel_readers"]] == list(readers.WHEEL_READERS)
        assert models["wheel_readers"][0]["installed"] and models["wheel_readers"][0]["license"] == "Apache-2.0"
        image = client.get(f"/api/v1/sensors/{sid}/reading/image")
        assert image.status_code == 200 and Image.open(io.BytesIO(image.content)).width > 400

        preview = {"source_type": "http", "source": "http://fake", "roi": counter_box(7)}
        camera.value = 90099.9
        got = client.post("/api/v1/preview/read", json={**preview, "reading": reading}).json()
        assert got["text"] == "0090100" and got["value"] == "90.100" and got["wrong_digit_count"] is False

        # Shared exports name the wheel reader, per reading too, with what it saw of every wheel.
        client.post(f"/api/v1/sensors/{sid}/classify")
        assert wait_for(lambda: view()["reading"]["value"] == "90.100", timeout=30)
        assert wait_for(lambda: len(client.get("/api/v1/history", params={"sensor": sid}).json()["items"]) == 2)
        with client.app.state.runtime.db.session() as s:
            row = s.scalars(select(Prediction).where(Prediction.sensor_id == sid)).first()
            assert row is not None
            row.read_ok = True
            row_id = row.id
        # Review shows only the region of a reading's frame, cut like the Last frame image.
        region = Image.open(
            io.BytesIO(client.get(f"/api/v1/history/{row_id}/image", params={"size": "region"}).content)
        )
        box = counter_box(7)
        assert region.size == (
            int((box["x"] + box["w"]) * 800) - int(box["x"] * 800),
            int((box["y"] + box["h"]) * 360) - int(box["y"] * 360),
        )
        assert client.get(f"/api/v1/history/{row_id}/image", params={"size": "huge"}).status_code == 422

        def export(meter: str = "", new: bool = False) -> dict:
            got = client.get(f"/api/v1/sensors/{sid}/reading-export", params={"meter": meter, "new": new})
            with zipfile.ZipFile(io.BytesIO(got.content)) as archive:
                manifest = json.loads(archive.read("readings.json"))
                assert len({r["file"] for r in manifest["readings"]}) == len(manifest["readings"])
                assert all(r["file"] in archive.namelist() for r in manifest["readings"])
                return manifest

        manifest = export()
        assert manifest["format"] == 11 and manifest["meter"] is None and manifest["left_out"] == 0
        assert manifest["only_new"] is False
        assert manifest["reader"] == readers.DEFAULT_WHEEL_READER
        assert manifest["settings"]["counter_reader"] == "wheels"
        # The checked reading first, then the accepted one nobody checked, marked as such.
        entry, unchecked = manifest["readings"]
        assert (unchecked["answer"], unchecked["value"], unchecked["right_value"]) == ("unchecked", "90.100", None)
        assert entry["reader"] == readers.DEFAULT_WHEEL_READER and entry["app"] == VERSION
        # "seconds" since the sensor was made: the same in every export, so several go together.
        assert entry["answer"] == "read correctly" and 0 <= entry["seconds"] <= unchecked["seconds"] < 600
        assert entry["lamp"] is False and entry["greyscale"] is False and entry["frame_size"] == [800, 360]
        assert round(entry["wheels"]["value"]) == 89950 and len(entry["wheels"]["per_wheel"]) == 7
        assert export(meter="  Gas meter, white on black  ")["meter"] == "Gas meter, white on black"
        quality = client.get(f"/api/v1/sensors/{sid}/reading-quality").json()
        assert quality["verified"]["unchecked"] == 1
        # Both were exported (sent): an export of the new ones has nothing.
        assert quality["export"] == {"new": 0, "shared": 2}
        nothing = client.get(f"/api/v1/sensors/{sid}/reading-export", params={"new": True})
        assert nothing.status_code == 404 and "No new readings" in nothing.json()["detail"]
        assert export()["readings"][0]["seconds"] == entry["seconds"]  # everything, as before

        # A rejected reading nobody answered goes in too, newest first among the unchecked ones.
        with client.app.state.runtime.db.session() as s:
            frame = s.scalars(select(Prediction.frame).where(Prediction.sensor_id == sid)).first()
            details = {"text": "0099999", "value": "99.999", "reason": "went down"}
            s.add(Prediction(sensor_id=sid, state_key="reading", confidence=0.5, probs=details, frame=frame))
        quality = client.get(f"/api/v1/sensors/{sid}/reading-quality").json()
        assert quality["verified"]["unchecked"] == 2 and quality["export"] == {"new": 1, "shared": 2}
        # Only the new one, then nothing new; a reading answered after it was exported is new again.
        new = export(new=True)
        assert new["only_new"] is True and [r["rejected"] for r in new["readings"]] == ["went down"]
        assert client.get(f"/api/v1/sensors/{sid}/reading-quality").json()["export"] == {"new": 0, "shared": 3}
        with client.app.state.runtime.db.session() as s:
            row = s.get(Prediction, row_id)
            assert row is not None and row.probs["shared"] == [True, None] and "wheels" in row.probs
            row.read_ok, row.correct_value = False, "89951.000"
        again = export(new=True)["readings"]
        assert [(r["answer"], r["right_value"]) for r in again] == [("misread", "89951.000")]
        rejected = export()["readings"][1]
        assert (rejected["answer"], rejected["rejected"], rejected["value"]) == ("unchecked", "went down", "99.999")

        # The ZIP stays small enough for GitHub: what does not fit (the unchecked ones here) is left out and counted.
        with patch.dict(READING, {"export_max_mb": 0.0001}):  # room for one image only
            small = export()
        assert [r["answer"] for r in small["readings"]] == ["misread"] and small["left_out"] == 2

        # A sensor export keeps the choice; one made before the wheel reader keeps the text reader.
        exported = client.get(f"/api/v1/sensors/{sid}/export").content

        def imported_reader(content: bytes) -> str:
            new_id = client.post("/api/v1/import", files={"file": ("b.zip", content)}).json()["id"]
            client.patch(f"/api/v1/sensors/{new_id}", json={"enabled": False})
            return client.get(f"/api/v1/sensors/{new_id}").json()["reading"]["counter_reader"]

        assert imported_reader(exported) == "wheels"
        old = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(exported)) as source, zipfile.ZipFile(old, "w") as target:
            for name in source.namelist():
                data = source.read(name)
                if name == "manifest.json":
                    content = json.loads(data)
                    del content["sensor"]["reading"]["counter_reader"]
                    data = json.dumps(content).encode()
                target.writestr(name, data)
        assert imported_reader(old.getvalue()) == "ocr"


@requires_reader
def test_a_wheel_reader_that_does_not_load_is_shown(settings, monkeypatch):
    def broken(*_args):
        raise RuntimeError("model file damaged")

    monkeypatch.setattr(readers, "WheelReader", broken)
    body = {
        "name": "Water meter",
        "kind": "reading",
        "source_type": "http",
        "source": "http://fake",
        "roi": counter_box(7),
        "reading": {"mode": "counter", "display": "counter", "digits": 7},
        "interval_s": 1,
    }
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = CounterCamera(1234)
        sid = client.post("/api/v1/sensors", json=body).json()["id"]
        assert wait_for(lambda: client.get("/api/v1/status").json()["wheel_reader_error"] == "model file damaged")
        assert client.get("/api/v1/status").json()["wheel_readers"] == []
        assert "model file damaged" in client.get(f"/api/v1/sensors/{sid}").json()["live"]["error"]


@requires_reader
def test_each_counter_reads_with_the_wheel_reader_it_names(settings):
    """Two wheel readers: each counter loads its own, one no counter reads with is let go, and a
    sensor exported with a wheel reader this version does not have is imported with the default."""
    other = dataclasses.replace(readers.WHEEL_READERS["wheels-v1"], id="wheels-test", name="Test wheel reader")
    settings.models_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(MODEL_DIR / "wheels-v1.onnx", settings.models_dir / other.filename)
    reading = {"mode": "counter", "display": "counter", "digits": 7, "change_limit": "off"}
    body = {"kind": "reading", "source_type": "http", "source": "http://fake", "roi": counter_box(7), "interval_s": 1}

    def loaded():
        return client.get("/api/v1/status").json()["wheel_readers"]

    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = CounterCamera(1234)
        with patch.dict(readers.WHEEL_READERS, {other.id: other}):
            assert [w["id"] for w in client.get("/api/v1/config").json()["wheel_readers"]] == [
                "wheels-v1",
                "wheels-v2",
                "wheels-v3",
                other.id,
            ]
            unknown = {**body, "name": "Bad", "reading": {**reading, "wheel_reader": "wheels-nope"}}
            assert client.post("/api/v1/sensors", json=unknown).status_code == 422
            first = client.post("/api/v1/sensors", json={**body, "name": "Water", "reading": reading}).json()["id"]
            second = client.post(
                "/api/v1/sensors", json={**body, "name": "Gas", "reading": {**reading, "wheel_reader": other.id}}
            ).json()["id"]
            default = readers.DEFAULT_WHEEL_READER
            assert wait_for(lambda: set(loaded()) == {default, other.id}, timeout=60)
            assert set(client.get("/api/v1/settings").json()["wheel_readers_in_use"]) == {default, other.id}
            for sid in (first, second):
                assert wait_for(
                    lambda sid=sid: client.get(f"/api/v1/sensors/{sid}").json()["reading"]["value"] == "1234"
                )
            exported = client.get(f"/api/v1/sensors/{second}/export").content
            # Switched to the other one: the one no counter reads with any more is let go.
            switched = {**reading, "wheel_reader": default}
            assert client.patch(f"/api/v1/sensors/{second}", json={"reading": switched}).status_code == 200
            assert wait_for(lambda: loaded() == [default])
        # This version has no wheels-test: the import reads with the default.
        imported = client.post("/api/v1/import", files={"file": ("b.zip", exported, "application/zip")})
        assert imported.status_code == 201, imported.text
        copy = client.get(f"/api/v1/sensors/{imported.json()['id']}").json()
        assert copy["reading"]["wheel_reader"] == readers.DEFAULT_WHEEL_READER
        for sid in (first, second, imported.json()["id"]):
            assert client.delete(f"/api/v1/sensors/{sid}").status_code in (200, 204)
        assert wait_for(lambda: loaded() == [])


@requires_reader
def test_spot_checks_of_accepted_readings(settings):
    camera = DisplayCamera("00500")
    body = {
        "name": "Gas",
        "kind": "reading",
        "source_type": "http",
        "source": "x",
        "interval_s": 3600,
        "debounce": 1,
        "reading": {"spot_rate": 1.0},
    }
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        sid = client.post("/api/v1/sensors", json=body).json()["id"]
        assert wait_for(lambda: client.get(f"/api/v1/sensors/{sid}").json()["reading"]["value"] == "500", timeout=60)
        assert client.get("/api/v1/review").json()["total"] == 0  # a new value is not a spot check
        client.post(f"/api/v1/sensors/{sid}/classify")  # the same value again: checked at random (here always)
        assert wait_for(lambda: client.get("/api/v1/review").json()["total"] == 1, timeout=30)
        item = client.get("/api/v1/review").json()["items"][0]
        assert item["review_reason"] == "spot_check" and item["published_key"] == "500"
        assert client.post(f"/api/v1/review/{item['id']}", json={"action": "read_ok"}).status_code == 200
        verified = client.get(f"/api/v1/sensors/{sid}/reading-quality").json()["verified"]
        assert verified["right_accepted"] == 1 and verified["misread_accepted"] == 0


# --- Straightening the region (issue #58: a meter the camera sees turned or at an angle) ----------


def test_straighten_turns_the_region_upright_and_undoes_its_perspective():
    image = Image.new("RGB", (400, 300), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 50, 300, 150), fill="black")
    draw.rectangle((100, 50, 150, 150), fill="red")  # the left end of the area
    box = {"x": 0.25, "y": 1 / 6, "w": 0.5, "h": 1 / 3}
    upright = imaging.region_image(image, box, True)
    assert upright.size == (200, 100) and upright.getpixel((5, 50)) == (255, 0, 0)
    # The right edge marked as the top (corners from the top right): the red end comes out at the bottom.
    turned = [[0.75, 1 / 6], [0.75, 0.5], [0.25, 0.5], [0.25, 1 / 6]]
    assert imaging.normalise_roi({"points": turned}) is not None
    assert imaging.normalise_roi({"points": turned})["points"][0] == [0.75, 0.1667]  # kept as drawn
    out = imaging.region_image(image, {"points": turned}, True)
    assert out.size == (100, 200) and out.getpixel((50, 195)) == (255, 0, 0) and out.getpixel((50, 5)) == (0, 0, 0)
    # Corners going round the other way keep the same top edge, and are not mirrored.
    mirrored = imaging.region_image(image, {"points": [[0.75, 1 / 6], [0.25, 1 / 6], [0.25, 0.5], [0.75, 0.5]]}, True)
    assert mirrored.size == (200, 100) and mirrored.getpixel((5, 50)) == (255, 0, 0)
    # Perspective: a trapezoid (the far end narrower) comes out as a rectangle, every corner inside.
    trapezoid = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(trapezoid).polygon([(150, 60), (250, 60), (330, 240), (70, 240)], fill="black")
    flat = imaging.region_image(
        trapezoid, {"points": [[150 / 400, 0.2], [250 / 400, 0.2], [330 / 400, 0.8], [70 / 400, 0.8]]}, True
    )
    corners = [(3, 3), (flat.width - 4, 3), (flat.width - 4, flat.height - 4), (3, flat.height - 4)]
    assert all(sum(flat.getpixel(c)) < 100 for c in corners)
    # Without straightening, or with more than four corners: the bounding box, as before.
    assert imaging.region_image(image, box).size == (200, 100)
    five = {"points": [[0.25, 0.2], [0.5, 0.1], [0.75, 0.2], [0.75, 0.5], [0.25, 0.5]]}
    assert imaging.region_corners(five) is None and imaging.region_image(image, five, True).size == (200, 120)


class TurnedCounter:
    """A camera that sees the drawn counter turned by 125° (it hangs askew above the meter), and
    with ``tilt`` also at an angle (perspective)."""

    def __init__(self, angle: float = 125.0, tilt: float = 0.0):
        image, self.roi = turned(render_counter(89932), angle, counter_box(7), tilt)
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=92)
        self.jpeg = buf.getvalue()

    async def grab(self, source_type, source, camera=None):
        return self.jpeg

    async def close(self):
        pass


@requires_reader
def test_a_turned_counter_is_read_with_its_region_straightened(settings):
    camera = TurnedCounter()
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        roi = camera.roi
        reading = {"mode": "counter", "display": "counter", "digits": 7}
        preview = {"source_type": "http", "source": "http://fake", "roi": roi}
        read = client.post("/api/v1/preview/read", json={**preview, "reading": {**reading, "straighten": True}}).json()
        assert read["text"] == "0089932"
        boxed = client.post(
            "/api/v1/preview/read", json={**preview, "reading": {**reading, "straighten": False}}
        ).json()
        assert boxed["text"] != "0089932"  # the bounding box of a turned counter cannot be read

        # A new reading sensor straightens; one saved before it was offered does not.
        body = {"name": "Meter", "kind": "reading", "source_type": "http", "source": "http://fake", "roi": roi}
        made = client.post("/api/v1/sensors", json={**body, "reading": reading}).json()
        assert made["reading"]["straighten"] is True
        assert client.get("/api/v1/config").json()["reading_defaults"]["straighten"] is True
        assert merge_reading({"mode": "counter"})["straighten"] is False
        # It reads the turned counter, and History cuts its frame straightened, as it was read.
        history = f"/api/v1/history?sensor={made['id']}"
        assert wait_for(lambda: client.get(history).json()["items"], timeout=60)
        rows = client.get(history).json()["items"]
        assert rows[0]["probs"]["straighten"] is True and rows[0]["probs"]["text"] == "0089932"
        region = Image.open(io.BytesIO(client.get(f"/api/v1/history/{rows[0]['id']}/image?size=region").content))
        assert region.width > region.height  # the counter upright: wider than tall
        # The export holds it straightened too, with the margin around it and the region placed in it.
        export = client.get(f"/api/v1/sensors/{made['id']}/reading-export").content
        with zipfile.ZipFile(io.BytesIO(export)) as archive:
            entry = json.loads(archive.read("readings.json"))["readings"][0]
            cut = Image.open(archive.open(entry["file"]))
        left, top, right, bottom = entry["box"]
        assert entry["straightened"] is True and 0 < left < right < cut.width and 0 < top < bottom < cut.height
        assert (right - left, bottom - top) == region.size


@requires_reader
@pytest.mark.parametrize("angle", [0.0, 125.0])
def test_a_counter_seen_at_an_angle_is_read_with_its_region_straightened(settings, angle):
    camera = TurnedCounter(angle, tilt=0.45)  # the far end of the picture about half as wide
    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.grabber = camera
        reading = {"mode": "counter", "display": "counter", "digits": 7, "straighten": True}
        preview = {"source_type": "http", "source": "http://fake", "roi": camera.roi, "reading": reading}
        assert client.post("/api/v1/preview/read", json=preview).json()["text"] == "0089932"
