# Several readings in one picture: plan

Several things read in one picture — an engine panel's gauges and its hour meter's display, a sign
with several prices, a meter's two registers — are **several reading sensors on the same camera**,
one per thing read, each with its own region. Sensors on one camera checked at the same moment do
together what can be done together. Sharing is per camera, so it applies to every sensor kind that
takes pictures (`single_state`, `objects`, `reading`).

## 1. What was asked

- **The maintainer, 2026-12-12, while planning gauges** ([`GAUGE_PLAN.md`](GAUGE_PLAN.md)): there can
  be several types of reading in one picture, and several gauges in one picture.
- **Built the same day, then dropped:** one reading sensor read a list of *items* (gauges and displays
  placed in the plane of its region), each with its own entities, history and Review. The maintainer
  (2026-12-12): no grouping — all of it removed; **several sensors instead**, and the most important:
  when readings are triggered at the same time, do together what can be done together.

## 2. Why several sensors

Items needed a second copy of everything a sensor already has per sensor: entities and topics,
debounce, history rows, Review questions, the Quality tab, advice, the readings export, and a key
checked against the sensor's own entities. A sensor per thing read has all of it as it is, and a
gauge, display, counter or turning dial each keeps the settings of its own type. What several sensors
cost more is the camera and the light; that is what they share (§3).

## 3. What sensors on one camera share

- **Their moments** (issue #63): their regular checks and change-detection probes fall on moments the
  camera's sensors have in common (`engine.logic.aligned`), so they ask together.
- **One picture, decoded once** (`shared_frames.py`): requests within
  `RUNTIME["shared_frame_window_s"]` get one picture, taken after all of them asked. Each sensor then
  checks its own region with its own model.
- **One picture in their light**: sensors on one camera with the same light (the same entity,
  switched on always or only when dark, an ESP32 camera's flash as bright) switch it on once, give it
  the longest light delay of them, and share the picture taken in it, decoded once
  (`ChecksMixin._grab_in_its_light`). Before, each sensor with a light switched it on and warmed the
  camera up on its own. When the light cannot be switched on, they share one picture without it.
- **Not shared:** a sensor that keeps its stream open for faces or plates (its own grabs look between
  the checks); sensors whose ESP32 camera of ours is set up differently (`settings.camera_settings`:
  another picture); the reading of each region (each sensor its own; a model is loaded once anyway).
  The light is held for the sensor that took the picture, so after a burst of that sensor's checks;
  a light that could not be switched on is told on that sensor.

## 4. Order and status

| Step | What | Status |
|---|---|---|
| 1 | Items in one reading sensor | built, then **dropped** (2026-12-12, above) |
| 2 | A gauge as a reading sensor of its own (display `gauge`, [`GAUGE_PLAN.md`](GAUGE_PLAN.md)); an engine panel in the fake camera (`/panel.jpg`) read by three sensors in the tests (`tests/test_gauges.py`) and the e2e | **built** |
| 3 | One picture in a shared light (§3; `tests/test_shared_frames.py`) | **built** |

**Proposed (not asked for; for the maintainer to decide):** *Another sensor on this camera* on a
sensor's page: the wizard started with its camera, light and triggers filled in, so a panel's second
gauge takes a minute.
