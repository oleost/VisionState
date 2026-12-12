"""Gauges: the needle reader's long-needle path (dials.read_long_needle, docs/GAUGE_PLAN.md)."""

import pytest
from PIL import Image

from visionstate import dials
from visionstate.settings import GAUGE, READING

from .conftest import ASSETS
from .displays import GAUGE_DRAG, GAUGE_STYLES, gauge_cut, render_gauge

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
