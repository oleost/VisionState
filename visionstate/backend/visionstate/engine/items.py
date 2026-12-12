"""The parts a reading sensor reads in one picture (docs/READINGS_PLAN.md §8): its own reading and
each of its items. An item is a box in the plane of the sensor's region; its four corners in the
picture are a region of its own, read straightened by the same checks as the sensor's own
(engine/reading.py), with its own settings, entities, history and Review."""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image

from .. import imaging
from ..mqtt import item_topics, topics
from ..settings import GAUGE, READING_KEY, merge_item
from .state import ItemLive, LiveState, SensorConfig


@dataclass(frozen=True)
class Part:
    """One reading of a check: the sensor's own (``item`` None) or one of its items."""

    key: str  # the history rows' state key: settings.READING_KEY, or the item's key
    settings: dict  # its reading settings (an item's: settings.merge_item)
    roi: dict | None  # the region it is read in
    state: LiveState | ItemLive  # what its checks keep between them (the same fields)
    topics: dict[str, str]
    threshold: float
    debounce: int
    item: dict | None = None

    @property
    def name(self) -> str:
        return (self.item.get("name") or self.key) if self.item else ""


def item_threshold(item: dict, sensor_threshold: float) -> float:
    """The confidence an item's reading needs: its own, else the sensor's (GAUGE["threshold"] for a gauge)."""
    if item.get("threshold") is not None:
        return float(item["threshold"])
    return GAUGE["threshold"] if item.get("display") == "gauge" else sensor_threshold


def item_roi(flat: imaging.Plane, size: tuple[int, int], box: dict) -> dict | None:
    """The region of an item in the picture of ``size``: the corners of its ``box`` (units of the
    region's height, from the plane's top-left corner), top edge first, as shares of the picture."""
    unit, (width, height) = flat.height, size
    corners = [
        flat.to_image((box["x"] + dx * box["w"]) * unit, (box["y"] + dy * box["h"]) * unit)
        for dx, dy in ((0, 0), (1, 0), (1, 1), (0, 1))
    ]
    return imaging.normalise_roi({"points": [[x / width, y / height] for x, y in corners]})


def item_rois(image: Image.Image, roi: dict | None, straightened: bool, items: list[dict]) -> dict[str, dict | None]:
    """Every item's region in ``image``, by key (in a thread: it works out the plane)."""
    flat = imaging.reading_plane(image, roi, straightened)
    if flat is None:
        return {}
    return {item["key"]: item_roi(flat, image.size, item["box"]) for item in items if item.get("box")}


def own_part(cfg: SensorConfig, live: LiveState) -> Part:
    return Part(READING_KEY, cfg.reading, cfg.roi, live, topics(cfg.slug), cfg.threshold, cfg.debounce)


def item_part(cfg: SensorConfig, live: LiveState, item: dict, roi: dict | None) -> Part:
    key = item["key"]
    state = live.items.setdefault(key, ItemLive())
    settings = merge_item(item)
    threshold = item_threshold(settings, cfg.threshold)
    return Part(key, settings, roi, state, item_topics(cfg.slug, key), threshold, cfg.debounce, item)
