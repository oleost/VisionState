"""A second look at a counter reading that was rejected (docs/SCOPE.md §5).

Where a region's edges lie by a few hundredths of its height decides whether a blurred or misted 9 is
read as a 9 or as an 8, and no one place of them is right for every picture. So the same picture is
read again with each edge moved a little, and what those looks agree on is the reading, if it fits the
last value. The last value only says which answers are possible: a look counts with what it read by
itself, at the sensor's own threshold, so a digit nobody can see is never filled in.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from PIL import Image

from .. import imaging, readers
from ..settings import READING, extra_digits, value_decimals
from .logic import reading_verdict


@dataclass(frozen=True)
class Look:
    """One more reading of the picture: what was read, the image the reader used, and the region and
    settings it was read with."""

    text: readers.Text
    used: Image.Image
    roi: dict
    reading: dict


def worth_it(settings: dict, reason: str | None, last: float | None, limit: float | None) -> bool:
    """Whether a rejected reading gets a second look: a counter read by a wheel reader (its display is
    read in several ways as it is) that was unsure or did not fit, with a last value and a limit to
    check the looks against."""
    return (
        settings["mode"] == "counter"
        and readers.uses_wheels(settings)
        and reason in READING["second_look_reasons"]
        and last is not None
        and limit is not None
    )


def moved_regions(image: Image.Image, roi: dict | None, reading: dict) -> list[tuple[dict, dict]]:
    """The region with one edge moved at a time, in and out by ``READING["second_look_shift"]`` of its
    height, and the settings to read each with. The pointer dials stay where they are on the meter:
    they are placed in units of the region, so they are worked out again for each. A region that would
    reach beyond the picture is left out."""
    straightened = bool(reading.get("straighten")) and imaging.region_corners(roi) is not None
    flat = imaging.reading_plane(image, roi, straightened) if roi else None
    if flat is None:
        return []
    shift = READING["second_look_shift"] * flat.height
    out = []
    for edge in range(4):
        for by in (-shift, shift):
            box = [0.0, 0.0, float(flat.width), float(flat.height)]
            box[edge] += by
            moved = _region(image, flat, box, straightened)
            if moved is not None:
                out.append((moved, {**reading, "dials": _dials(image, flat, box, moved, reading, straightened)}))
    return out


def _region(image: Image.Image, flat: imaging.Plane, box: list[float], straightened: bool) -> dict | None:
    """The part ``box`` (x1, y1, x2, y2 in pixels) of a region's plane as a region of the picture."""
    x0, y0, x1, y1 = box
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    width, height = image.size
    corners = [flat.to_image(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    points = [[x / width, y / height] for x, y in corners]
    if not all(0 <= c <= 1 for point in points for c in point):
        return None
    if straightened:
        return imaging.normalise_roi({"points": points})
    (left, top), _, (right, bottom), _ = points
    return imaging.normalise_roi({"x": left, "y": top, "w": right - left, "h": bottom - top})


def _dials(
    image: Image.Image, flat: imaging.Plane, box: list[float], moved: dict, reading: dict, straightened: bool
) -> list[dict]:
    """The pointer dials (``reading["dials"]``) in units of the moved region."""
    placed = reading.get("dials") or []
    plane = imaging.reading_plane(image, moved, straightened) if placed else None
    if plane is None:
        return []
    x0, y0, x1, y1 = box
    # The moved region's own plane may be drawn a little wider or higher than the part it is.
    across, down = plane.width / (x1 - x0) / plane.height, 1 / (y1 - y0)
    unit = flat.height
    return [
        {
            **dial,
            "x": round((dial["x"] * unit - x0) * across, 4),
            "y": round((dial["y"] * unit - y0) * down, 4),
            "r": round(dial["r"] * unit * math.sqrt(across * down), 4),
        }
        for dial in placed
    ]


def agreed(
    looks: Sequence[Look], last: float, threshold: float, settings: dict, limit: float | None
) -> tuple[Look, float, bool] | None:
    """The look whose reading is taken, its value and whether it is "settling" (logic.reading_verdict),
    or None when the reading stays rejected.

    Counted are the looks that would pass as readings of their own: at least
    ``READING["second_look_agree"]`` of them, all with the same value (but for the last digit, which
    jitters as between two readings: then the lowest, a counter never goes back), and more than there
    are sure looks that do not fit the last value. Those say that the last value may be the wrong one:
    that is for a person to answer in Review. A look whose last wheel the last value decides
    (readers.settle_turning_wheel) says nothing, for or against: it can not confirm that value.
    """
    fits: list[tuple[float, Look, bool]] = []
    against = 0
    for look in looks:
        text = readers.settle_turning_wheel(look.text, last, settings)
        if text != look.text:
            continue  # the last value chose its last wheel: it can not confirm that value
        value = readers.parse(text.text, settings)
        reason, settling = reading_verdict(text, value, last, threshold, settings, limit)
        if reason is None and value is not None:
            fits.append((value, replace(look, text=text), settling))
        elif text.score >= threshold:
            against += 1
    if len(fits) < READING["second_look_agree"] or len(fits) <= against:
        return None
    jitter = READING["settle_steps_fine"] if extra_digits(settings) else 1
    values = [value for value, _, _ in fits]
    if (max(values) - min(values)) * 10 ** value_decimals(settings) > jitter + 1e-3:
        return None
    value, look, settling = min(fits, key=lambda fit: (fit[0], -fit[1].text.score))
    details = {
        **(look.text.details or {}),
        # Kept with the reading: where it was read, so the history and an export show that.
        "roi": look.roi,
        **({"dials": look.reading["dials"]} if look.reading.get("dials") else {}),
        "second_look": {"looks": len(looks), "agreed": len(fits), "against": against},
    }
    return replace(look, text=replace(look.text, details=details)), value, settling
