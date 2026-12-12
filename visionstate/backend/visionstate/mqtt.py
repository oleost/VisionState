"""MQTT bridge: Home Assistant discovery, state publishing and command handling."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

import httpx

from .settings import (
    APP_SLUG,
    HA_DEVICE_CLASS_UNITS,
    HA_ENTITIES_NOT_BY_DEFAULT,
    KIND_OBJECTS,
    KIND_READING,
    KIND_SOUND,
    KIND_STATES,
    PLATE_EVENTS,
    READING_PROBLEMS,
    READING_RATE_UNITS,
    RUNTIME,
    SUPERVISOR_URL,
    UNKNOWN_STATE,
    VERSION,
    Settings,
    merge_item,
    merge_reading,
    value_decimals,
)

log = logging.getLogger(__name__)

BRIDGE_AVAILABILITY = f"{APP_SLUG}/status"
ONLINE, OFFLINE = "online", "offline"
SNAPSHOT_SUFFIX = "_snapshot"  # the entity of an object's snapshot: "<key>_snapshot"
IDENTIFIED_SUFFIX = "_identified"  # a car's "identified by" entity: "<key>_identified"
# Its states: how the car is known in the last check, or not there.
IDENTIFIED_STATES = ("plate_and_look", "plate", "look", "none")


def topics(slug: str) -> dict[str, str]:
    """The MQTT topics of a sensor's values and commands (object classes: ``object_topics``).

    Never rename one once released: Home Assistant's entities are bound to them.
    """
    base = f"{APP_SLUG}/{slug}"
    return {
        "state": f"{base}/state",
        "attributes": f"{base}/attributes",
        "confidence": f"{base}/confidence",
        "image": f"{base}/image",
        "availability": f"{base}/availability",
        "classify": f"{base}/classify/set",  # commands: COMMAND_TOPICS
        "enabled_set": f"{base}/enabled/set",
        "enabled": f"{base}/enabled",
        # reading sensors: diagnostic entities (off by default in Home Assistant)
        "raw": f"{base}/raw",
        "problem": f"{base}/problem",
        "accepted": f"{base}/accepted",
        "rate": f"{base}/rate",
        "reader_image": f"{base}/reader_image",
        # turning dials: whether it turns
        "running": f"{base}/running",
        # object sensors that read licence plates: an event per car of the household or unknown plate
        "plate": f"{base}/plate",
    }


COMMAND_TOPICS = ("classify", "enabled_set")  # topics(): what Home Assistant sends to us
# The ids of a sensor's own entities (entity_options, sensor.off()): no object class, own label,
# person, car or sound may have one of them as its key, or the two would be one option.
SENSOR_ENTITY_IDS = frozenset({"state", "confidence", "frame", "classify", "enabled", "plate"})


def object_entity_ids(key: str) -> set[str]:
    """The ids of the entities one object class (or own label, person, car) of an object sensor has."""
    return {key, f"{key}_count", f"{key}{SNAPSHOT_SUFFIX}", f"{key}{IDENTIFIED_SUFFIX}"}


def key_clashes(key: str, taken: set[str], objects: bool = True) -> bool:
    """Whether a new key would share an entity id with a sensor's own entities or with the keys
    ``taken``: an own label "Car count" (``car_count``) is the car's count; ``objects``: the keys are
    objects' (with their count, snapshot and "identified by"), else sounds' (one entity each)."""
    forms = object_entity_ids if objects else (lambda k: {k})
    used = set(SENSOR_ENTITY_IDS).union(*(forms(k) for k in taken))
    return bool(forms(key) & used)


def object_topics(slug: str, key: str) -> dict[str, str]:
    """Topics of one object class of an object sensor."""
    base = f"{APP_SLUG}/{slug}/objects/{key}"
    return {
        "state": f"{base}/state",
        "count": f"{base}/count",
        "attributes": f"{base}/attributes",
        "snapshot": f"{base}/snapshot",
        "identified": f"{base}/identified",  # a car of the household: by its plate, its look or both
    }


# An item of a reading sensor (docs/READINGS_PLAN.md §8): its value is the entity "<key>", its
# diagnostics "<key>_<diagnostic>" (off by default, as the sensor's own), and as the sensor's own a
# counter's rate "<key>_rate" and a turning dial's running "<key>_running" (ITEM_EXTRAS).
ITEM_DIAGNOSTICS = {
    "raw": "Raw reading",
    "problem": "Problem",
    "accepted": "Accepted (24 h)",
    "reader_image": "Reader image",
}
ITEM_EXTRAS = {"rate": ("counter", "Rate"), "running": ("flow", "Running")}  # entity: (the mode, its name)


def item_topics(slug: str, key: str) -> dict[str, str]:
    """Topics of one item of a reading sensor (READING_DEFAULTS["items"])."""
    base = f"{APP_SLUG}/{slug}/items/{key}"
    return {
        "state": f"{base}/state",
        "attributes": f"{base}/attributes",
        "raw": f"{base}/raw",
        "problem": f"{base}/problem",
        "accepted": f"{base}/accepted",
        "reader_image": f"{base}/reader_image",
        "rate": f"{base}/rate",
        "running": f"{base}/running",
    }


def reading_item_ids(key: str) -> set[str]:
    """The ids of the entities one item of a reading sensor has."""
    return {key, *(f"{key}_{d}" for d in (*ITEM_DIAGNOSTICS, *ITEM_EXTRAS))}


def item_key_clashes(key: str, taken: set[str]) -> bool:
    """Whether a new item's key would share an entity id with its sensor's own entities or with the
    items ``taken`` (an item "Oil" beside one "Oil raw")."""
    from .settings import READING_ITEM_RESERVED

    used = set(READING_ITEM_RESERVED).union(*(reading_item_ids(k) for k in taken))
    return key in READING_ITEM_RESERVED or bool(reading_item_ids(key) & used)


def sound_topics(slug: str, key: str) -> dict[str, str]:
    """Topics of one sound of a sound sensor."""
    base = f"{APP_SLUG}/{slug}/sounds/{key}"
    return {"state": f"{base}/state"}


@dataclass
class SensorDescriptor:
    slug: str
    name: str
    state_keys: list[str]
    kind: str = KIND_STATES
    objects: list[tuple[str, str, str]] = field(default_factory=list)  # (key, display name, icon) per class
    reading: dict | None = None  # reading sensors: settings.READING_DEFAULTS merged
    entity_prefix: bool = False  # see db.Sensor.entity_prefix
    in_ha: bool = True  # see db.Sensor.in_ha
    chosen: dict[str, bool] | None = field(default_factory=dict)  # see db.Sensor.ha_entities

    # sound sensors: (key, display name, icon, device class) per sound
    sounds: list[tuple[str, str, str, str]] = field(default_factory=list)
    plates: bool = False  # object sensors that read licence plates: the plate event entity
    cars: list[str] = field(default_factory=list)  # ...and the household's cars: how each was known

    def entity_on(self, entity: str, default: bool) -> bool:
        """Whether an optional entity exists in Home Assistant. Not settled yet (None): those it had
        before they could be chosen stay, a snapshot is new."""
        if self.chosen is None:
            return not entity.endswith(SNAPSHOT_SUFFIX)
        return self.chosen.get(entity, default)

    def off(self) -> set[str]:
        """The optional entities that do not exist in Home Assistant."""
        return {o["id"] for o in entity_options(self) if not self.entity_on(o["id"], o["default"])}


def discovery_messages(prefix: str, sensor: SensorDescriptor) -> list[tuple[str, dict]]:
    """Home Assistant MQTT discovery configs for one sensor: one device, its entities.

    The entities of its kind (``_state_entities``, ``_object_entities``, ``_reading_entities``,
    ``_sound_entities``), then those every sensor has: the last frame, "check now" and the pause
    switch (a sound sensor listens all the time and has no frame: only the pause switch). Unique IDs
    and topics are never changed once released: Home Assistant's entities are bound to them.
    Only what the sensor's Home Assistant tab keeps (``entity_options``).
    """
    if not sensor.in_ha:
        return []
    d = _Discovery(prefix, sensor)
    pause = {
        "name": "Enabled",
        **d.suggest("switch", "enabled"),
        "command_topic": d.t["enabled_set"],
        "state_topic": d.t["enabled"],
        "payload_on": "ON",
        "payload_off": "OFF",
        "entity_category": "config",
        **d.bridge_only,
    }
    if sensor.kind == KIND_SOUND:
        off = sensor.off()
        return [(t, p) for t, p in _sound_entities(d) if t.rsplit("/", 2)[-2] not in off] + [
            d.config("switch", "enabled", pause)
        ]
    if sensor.kind == KIND_READING:
        kind_specific = _reading_entities(d)
    elif sensor.kind == KIND_OBJECTS:
        kind_specific = _object_entities(d)
    else:
        kind_specific = _state_entities(d)
    check_now = {KIND_OBJECTS: "Detect now", KIND_READING: "Read now"}.get(sensor.kind, "Classify now")
    frame = {
        "name": "Last frame",
        **d.suggest("image", "frame"),
        "image_topic": d.t["image"],
        "content_type": "image/jpeg",
        **d.with_camera,
    }
    button = {
        "name": check_now,
        **d.suggest("button", "classify"),
        "command_topic": d.t["classify"],
        "payload_press": "PRESS",
        "icon": "mdi:camera-iris",
        **d.bridge_only,
    }
    off = sensor.off()
    messages = [
        *kind_specific,
        d.config("image", "frame", frame),
        d.config("button", "classify", button),
        d.config("switch", "enabled", pause),
    ]
    # The topic is <prefix>/<component>/<node>/<entity>/config.
    return [(topic, payload) for topic, payload in messages if topic.rsplit("/", 2)[-2] not in off]


def entity_options(sensor: SensorDescriptor) -> list[dict]:
    """The entities that can be chosen on a sensor's Home Assistant tab. ``object``: the class or own
    label it belongs to, ``column``: what it is of that object; ``default``: on unless chosen."""
    options: list[dict] = []
    if sensor.kind == KIND_SOUND:
        return [{"id": key, "name": name, "default": True} for key, name, _icon, _class in sensor.sounds]
    if sensor.kind == KIND_OBJECTS:
        for key, name, _icon in sensor.objects:
            options += [
                {"id": key, "object": name, "column": "detected", "name": name, "default": True},
                {"id": f"{key}_count", "object": name, "column": "count", "name": f"{name} count", "default": True},
                {
                    "id": f"{key}{SNAPSHOT_SUFFIX}",
                    "object": name,
                    "column": "snapshot",
                    "name": f"{name} snapshot",
                    "default": False,
                },
            ]
            if key in sensor.cars:
                options.append(
                    {
                        "id": f"{key}{IDENTIFIED_SUFFIX}",
                        "object": name,
                        "column": "identified",
                        "name": f"{name} identified by",
                        "default": True,
                    }
                )
        if sensor.plates:
            options.append({"id": "plate", "name": "Licence plate", "default": True})
    else:
        options.append({"id": "confidence", "name": "Confidence", "default": True})
    options.append({"id": "frame", "name": "Last frame", "default": True})
    if sensor.kind == KIND_READING:
        diagnostics = {
            "raw": "Raw reading",
            "problem": "Problem",
            "accepted": "Accepted (24 h)",
            "reader_image": "Reader image",
        }
        mode = merge_reading(sensor.reading)["mode"]
        if mode == "counter":
            diagnostics["rate"] = "Rate"
        if mode == "flow":
            options.append({"id": "running", "name": "Running", "default": True})
        options += [
            {"id": key, "name": name, "default": key not in HA_ENTITIES_NOT_BY_DEFAULT}
            for key, name in diagnostics.items()
        ]
        for item in merge_reading(sensor.reading)["items"]:
            key, name = item["key"], item.get("name") or item["key"]
            options.append({"id": key, "object": name, "column": "value", "name": name, "default": True})
            mode = merge_item(item)["mode"]
            options += [
                {
                    "id": f"{key}_{e}",
                    "object": name,
                    "column": e,
                    "name": f"{name} {label.lower()}",
                    "default": e != "rate",
                }
                for e, (extra_mode, label) in ITEM_EXTRAS.items()
                if mode == extra_mode
            ]
            options += [
                {
                    "id": f"{key}_{d}",
                    "object": name,
                    "column": d,
                    "name": f"{name} {label[0].lower()}{label[1:]}",
                    "default": d not in HA_ENTITIES_NOT_BY_DEFAULT,
                }
                for d, label in ITEM_DIAGNOSTICS.items()
            ]
    return options


def _value_topics(payload: dict) -> set[str]:
    """The topics an entity's discovery config sends values on (not the ones it takes commands on:
    an empty message there would be a command to ourselves)."""
    return {value for key, value in payload.items() if key.endswith("_topic") and key != "command_topic"}


def muted_topics(sensor: SensorDescriptor) -> set[str]:
    """The value topics of the entities a sensor does not have in Home Assistant (nothing is sent
    there), without those it shares with an entity it has."""
    everything = replace(sensor, in_ha=True, chosen={option["id"]: True for option in entity_options(sensor)})
    kept = {t for _, payload in discovery_messages("", sensor) for t in _value_topics(payload)}
    return {t for _, payload in discovery_messages("", everything) for t in _value_topics(payload)} - kept


class _Discovery:
    """What every discovery config of one sensor shares: its device, topics and availability."""

    def __init__(self, prefix: str, sensor: SensorDescriptor):
        self.prefix, self.sensor = prefix, sensor
        self.t = topics(sensor.slug)
        self.uid = f"{APP_SLUG}_{sensor.slug}"
        models = {KIND_OBJECTS: "Object sensor", KIND_READING: "Reading sensor", KIND_SOUND: "Sound sensor"}
        self.device = {
            "identifiers": [self.uid],
            "name": sensor.name,
            "manufacturer": "VisionState",
            "model": models.get(sensor.kind, "Image state sensor"),
            "sw_version": VERSION,
        }
        # Commands work while the app runs; values only while the camera delivers too.
        self.bridge_only = {"availability": [{"topic": BRIDGE_AVAILABILITY}]}
        self.with_camera = {
            "availability": [{"topic": BRIDGE_AVAILABILITY}, {"topic": self.t["availability"]}],
            "availability_mode": "all",
        }

    def suggest(self, component: str, object_id: str | None = None) -> dict:
        """The entity ID to suggest for a new entity (``object_id`` None: the sensor's main one).

        Older sensors keep suggesting their "visionstate_" IDs (an entity that comes back, e.g. a
        deselected object class, gets the same ID again); newer ones let Home Assistant name the
        entities after the device and the entity, like other integrations. Either way Home
        Assistant only uses it when it first creates an entity.
        """
        if not self.sensor.entity_prefix:
            return {}
        suffix = f"_{object_id}" if object_id else ""
        return {"default_entity_id": f"{component}.{self.uid}{suffix}"}

    def config(self, component: str, object_id: str, payload: dict) -> tuple[str, dict]:
        """One entity's discovery topic and config."""
        payload = {"unique_id": f"{self.uid}_{object_id}", "device": self.device, **payload}
        return f"{self.prefix}/{component}/{self.uid}/{object_id}/config", payload

    def confidence(self) -> tuple[str, dict]:
        """The confidence of the last check, in % (state and reading sensors)."""
        payload = {
            "name": "Confidence",
            **self.suggest("sensor", "confidence"),
            "state_topic": self.t["confidence"],
            "unit_of_measurement": "%",
            "state_class": "measurement",
            "entity_category": "diagnostic",
            "icon": "mdi:percent-circle-outline",
            **self.with_camera,
        }
        return self.config("sensor", "confidence", payload)


def _state_entities(d: _Discovery) -> list[tuple[str, dict]]:
    """A state sensor: its state (one of its keys, or unknown) and the confidence."""
    state = {
        "name": None,
        **d.suggest("sensor"),
        "state_topic": d.t["state"],
        "json_attributes_topic": d.t["attributes"],
        "device_class": "enum",
        "options": [*d.sensor.state_keys, UNKNOWN_STATE],
        "icon": "mdi:eye-check-outline",
        **d.with_camera,
    }
    return [d.config("sensor", "state", state), d.confidence()]


def _object_entities(d: _Discovery) -> list[tuple[str, dict]]:
    """An object sensor: per class and own label, whether it is there (on/off) and how many."""
    entities = []
    for key, name, icon in d.sensor.objects:
        ot = object_topics(d.sensor.slug, key)
        present = {
            "name": name,
            **d.suggest("binary_sensor", key),
            "state_topic": ot["state"],
            "json_attributes_topic": ot["attributes"],
            "payload_on": "ON",
            "payload_off": "OFF",
            "device_class": "occupancy",
            "icon": icon,  # the object itself instead of occupancy's house
            **d.with_camera,
        }
        count = {
            "name": f"{name} count",
            **d.suggest("sensor", f"{key}_count"),
            "state_topic": ot["count"],
            "state_class": "measurement",
            "icon": "mdi:counter",
            **d.with_camera,
        }
        snapshot = {
            # The object itself, cut from the frame; the last one stays after it has gone.
            "name": f"{name} snapshot",
            **d.suggest("image", f"{key}{SNAPSHOT_SUFFIX}"),
            "image_topic": ot["snapshot"],
            "content_type": "image/jpeg",
            **d.with_camera,
        }
        entities += [
            d.config("binary_sensor", key, present),
            d.config("sensor", f"{key}_count", count),
            d.config("image", f"{key}{SNAPSHOT_SUFFIX}", snapshot),
        ]
        if key in d.sensor.cars:
            # A car of the household: whether it is here by its plate, its look or both, or not.
            identified = {
                "name": f"{name} identified by",
                **d.suggest("sensor", f"{key}{IDENTIFIED_SUFFIX}"),
                "state_topic": ot["identified"],
                "device_class": "enum",
                "options": list(IDENTIFIED_STATES),
                "icon": "mdi:card-search-outline",
                **d.with_camera,
            }
            entities.append(d.config("sensor", f"{key}{IDENTIFIED_SUFFIX}", identified))
    if d.sensor.plates:
        # An event per car of the household that comes, and per plate it does not know (when the
        # sensor reports those): Home Assistant keeps each one with its plate, so it has a history.
        plate = {
            "name": "Licence plate",
            **d.suggest("event", "plate"),
            "state_topic": d.t["plate"],
            "event_types": list(PLATE_EVENTS),
            "icon": "mdi:card-text-outline",
            **d.with_camera,
        }
        entities.append(d.config("event", "plate", plate))
    return entities


def _sound_entities(d: _Discovery) -> list[tuple[str, dict]]:
    """A sound sensor: per sound, whether it is heard (on/off). Smoke and fire alarms have the
    device class "smoke" (Home Assistant shows them as such), the others "sound"."""
    entities = []
    for key, name, icon, device_class in d.sensor.sounds:
        heard = {
            "name": name,
            **d.suggest("binary_sensor", key),
            "state_topic": sound_topics(d.sensor.slug, key)["state"],
            "payload_on": "ON",
            "payload_off": "OFF",
            "device_class": device_class,
            "icon": icon,
            **d.with_camera,
        }
        entities.append(d.config("binary_sensor", key, heard))
    return entities


def _reading_entities(d: _Discovery) -> list[tuple[str, dict]]:
    """A reading sensor: its value and the confidence, and diagnostics (raw reading, problem,
    accepted share, reader image) for those who choose them, e.g. for leak detection. A counter
    also gets its rate."""
    reading, t = merge_reading(d.sensor.reading), d.t
    # Diagnostic entities, there when chosen on the sensor's Home Assistant tab.
    hidden = {"entity_category": "diagnostic"}
    value = {"name": None, **d.suggest("sensor"), **reading_entity(reading, t), **d.with_camera}
    raw = {
        "name": "Raw reading",
        **d.suggest("sensor", "raw"),
        "state_topic": t["raw"],
        **hidden,
        "icon": "mdi:text-recognition",
        **d.with_camera,
    }
    problem = {
        "name": "Problem",
        **d.suggest("sensor", "problem"),
        "state_topic": t["problem"],
        "device_class": "enum",
        "options": list(READING_PROBLEMS),
        **hidden,
        "icon": "mdi:alert-circle-outline",
        **d.with_camera,
    }
    accepted = {
        "name": "Accepted (24 h)",
        **d.suggest("sensor", "accepted"),
        "state_topic": t["accepted"],
        "unit_of_measurement": "%",
        "state_class": "measurement",
        **hidden,
        "icon": "mdi:check-circle-outline",
        **d.with_camera,
    }
    reader_image = {
        # What the reader saw: the region after display processing (one field per wheel).
        "name": "Reader image",
        **d.suggest("image", "reader_image"),
        "image_topic": t["reader_image"],
        "content_type": "image/jpeg",
        **hidden,
        **d.with_camera,
    }
    device_class = reading.get("device_class") or ""
    if reading.get("mode") != "time_left" and device_class and not ha_unit(reading.get("unit") or "", device_class)[1]:
        log.warning(
            "%s: Home Assistant does not take the unit %r with the device class %r; sent without the device class",
            d.sensor.name,
            reading.get("unit") or "",
            device_class,
        )
    entities = [
        d.config("sensor", "state", value),
        d.confidence(),
        d.config("sensor", "raw", raw),
        d.config("sensor", "problem", problem),
        d.config("sensor", "accepted", accepted),
        d.config("image", "reader_image", reader_image),
    ]
    if reading.get("mode") == "counter":
        rate = {**d.suggest("sensor", "rate"), **rate_entity(reading, t), **d.with_camera}
        entities.append(d.config("sensor", "rate", rate))
    if reading.get("mode") == "flow":
        running = {
            "name": "Running",
            **d.suggest("binary_sensor", "running"),
            "state_topic": t["running"],
            "payload_on": "ON",
            "payload_off": "OFF",
            "device_class": "running",
            "icon": "mdi:rotate-right",
            **d.with_camera,
        }
        entities.append(d.config("binary_sensor", "running", running))
    return entities + _item_entities(d, reading)


def _item_entities(d: _Discovery, reading: dict) -> list[tuple[str, dict]]:
    """The items of a reading sensor: each its value (named after it) and its diagnostics."""
    entities = []
    hidden = {"entity_category": "diagnostic"}
    for item in reading.get("items") or []:
        key, name = item["key"], item.get("name") or item["key"]
        settings, it = merge_item(item), item_topics(d.sensor.slug, key)
        icon = {"gauge": "mdi:gauge", "counter": "mdi:counter", "dial": "mdi:rotate-right"}.get(
            settings["display"], "mdi:numeric"
        )
        value = {
            "name": name,
            **d.suggest("sensor", key),
            **reading_entity(settings, it),
            "icon": icon,
            **d.with_camera,
        }
        raw = {"name": f"{name} raw reading", **d.suggest("sensor", f"{key}_raw"), "state_topic": it["raw"]}
        problem = {
            "name": f"{name} problem",
            **d.suggest("sensor", f"{key}_problem"),
            "state_topic": it["problem"],
            "device_class": "enum",
            "options": list(READING_PROBLEMS),
            "icon": "mdi:alert-circle-outline",
        }
        accepted = {
            "name": f"{name} accepted (24 h)",
            **d.suggest("sensor", f"{key}_accepted"),
            "state_topic": it["accepted"],
            "unit_of_measurement": "%",
            "state_class": "measurement",
            "icon": "mdi:check-circle-outline",
        }
        reader_image = {
            "name": f"{name} reader image",
            **d.suggest("image", f"{key}_reader_image"),
            "image_topic": it["reader_image"],
            "content_type": "image/jpeg",
        }
        entities += [
            d.config("sensor", key, value),
            d.config("sensor", f"{key}_raw", {**raw, "icon": "mdi:text-recognition", **hidden, **d.with_camera}),
            d.config("sensor", f"{key}_problem", {**problem, **hidden, **d.with_camera}),
            d.config("sensor", f"{key}_accepted", {**accepted, **hidden, **d.with_camera}),
            d.config("image", f"{key}_reader_image", {**reader_image, **hidden, **d.with_camera}),
        ]
        if settings["mode"] == "counter":
            rate = {**rate_entity(settings, it), "name": f"{name} rate", **d.suggest("sensor", f"{key}_rate")}
            entities.append(d.config("sensor", f"{key}_rate", {**rate, **d.with_camera}))
        if settings["mode"] == "flow":
            running = {
                "name": f"{name} running",
                **d.suggest("binary_sensor", f"{key}_running"),
                "state_topic": it["running"],
                "payload_on": "ON",
                "payload_off": "OFF",
                "device_class": "running",
                "icon": "mdi:rotate-right",
                **d.with_camera,
            }
            entities.append(d.config("binary_sensor", f"{key}_running", running))
    return entities


# Entities only one reading mode has: (component, key, the mode).
READING_EXTRAS = (("sensor", "rate", "counter"), ("binary_sensor", "running", "flow"))


def reading_entity(reading: dict, t: dict[str, str]) -> dict:
    """Discovery fields of a reading sensor's value: unit, device class and state class.

    Counters are ``total_increasing`` so they work in the Energy dashboard; a money value may
    not have a measurement state class in Home Assistant, so it gets none.
    """
    reading = merge_reading(reading)
    mode = reading["mode"]
    if mode == "flow":
        # A turning dial: the flow in the rate unit of its unit (ft³ → ft³/min, kWh → kW …).
        unit, device_class, _ = rate_unit(reading)
        payload = {
            "state_topic": t["state"],
            "json_attributes_topic": t["attributes"],
            "icon": "mdi:speedometer",
            "unit_of_measurement": unit,
            "device_class": device_class,
            "state_class": "measurement",
        }
        return {k: v for k, v in payload.items() if v is not None}
    if mode == "time_left":
        unit, device_class = "min", "duration"
    else:
        unit, device_class = ha_unit(reading.get("unit") or "", reading.get("device_class") or "")
    unit, device_class = unit or None, device_class or None
    if mode == "counter":
        state_class = "total_increasing"
    elif device_class == "monetary":
        state_class = None
    else:
        state_class = "measurement"
    payload = {
        "state_topic": t["state"],
        "json_attributes_topic": t["attributes"],
        "icon": "mdi:counter" if mode == "counter" else "mdi:timer-outline" if mode == "time_left" else "mdi:numeric",
        "unit_of_measurement": unit,
        "device_class": device_class,
        "state_class": state_class,
    }
    if mode != "time_left":
        payload["suggested_display_precision"] = value_decimals(reading)
    return {k: v for k, v in payload.items() if v is not None}


def ha_unit(unit: str, device_class: str) -> tuple[str, str]:
    """(unit, device class) as Home Assistant takes them (see settings.HA_DEVICE_CLASS_UNITS).

    A unit its device class does not take is written as Home Assistant writes it when that is
    clear ("m3" -> "m³", "kwh" -> "kWh"); otherwise the device class is left out, so the entity
    still appears, only without what the class adds (the Energy dashboard). A unit without a
    device class, or a class without a unit, is left as it is: Home Assistant takes those, and
    keeps the entity's history in that unit.
    """
    unit = unit.strip()
    valid = HA_DEVICE_CLASS_UNITS.get(device_class)
    if valid is None or not unit or unit in valid:
        return unit, device_class
    cubed = unit.replace("3", "³")
    if cubed in valid:
        return cubed, device_class
    same = [u for u in valid if u.casefold() == cubed.casefold()]
    return (same[0], device_class) if len(same) == 1 else (unit, "")


def rate_unit(reading: dict) -> tuple[str | None, str | None, float]:
    """(unit, device class, factor from "per hour") of a counter's rate or a turning dial's flow,
    from its unit. A turning dial's "ft3" is ft³ without a device class too (its flow has no
    entities from before); a counter's rate keeps "m3/h" (rateUnit in reading.ts does the same)."""
    unit, _ = ha_unit(reading.get("unit") or "", reading.get("device_class") or "")
    flow = reading.get("mode") == "flow"
    for known in (unit, unit.replace("3", "³")) if flow else (unit,):
        if known in READING_RATE_UNITS:
            return READING_RATE_UNITS[known]
    return (f"{unit}/h" if unit else None), None, 1.0


def rate_precision(reading: dict) -> int:
    """Decimals that show a counter's smallest rise over the rate window as a rate: without them
    Home Assistant may show a rate such as 0.03 m³/h as 0."""
    reading = merge_reading(reading)
    _, _, factor = rate_unit(reading)
    hours = float(reading["rate_window_min"]) / 60
    step = 10 ** -value_decimals(reading) / hours * factor
    return max(0, math.ceil(-math.log10(step) - 1e-9))


def rate_entity(reading: dict, t: dict[str, str]) -> dict:
    """Discovery fields of a counter's rate: how fast it goes up."""
    unit, device_class, _ = rate_unit(reading)
    payload = {
        "name": "Rate",
        "state_topic": t["rate"],
        "unit_of_measurement": unit,
        "device_class": device_class,
        "state_class": "measurement",
        "suggested_display_precision": rate_precision(reading),
        "icon": "mdi:speedometer",
    }
    return {k: v for k, v in payload.items() if v is not None}


_TRANSLITERATE = str.maketrans({"ø": "o", "æ": "ae", "å": "a", "ß": "ss", "đ": "d", "ł": "l", "œ": "oe", "þ": "th"})


def ha_slug(text: str) -> str:
    """Close to how Home Assistant turns a name into the object ID part of an entity ID."""
    text = unicodedata.normalize("NFKD", text.lower().translate(_TRANSLITERATE))
    return re.sub(r"[^a-z0-9]+", "_", text.encode("ascii", "ignore").decode()).strip("_") or "unknown"


def main_entities(sensor: SensorDescriptor) -> list[tuple[str, str]]:
    """(unique ID, expected entity ID) of a sensor's main entities: one, or two per object class.

    The expected ID is what Home Assistant gives a new entity; the real one (it may end in _2, or
    the user changed it) is in Home Assistant's entity registry, see ha_events.fetch_entity_ids.
    Only the ones it has there.
    """
    if not sensor.in_ha:
        return []
    uid = f"{APP_SLUG}_{sensor.slug}"
    off = sensor.off()
    if sensor.kind == KIND_SOUND:
        return [
            (
                f"{uid}_{key}",
                f"binary_sensor.{uid}_{key}"
                if sensor.entity_prefix
                else f"binary_sensor.{ha_slug(f'{sensor.name} {name}')}",
            )
            for key, name, _icon, _class in sensor.sounds
            if key not in off
        ]
    if sensor.kind != KIND_OBJECTS:
        expected = f"sensor.{uid}" if sensor.entity_prefix else f"sensor.{ha_slug(sensor.name)}"
        # A reading sensor's further items (a gauge beside its display): each its value too.
        items = []
        for item in (sensor.reading or {}).get("items") or []:
            key, name = item["key"], item.get("name") or item["key"]
            if key not in off:
                named = f"sensor.{uid}_{key}" if sensor.entity_prefix else f"sensor.{ha_slug(f'{sensor.name} {name}')}"
                items.append((f"{uid}_{key}", named))
        return [(f"{uid}_state", expected), *items]
    entities = []
    for key, name, _icon in sensor.objects:
        if sensor.entity_prefix:
            on, count = f"binary_sensor.{uid}_{key}", f"sensor.{uid}_{key}_count"
        else:
            on = f"binary_sensor.{ha_slug(f'{sensor.name} {name}')}"
            count = f"sensor.{ha_slug(f'{sensor.name} {name} count')}"
        if key not in off:
            entities.append((f"{uid}_{key}", on))
        if f"{key}_count" not in off:
            entities.append((f"{uid}_{key}_count", count))
    if sensor.plates and "plate" not in off:
        plate = f"event.{uid}_plate" if sensor.entity_prefix else f"event.{ha_slug(f'{sensor.name} licence plate')}"
        entities.append((f"{uid}_plate", plate))
    return entities


REVIEW_TOPICS = {
    "count": f"{APP_SLUG}/review/count",
    "attributes": f"{APP_SLUG}/review/attributes",
}


def _hub_device() -> dict:
    return {
        "identifiers": [APP_SLUG],
        "name": "VisionState",
        "manufacturer": "VisionState",
        "model": "VisionState app",
        "sw_version": VERSION,
    }


def person_topics(key: str) -> dict[str, str]:
    """Topics of a person's own entities: on which sensor they are seen, and when they were last
    seen (never renamed once released)."""
    base = f"{APP_SLUG}/people/{key}"
    return {"state": f"{base}/state", "attributes": f"{base}/attributes", "last_seen": f"{base}/last_seen"}


def person_discovery_messages(prefix: str, people: list[tuple[str, str]]) -> list[tuple[str, dict]]:
    """Each person's own entities on the "VisionState" device: "<name> seen by"
    (sensor.visionstate_<key>_seen_by), the slug of the sensor that sees them or not_seen, and
    "<name> last seen" (sensor.visionstate_<key>_last_seen), a timestamp, so Home Assistant shows
    "3 minutes ago" also when the user confirmed a frame afterwards. (The names say what the value
    is; a person's own name alone was easily taken for Home Assistant's person.<name>. Beta
    installs keep the entity ID they had.)"""
    messages = []
    for key, name in people:
        t = person_topics(key)
        messages.append(
            (
                f"{prefix}/sensor/{APP_SLUG}/person_{key}/config",
                {
                    "unique_id": f"{APP_SLUG}_person_{key}",
                    "default_entity_id": f"sensor.{APP_SLUG}_{key}_seen_by",
                    "name": f"{name} seen by",
                    "state_topic": t["state"],
                    "json_attributes_topic": t["attributes"],
                    "icon": "mdi:account-eye",
                    "availability": [{"topic": BRIDGE_AVAILABILITY}],
                    "device": _hub_device(),
                },
            )
        )
        messages.append(
            (
                f"{prefix}/sensor/{APP_SLUG}/person_{key}_last_seen/config",
                {
                    "unique_id": f"{APP_SLUG}_person_{key}_last_seen",
                    "default_entity_id": f"sensor.{APP_SLUG}_{key}_last_seen",
                    "name": f"{name} last seen",
                    "state_topic": t["last_seen"],
                    "device_class": "timestamp",
                    "icon": "mdi:account-clock",
                    "availability": [{"topic": BRIDGE_AVAILABILITY}],
                    "device": _hub_device(),
                },
            )
        )
    return messages


def hub_discovery_messages(prefix: str) -> list[tuple[str, dict]]:
    """App-wide entities (not tied to one sensor), grouped under a "VisionState" device."""
    device = _hub_device()
    return [
        (
            f"{prefix}/sensor/{APP_SLUG}/review_queue/config",
            {
                # Home Assistant names it sensor.visionstate_review_queue (device + entity name).
                "unique_id": f"{APP_SLUG}_review_queue",
                "name": "Review queue",
                "state_topic": REVIEW_TOPICS["count"],
                "json_attributes_topic": REVIEW_TOPICS["attributes"],
                "unit_of_measurement": "frames",
                "state_class": "measurement",
                "icon": "mdi:image-check-outline",
                "availability": [{"topic": BRIDGE_AVAILABILITY}],
                "device": device,
            },
        )
    ]


@dataclass
class MqttConfig:
    host: str
    port: int
    username: str
    password: str
    source: str  # "options" | "supervisor"


async def resolve_config(settings: Settings) -> MqttConfig | None:
    """The broker to use: the one in the app options, else the one Home Assistant's Supervisor
    offers (the Mosquitto app); None when there is none (yet)."""
    if settings.mqtt_host:
        return MqttConfig(
            settings.mqtt_host, settings.mqtt_port, settings.mqtt_username, settings.mqtt_password, "options"
        )
    if not settings.is_supervised:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"{SUPERVISOR_URL}/services/mqtt",
                headers={"Authorization": f"Bearer {settings.supervisor_token}"},
            )
        if resp.status_code != 200:
            log.warning("No MQTT service from Supervisor (HTTP %s)", resp.status_code)
            return None
        data = resp.json().get("data", {})
        return MqttConfig(
            data["host"], int(data.get("port", 1883)), data.get("username", ""), data.get("password", ""), "supervisor"
        )
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError) as err:  # an answer without a broker
        log.warning("Could not query MQTT service: %s", err)
        return None


class MqttNotConfirmed(Exception):
    """The broker did not confirm a removal."""


CommandHandler = Callable[[str, str, str], Awaitable[None]]  # (slug, command, payload)
ConnectHandler = Callable[[], Awaitable[None]]


class MqttBridge:
    def __init__(self, settings: Settings, on_command: CommandHandler, on_connect: ConnectHandler):
        self.settings = settings
        self.on_command = on_command
        self.on_connect = on_connect
        self.connected = False
        self.config: MqttConfig | None = None
        self.last_error = ""
        self._client = None
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="mqtt")

    async def stop(self) -> None:
        if self._client is not None and self.connected:
            try:
                await self._client.publish(BRIDGE_AVAILABILITY, OFFLINE, retain=True)
            except Exception:  # noqa: BLE001
                pass
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        import aiomqtt

        while True:
            client = None
            try:
                self.config = await resolve_config(self.settings)
                if self.config is None:
                    self.last_error = "No MQTT broker configured"
                    await asyncio.sleep(RUNTIME["mqtt_reconnect_s"] * 6)
                    continue
                client = aiomqtt.Client(
                    hostname=self.config.host,
                    port=self.config.port,
                    username=self.config.username or None,
                    password=self.config.password or None,
                    identifier=f"{APP_SLUG}-{VERSION}",
                    will=aiomqtt.Will(BRIDGE_AVAILABILITY, OFFLINE, qos=1, retain=True),
                    timeout=RUNTIME["mqtt_connect_timeout_s"],
                )
                async with client:
                    self._client = client
                    self.connected = True
                    self.last_error = ""
                    log.info("Connected to MQTT %s:%s", self.config.host, self.config.port)
                    await client.subscribe(f"{APP_SLUG}/+/classify/set")
                    await client.subscribe(f"{APP_SLUG}/+/enabled/set")
                    await client.subscribe(f"{self.settings.discovery_prefix}/status")
                    await client.publish(BRIDGE_AVAILABILITY, ONLINE, retain=True)
                    await self.on_connect()
                    async for message in client.messages:
                        await self._dispatch(str(message.topic), message.payload)
            except aiomqtt.MqttError as err:
                if not self.connected and client is not None:
                    _close_unconnected(client)
                self.last_error = str(err)
                log.warning("MQTT connection lost: %s", err)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - a bug must not end the bridge: reconnect
                self.last_error = str(err) or type(err).__name__
                log.exception("MQTT bridge failed, reconnecting")
            finally:
                self.connected = False
                self._client = None
            await asyncio.sleep(RUNTIME["mqtt_reconnect_s"])

    async def _dispatch(self, topic: str, payload: bytes | bytearray | str) -> None:
        text = payload.decode(errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
        if topic == f"{self.settings.discovery_prefix}/status":
            if text == ONLINE:
                await self.publish(BRIDGE_AVAILABILITY, ONLINE, retain=True)
                await self.on_connect()
            return
        parts = topic.split("/")
        # An empty message clears a retained one (ours from before, or a tool's): it is no command.
        if len(parts) == 4 and parts[0] == APP_SLUG and parts[3] == "set" and text:
            try:
                await self.on_command(parts[1], parts[2], text)
            except Exception:  # noqa: BLE001
                log.exception("Command %s failed", topic)

    async def publish(self, topic: str, payload: str | bytes | dict, retain: bool = False) -> None:
        client = self._client
        if client is None or not self.connected:
            return
        if isinstance(payload, dict):
            payload = json.dumps(payload)
        try:
            await client.publish(topic, payload, qos=0, retain=retain)
        except Exception as err:  # noqa: BLE001
            log.debug("Publish to %s failed: %s", topic, err)

    async def publish_discovery(self, sensor: SensorDescriptor) -> None:
        for topic, payload in discovery_messages(self.settings.discovery_prefix, sensor):
            await self.publish(topic, payload, retain=True)

    async def publish_hub_discovery(self) -> None:
        for topic, payload in hub_discovery_messages(self.settings.discovery_prefix):
            await self.publish(topic, payload, retain=True)

    async def publish_people_discovery(self, people: list[tuple[str, str]]) -> None:
        for topic, payload in person_discovery_messages(self.settings.discovery_prefix, people):
            await self.publish(topic, payload, retain=True)

    async def remove_person(self, key: str) -> None:
        """Forget a person's own entity and its retained values."""
        for entity in (f"person_{key}", f"person_{key}_last_seen"):
            await self.publish(f"{self.settings.discovery_prefix}/sensor/{APP_SLUG}/{entity}/config", "", retain=True)
        for topic in person_topics(key).values():
            await self.publish(topic, "", retain=True)

    async def remove_discovery(self, sensor: SensorDescriptor) -> None:
        for topic, _ in discovery_messages(self.settings.discovery_prefix, sensor):
            await self.publish(topic, "", retain=True)
        for name, topic in topics(sensor.slug).items():
            if name not in COMMAND_TOPICS:  # nothing is kept on them, and we listen to them
                await self.publish(topic, "", retain=True)
        for key, *_ in sensor.objects:
            await self.remove_object_class(sensor.slug, key, discovery=False)
        for key, *_ in sensor.sounds:
            await self.publish(sound_topics(sensor.slug, key)["state"], "", retain=True)

    async def remove_stale(self, before: SensorDescriptor, after: SensorDescriptor) -> None:
        """The same sensor (slug) with other entities: forget the ones it no longer has (a restored
        backup), with the values only they used (``removals``); the others are left alone, so Home
        Assistant keeps what the user changed on them."""
        for topic in self.removals(before, after):
            await self.publish(topic, "", retain=True)
        kept_keys = {key for key, *_ in after.objects}
        for key, *_ in before.objects:
            if key not in kept_keys:
                await self.remove_object_class(before.slug, key)
        kept_sounds = {key for key, *_ in after.sounds}
        for key, *_ in before.sounds:
            if key not in kept_sounds:
                await self.remove_sound(before.slug, key)

    def removals(self, before: SensorDescriptor, after: SensorDescriptor) -> list[str]:
        """What must be emptied when a sensor goes from ``before`` to ``after``: the discovery configs
        of the entities it no longer has, and the retained values only they used."""
        prefix = self.settings.discovery_prefix
        old = dict(discovery_messages(prefix, before))
        new = dict(discovery_messages(prefix, after))
        gone = [topic for topic in old if topic not in new]
        kept = {t for payload in new.values() for t in _value_topics(payload)}
        values = {t for topic in gone for t in _value_topics(old[topic])} - kept
        if before.in_ha and not after.in_ha:
            values.add(topics(before.slug)["availability"])
        return [*gone, *sorted(values)]

    async def remove_confirmed(self, removals: list[str]) -> None:
        """Empty these topics, each confirmed by the broker (MQTT QoS 1), or raise MqttNotConfirmed.

        A removal that does not arrive leaves an entity behind for good: nothing sends it again."""
        if not removals:
            return
        client = self._client
        if client is None or not self.connected:
            raise MqttNotConfirmed(self.last_error or "not connected")
        for topic in removals:
            try:
                await client.publish(topic, "", qos=1, retain=True, timeout=RUNTIME["mqtt_confirm_timeout_s"])
            except Exception as err:  # noqa: BLE001 - whatever it was, it did not arrive
                raise MqttNotConfirmed(str(err) or type(err).__name__) from err

    async def remove_reading_extras(self, slug: str, mode: str) -> None:
        """Forget the entities a reading sensor's mode does not have (it changed): a counter's rate, a
        turning dial's *running*."""
        uid = f"{APP_SLUG}_{slug}"
        for component, key, kept_by in READING_EXTRAS:
            if mode != kept_by:
                await self.publish(f"{self.settings.discovery_prefix}/{component}/{uid}/{key}/config", "", retain=True)
                await self.publish(topics(slug)[key], "", retain=True)

    async def remove_item(self, slug: str, key: str) -> None:
        """Forget one item of a reading sensor (removed): its entities and retained values."""
        uid = f"{APP_SLUG}_{slug}"
        prefix = self.settings.discovery_prefix
        for component, object_id in (
            ("sensor", key),
            *(("image" if d == "reader_image" else "sensor", f"{key}_{d}") for d in ITEM_DIAGNOSTICS),
            ("sensor", f"{key}_rate"),
            ("binary_sensor", f"{key}_running"),
        ):
            await self.publish(f"{prefix}/{component}/{uid}/{object_id}/config", "", retain=True)
        for topic in item_topics(slug, key).values():
            await self.publish(topic, "", retain=True)

    async def remove_sound(self, slug: str, key: str) -> None:
        """Forget one sound of a sound sensor (no longer listened for): its entity and retained value."""
        uid = f"{APP_SLUG}_{slug}"
        await self.publish(f"{self.settings.discovery_prefix}/binary_sensor/{uid}/{key}/config", "", retain=True)
        await self.publish(sound_topics(slug, key)["state"], "", retain=True)

    async def remove_object_class(self, slug: str, key: str, discovery: bool = True) -> None:
        """Forget one class of an object sensor (deselected): its entities and retained values."""
        if discovery:
            uid = f"{APP_SLUG}_{slug}"
            entities = (
                ("binary_sensor", key),
                ("sensor", f"{key}_count"),
                ("image", f"{key}{SNAPSHOT_SUFFIX}"),
                ("sensor", f"{key}{IDENTIFIED_SUFFIX}"),
            )
            for component, object_id in entities:
                await self.publish(
                    f"{self.settings.discovery_prefix}/{component}/{uid}/{object_id}/config", "", retain=True
                )
        for topic in object_topics(slug, key).values():
            await self.publish(topic, "", retain=True)


def _close_unconnected(client) -> None:
    """Close the connection of a client that never got connected. aiomqtt 2.5.1 leaves it open when
    the broker answers too late (aiomqtt issue 409): every retry then kept one more connection with
    our client ID and last will. Paho's disconnect closes it, and does nothing on one already closed
    (an aiomqtt that cleans up itself). tests/test_mqtt.py checks that no connection is left either way."""
    paho = getattr(client, "_client", None)
    if paho is None:
        return
    try:
        paho.disconnect()
    except Exception:  # noqa: BLE001 - cleaning up after a failure must not fail the reconnect
        log.debug("Could not close an unconnected MQTT client", exc_info=True)
