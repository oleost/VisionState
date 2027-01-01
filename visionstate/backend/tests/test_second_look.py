"""A rejected counter reading gets a second look: the same picture read again with its region moved a
little (engine/second_look.py)."""

import asyncio
from unittest.mock import AsyncMock

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

from visionstate import dials, imaging, readers
from visionstate.db import Prediction
from visionstate.engine import second_look
from visionstate.settings import READING, merge_reading

from .displays import render_meter, turned_meter
from .test_engine_loops import add_sensor, runtime  # noqa: F401 - the fixture

ROI = {"x": 0.2, "y": 0.3, "w": 0.5, "h": 0.1}
FOUR = [{"x": 4.0 - k, "y": 3.0, "r": 0.7, "ccw": False} for k in range(4)]
WHEELS = {"mode": "counter", "display": "counter", "counter_reader": "wheels", "digits": 5, "decimals": 0}
METER = merge_reading({**WHEELS, "dials": FOUR})  # five wheels and four pointer dials: 1293.7504
PLAIN = merge_reading({**WHEELS, "decimals": 3})  # wheels alone: 12.345
SURE, UNSURE = 0.9, 0.5


def look(text: str, score: float = SURE, **details) -> second_look.Look:
    return second_look.Look(readers.Text(text, score, details), Image.new("RGB", (4, 4)), ROI, {"dials": []})


def agreed(looks: list[second_look.Look], last: float = 1293.7504, settings: dict = METER, limit: float = 0.4):
    found = second_look.agreed(looks, last, 0.7, settings, limit)
    return None if found is None else (found[0].text.text, round(found[1], 4), found[2])


@pytest.mark.parametrize("angle, tilt", [(0, 0), (20, 0.2), (180, 0), (125, 0.4)])
def test_the_dials_stay_on_the_meter_when_the_region_moves(angle, tilt):
    image, roi, placed = turned_meter(187.3465, angle, tilt)
    reading = merge_reading({**WHEELS, "dials": placed, "straighten": True})

    def on_the_picture(region: dict, settings: dict) -> np.ndarray:
        """Each dial's centre and the right of its rim, in the picture's pixels."""
        flat = imaging.reading_plane(image, region, True)
        assert flat is not None
        unit = flat.height
        spots = [(d["x"] + side * d["r"], d["y"]) for d in settings["dials"] for side in (0, 1)]
        return np.array([flat.to_image(x * unit, y * unit) for x, y in spots])

    placed_at = on_the_picture(roi, reading)
    first = [n.position for n in dials.read_needles(image, roi, reading, True)]
    moved = second_look.moved_regions(image, roi, reading)
    assert len(moved) == 8
    for region, settings in moved:
        assert region != roi and settings["digits"] == 5
        assert np.abs(on_the_picture(region, settings) - placed_at).max() < 1.0  # a dial is about 180 px wide
        seen = [n.position for n in dials.read_needles(image, region, settings, True)]
        for a, b in zip(first, seen, strict=True):
            assert a is not None and b is not None and abs((a - b + 5) % 10 - 5) < 0.1, (first, seen)


@pytest.mark.parametrize("straighten", [True, False])
def test_each_edge_moves_in_and_out(straighten):
    image, roi, placed = render_meter(187.3465)
    reading = merge_reading({**WHEELS, "dials": placed, "straighten": straighten})
    shift = READING["second_look_shift"] * roi["h"] * image.height
    size = np.array([image.width, image.height] * 2)
    edges = lambda r: np.array([r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]]) * size  # noqa: E731
    moves = [edges(region) - edges(roi) for region, _ in second_look.moved_regions(image, roi, reading)]
    for k, move in enumerate(moves):
        expected = np.zeros(4)
        expected[k // 2] = shift if k % 2 else -shift
        assert np.abs(move - expected).max() < 0.2, (k, move)  # regions are stored to four decimals


def test_a_region_is_not_moved_out_of_the_picture():
    image = Image.new("RGB", (400, 200))
    at_the_edge = {"x": 0.0, "y": 0.2, "w": 0.5, "h": 0.2}
    assert len(second_look.moved_regions(image, at_the_edge, PLAIN)) == 7
    assert second_look.moved_regions(image, None, PLAIN) == []  # the whole picture
    on_a_line = {"points": [[0.1, 0.1], [0.5, 0.1], [0.9, 0.1], [0.5, 0.5]]}
    assert len(second_look.moved_regions(image, on_a_line, PLAIN)) <= 8  # no crash


def test_a_point_of_the_plane_goes_to_the_image_and_back():
    image, roi, _ = turned_meter(187.3465, 30, 0.3)
    flat = imaging.reading_plane(image, roi, True)
    assert flat is not None
    for point in ((0.0, 0.0), (12.5, 40.0), (-30.0, 90.0)):
        assert flat.from_image(*flat.to_image(*point)) == pytest.approx(point, abs=1e-6)


def test_looks_that_agree_and_fit_are_the_reading():
    misread = look("012837680")  # a 9 taken for an 8
    assert agreed([look("012937680"), look("012937680"), misread]) == ("012937680", 1293.768, False)
    # One is not enough, nor are unsure ones, and what they agree on must fit the last value.
    assert agreed([look("012937680"), misread]) is None
    assert agreed([look("012937680"), look("012937680", UNSURE)]) is None
    assert agreed([misread, misread, misread]) is None
    assert agreed([look("012947680")] * 5) is None  # over the limit, however many agree
    assert agreed([]) is None


def test_looks_that_read_two_values_settle_nothing():
    assert agreed([look("012937680")] * 2 + [look("012938680")] * 3) is None


def test_as_many_sure_looks_that_do_not_fit_say_the_last_value_may_be_wrong():
    fits, other = look("012937680"), look("012837680")
    assert agreed([fits] * 3 + [other] * 2) == ("012937680", 1293.768, False)
    assert agreed([fits] * 2 + [other] * 2) is None
    assert agreed([fits] * 2 + [look("012837680", UNSURE)] * 6) is not None  # unsure ones say nothing


def test_a_look_the_last_value_decided_does_not_confirm_it():
    """A last wheel on a clean digit with the ×0.1 dial nearly round is read by the last value
    (readers.settle_turning_wheel): on a last value one too high, that read its own mistake back."""
    rows = [{"top": [[place, 1.0]]} for place in (0.0, 1.0, 2.0, 9.0, 4.0)]
    wheels = {"shift": 0.0, "value": 12939500.0, "per_wheel": rows}
    undecided = look("012939500", wheels=wheels)  # 1293.95, or 1294.95 with a wheel that stands on its 4
    last = 1294.95
    assert readers.parse(readers.settle_turning_wheel(undecided.text, last, METER).text, METER) == last
    assert agreed([undecided] * 8, last) is None
    assert agreed([undecided] * 6 + [look("012949500")] * 2, last) == ("012949500", 1294.95, False)


def test_of_values_a_jitter_apart_the_lowest_is_taken():
    assert agreed([look("012937682"), look("012937680"), look("012937681")]) == ("012937680", 1293.768, False)
    assert agreed([look("012937683"), look("012937680")]) is None
    assert agreed([look("12346"), look("12345")], 12.3, PLAIN) == ("12345", 12.345, False)
    # A step under the last value is the last digit settling: the value stays.
    assert agreed([look("012937503"), look("012937504")]) == ("012937503", 1293.7503, True)


def test_the_look_taken_says_where_it_was_read():
    sharper = second_look.Look(readers.Text("012937680", 0.95), Image.new("RGB", (4, 4)), {"x": 0.1}, {"dials": FOUR})
    found = second_look.agreed([look("012937680"), sharper, look("012837680")], 1293.7504, 0.7, METER, 0.4)
    assert found is not None and found[0].text.score == 0.95
    assert found[0].text.details == {
        "roi": {"x": 0.1},
        "dials": FOUR,
        "second_look": {"looks": 3, "agreed": 2, "against": 1},
    }


def test_which_readings_get_a_second_look():
    assert second_look.worth_it(METER, "unsure", 1293.0, 0.4)
    assert second_look.worth_it(PLAIN, "went down", 12.0, 0.4)
    assert second_look.worth_it(PLAIN, "changed too much", 12.0, 0.4)
    assert not second_look.worth_it(METER, None, 1293.0, 0.4)  # accepted
    assert not second_look.worth_it(METER, "unsure", None, 0.4)  # nothing to check it against
    assert not second_look.worth_it(METER, "unsure", 1293.0, None)  # no limit
    assert not second_look.worth_it(merge_reading({**WHEELS, "counter_reader": "ocr"}), "unsure", 1.0, 0.4)
    assert not second_look.worth_it(merge_reading({"mode": "value", "display": "lcd"}), "unsure", 1.0, 0.4)


def check(rt, first: tuple[str, float], looks: list[tuple[str, float]] | Exception):
    """One check of a meter last at 1293.7504: ``first`` is read in its own region, ``looks`` in turn
    in the moved ones. Returns what the sensor shows, its value, its newest history row and how
    often the picture was read."""
    reading = {**METER, "change_limit": "fixed", "max_rate": 100.0}
    sensor_id = add_sensor(rt, "reading", reading)
    cfg = rt.load_sensor(sensor_id)
    cfg.roi = ROI
    rt._send, rt.publish_review_count = AsyncMock(), AsyncMock()
    rt._camera_changed = AsyncMock(return_value=False)
    calls = []

    async def read_number(image, roi, settings, ahead=None, rest=0):
        calls.append(roi)
        if roi == ROI:
            text, score = first
        elif isinstance(looks, Exception):
            raise looks
        else:
            text, score = looks[(len(calls) - 2) % len(looks)]
        return readers.Text(text, score, {"reader": "wheels-v3"}), image

    rt.read_number = read_number

    async def run():
        live = rt.live_state(sensor_id)
        live.reading_restored, live.reading_mode = True, "counter"
        live.debouncer.published = "1293.7504"
        live.watch.seen_at = live.watch.accepted_at = 1.0  # not seen since long ago: room for the rise
        await rt._run_reading(cfg, Image.new("RGB", (640, 480)))
        return live

    live = asyncio.run(run())
    with rt.db.session() as s:
        row = s.scalars(select(Prediction).order_by(Prediction.id.desc())).first()
        kept = (row.published_key, row.review_reason, row.probs) if row else None
    return live.reading, live.debouncer.published, kept, len(calls)


def test_a_misread_wheel_is_read_right_at_the_second_look(runtime):  # noqa: F811
    shown, value, kept, calls = check(
        runtime, ("012837680", 0.87), [("012937680", 0.8), ("012837680", 0.75), ("012937680", 0.9)]
    )
    assert calls == 9 and value == "1293.7680"
    assert shown["reason"] is None and shown["text"] == "012937680" and shown["score"] == 0.9
    published, review, probs = kept
    assert published == "1293.7680" and review is None  # nothing to ask
    assert probs["reason"] is None and probs["roi"] != ROI
    assert probs["second_look"] == {"looks": 8, "agreed": 5, "against": 3}


def test_a_reading_the_looks_do_not_agree_on_stays_rejected(runtime):  # noqa: F811
    shown, value, kept, calls = check(runtime, ("012837680", 0.87), [("012837680", 0.8), ("012937680", 0.4)])
    assert calls == 9 and value == "1293.7504"
    assert shown["reason"] == "went down" and shown["text"] == "012837680"
    published, review, probs = kept
    assert published is None and review == "rejected"
    assert probs["roi"] == ROI and "second_look" not in probs


def test_an_accepted_reading_is_read_once(runtime):  # noqa: F811
    shown, value, _, calls = check(runtime, ("012937680", 0.8), [("012837680", 0.9)])
    assert calls == 1 and value == "1293.7680" and shown["reason"] is None


def test_a_second_look_that_fails_leaves_the_reading_rejected(runtime):  # noqa: F811
    shown, value, _, calls = check(runtime, ("012937680", 0.5), RuntimeError("out of memory"))
    assert calls == 2 and value == "1293.7504" and shown["reason"] == "unsure"
