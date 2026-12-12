# Several readings in one picture: plan

A reading sensor reads **several things from one picture**: the gauges of an engine panel and its hour
meter's display, a water meter's counter and its sweep hand, a price sign with four prices, an
electricity meter's two registers. Each thing read is an **item** with its own type, place, settings,
entities, history and Review. Today a reading sensor reads one thing. It applies to the `reading`
sensor kind. Planned on 2026-12-12; a first version is built (§8): displays and gauges as items.

## 1. What was asked, and what is proposed

**Asked for** (the maintainer, 2026-12-12, while planning gauges, [`GAUGE_PLAN.md`](GAUGE_PLAN.md)):
"we must tidy up the reading sensors a little: now we have a digital display, a mechanical counter
and a turning dial, we are about to add more types, **and there can be several types in one
picture**". Before that, the same day: several gauges in one picture, built for from the start.

**Proposed here** (not asked for; for the maintainer to decide): the item model of §3, keeping every
released sensor's entities as they are (§4), and the order of §6.

## 2. What we learned

**The reading sensor today** (`settings.READING_DEFAULTS`, `ReadingIn` in `api/common.py`): one flat
set of settings for every type, told apart by `display` and `mode` (`counter` display: wheels and
pointer dials; `dial` display with `flow` mode: a turning dial; the others: a digital display). The
region is the thing read; straightened, it is a plane (`imaging.reading_plane`) in which a counter's
pointer dials are placed as circles (`DialIn`), even outside the region. Per sensor the engine keeps
one value: its debounce, the counter's limit (`change_limit.Watch`), how far its last wheel runs
ahead, a turning dial's turns (`engine/state.py`). History rows of readings have the state key
"reading", written in one place (`engine/reading.py`). Home Assistant gets one value entity and its
diagnostics on the sensor's own topics (`mqtt.topics`: state, raw, problem, accepted, rate, running,
reader_image).

**Keyed entities already exist** for object sensors (a class or own label: `mqtt.object_topics`) and
sound sensors (a sound: `mqtt.sound_topics`): an entity per key, keys checked against each other
(`mqtt.key_clashes`), and history rows with the key as their state key. Items can do the same.

**Other programs** (2026-12-12): AI-on-the-edge-device reads several independent number sequences
from one meter's picture (high and low tariff), each a list of digit and pointer regions. ESPHome's
proposed `analog_gauge_reader` reads a list of dials from one frame, each with its own entities.
Commercial gauge readers read up to about a dozen gauges per camera.

## 3. The item model (proposed)

- **The sensor's region is the plane** everything is read in: a board, a panel, a meter's face,
  straightened as today. **Items are placed in that plane**: a rectangle for a display or a counter, a
  circle round the pivot for a gauge or a turning dial. They may lie outside the region, as pointer
  dials may today (within `settings.READING["dial_reach"]`).
- **An item has:** a key (from its name when it is added, never changed afterwards, checked like
  object classes' keys), a name, a **type** (display, counter, turning dial, gauge), its place,
  and the settings of its type: what is in `settings.READING_DEFAULTS` today, split by type (a
  counter's digits, wheel reader, pointer dials and limit; a display's look and mode; a turning dial's
  amount per turn; a gauge's marks and needle colour), plus unit, device class and decimals.
- **The engine reads every item from the same picture** in one check, each with its own value,
  debounce, limit and *problem*, kept by key. An item that fails does not hold the others back.
- **Home Assistant:** each item has a value entity and its diagnostics (and a counter its rate, a
  turning dial its *running*) on topics of the sensor's slug and the item's key. The sensor's own
  entities (enabled, the frame) stay the sensor's.
- **History, Review and Quality per item:** a row per item whose value was sent or rejected, the
  item's key as its state key; a Review question shows that item large; the Quality tab and the
  threshold advice per item (a filter).
- **The UI:** the wizard asks for the camera and the region, then *What is read here?*, where items are
  added one by one (*+ Display*, *+ Counter*, *+ Turning dial*, *+ Gauge*) and placed on the
  straightened picture in the shared editor that places pointer dials today (`DialsEditor`), each
  with its own settings card. A sensor with one item looks and works as today.
- **Export, import, backup:** the list of items; an export of readings says which item each one is.

## 4. Sensors released before (proposed)

- A new database version turns every reading sensor's settings into a list of **one item that fills
  the region**, with the settings it has today. It reads exactly as before.
- **That first item keeps the sensor's own topics and unique IDs** (state, raw, problem, rate,
  running …): Home Assistant sees no change, and history, automations and dashboards keep working.
  Items added afterwards get keyed ones. The first item can be renamed, never re-keyed; removing it
  is not offered while others remain (a later item never takes over its entities).
- Its history rows with the state key "reading" are the first item's.
- Every older backup still restores (`tests/assets/backups/`), and a new one is kept for the new
  version (`python -m tests.backup_fixture`). Exports of sensors and readings from older versions
  still import.

## 5. Settings

The list of items in the reading settings, each with the settings of its type; the most items a
sensor may have in `settings.py`. Everything a user sets today keeps its name inside the item.

## 6. Order and status

| Step | What | Status |
|---|---|---|
| 1 | Items in the backend, as built in §8: settings, the engine per item, MQTT per item, history and Review per item; export, import and backup carry them with the settings | **built** (`tests/test_gauges.py`) |
| 2 | The UI: items placed on the straightened picture (*Gauges & items*), Live and Review per item; e2e | **built** |
| 3 | Gauges as an item type ([`GAUGE_PLAN.md`](GAUGE_PLAN.md)); an engine panel in the fake camera (`/panel.jpg`) and the e2e | **built** |
| 4 | Counters and turning dials as items; Quality, threshold advice and the readings export per item | later |

## 7. Risks and open questions

- It touches every reading sensor in use. The migration and the first item's entities must be
  exactly right; the tests of today on one item, the backups of every version and a sensor of each
  type on the dev app before a beta.
- A sensor's camera-changed check, light and triggers stay per sensor: one picture for all its items.
  What counts as "the region changed" with items outside it is to be decided (the union of them).
- An item placed in a plane straightened for another part of the panel is read at that plane's
  angle; a panel is flat, a counter with a gauge on a pipe beside it is not (two sensors).

## 8. As built (Claude, 2026-12-12)

The maintainer asked Claude to judge and build it. Built differently from §3–§4, to touch no released
sensor:

- **No new database version.** A reading sensor's own flat settings stay what they are, and are its
  first reading, on its own topics and unique IDs, its history rows the state key "reading"
  (`settings.READING_KEY`). Nothing migrates; every backup restores as before.
- **`reading["items"]` is a list of further items** (at most `settings.READING["max_items"]`), each a
  display (`auto`, `led`, `lcd`; a value) or a gauge, with a key (never changed), name, unit, device
  class and decimals. A display is placed as a box, a gauge as a circle round its pivot, in the plane
  of the sensor's region (the units of pointer dials: the region's height, from its top-left corner),
  and may lie outside the region within `settings.READING["dial_reach"]`. An item is read with the
  sensor's settings merged with its own (`settings.merge_item`).
- **A gauge can also be the sensor's own reading** (display `gauge`), so one gauge needs no items.
- **The engine** (`engine/items.py`) reads every item from the same picture after the sensor's own
  reading, each with its own debounce, value and rejection; one that fails is logged once and does
  not hold the others back. Items are not read while the camera's picture has changed size.
- **Home Assistant:** an item has a value entity `<key>` and diagnostics (raw, problem, accepted,
  reader image, off by default) on `visionstate/<slug>/items/<key>/…`, chosen on the Home Assistant
  tab like an object sensor's classes; a removed item's entities are removed. Keys are checked
  against the sensor's own entities (`settings.READING_ITEM_RESERVED`).
- **History and Review** per item (its key as the state key): a rejected item's reading is asked
  about with the item's name, and a *misread* answer anchors that item's value.
- **Not per item yet:** the Quality tab, the threshold advice and the readings export cover the
  sensor's own reading only.
- **Counters and turning dials** stay the sensor's own reading for now (step 4).
