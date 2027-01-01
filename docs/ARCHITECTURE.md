# Architecture

A map of the code: what runs where, how one check flows through it, and which files to touch
for common changes. What VisionState does and why is in [`SCOPE.md`](SCOPE.md); how to work on
it is in [`CLAUDE.md`](../CLAUDE.md).

## Repository

```
repository.yaml, README.md, CLAUDE.md, SECURITY.md, compose.yaml (Docker on a machine of its own)
visionstate/            the Home Assistant app: config.yaml, Dockerfile, DOCS.md, CHANGELOG.md, icon/logo
  backend/              Python package `visionstate` + tests (the Dockerfile builds from visionstate/)
  frontend/             Svelte app, Playwright tests in e2e/ (and promo.mjs: the README screenshots)
scripts/                channel.py (stable/beta config), fake_camera.py (test camera), seed_demo.py
                        (the demo sensors), CI helpers:
                        check_options.py, cpu_probe.py, upgrade_test.sh, network_watch.sh, discovery_ids.py,
                        maintenance_report.py (weekly, docs/MAINTENANCE.md)
tools/wheelreader/      training code of the wheel reader model (not part of the app image)
tools/soundmodel/       how the sound model and its everyday "other" sounds are made (not part of the app image)
esphome/                ESPHome firmware for ESP32 microphones and cameras (not part of the app image):
                        components/visionstate_stream (the stream, the snapshot, the login), packages/
                        (boards, microphone, camera, mute switch), examples/, tests/ (what CI compiles)
docs/                   SCOPE.md, ARCHITECTURE.md, RELEASING.md, MAINTENANCE.md, WHEEL_READER_PLAN.md,
                        FACE_RECOGNITION_PLAN.md, SOUND_PLAN.md, ESP32_PLAN.md, promo/ (README images)
.github/                CI workflows (the app; the ESPHome firmware; the weekly maintenance report), Dependabot, issue forms
```

**Stack:** Python 3.14, FastAPI, uvicorn, SQLAlchemy (SQLite), asyncio; ONNX Runtime (CPU only),
NumPy, Pillow, PyAV (bundled FFmpeg); aiomqtt, websockets, httpx. Frontend: Svelte 5 +
Vite + TypeScript, plain CSS with design tokens, a hash router (Ingress-safe), bundled fonts. Docker
image `python:3.14-slim`, built by GitHub Actions and published on GHCR. Quality: pytest (with a fake
camera, Home Assistant and MQTT), ruff, pyright, svelte-check, Playwright, an image smoke test.

## The process

One Python process (`python -m visionstate`) serves the API and the built UI through Home
Assistant Ingress, runs every sensor and talks to MQTT and Home Assistant. It is all asyncio on
one event loop:

- **I/O** (camera, MQTT, Home Assistant) is async.
- **Database and file work** runs in worker threads (`asyncio.to_thread`): SQLite with WAL, one
  short session per unit of work (`Database.session()`). Never directly in an `async def`:
  `tests/test_event_loop.py` fails on a session (or `load_sensor`) opened there.
- **RTSP grabs** run on threads of their own (`sources.FrameGrabber`, `RUNTIME["rtsp_workers"]`),
  so a camera that does not answer holds none of the default pool's.
- **AI inference and training** runs in worker threads too, at most
  `RUNTIME["max_concurrent_inferences"]` at a time (the semaphore `Runtime._sem`), each model run on
  `backbones.inference_threads()` threads (the DB setting `inference_threads`, set at start and by
  `Runtime.set_threads`, which loads the models again).
- **Long-running loops** (one per sensor, MQTT, the Home Assistant event stream, clean-up) catch
  every exception except `CancelledError`, log it once and go on.

There is one `Runtime` (`engine/runtime.py`), made in `main.py` at start-up and reached from the
API as `request.app.state.runtime`.

## Backend map (`visionstate/backend/visionstate/`)

| File | What it does |
|---|---|
| `__main__.py`, `main.py` | Entry point (logging, uvicorn), FastAPI app, Ingress-only guard, static UI (hashed assets kept by the browser: `HashedAssets`) |
| `settings.py` | **Every** default, limit and tunable, the app options (`Settings`), the `merge_*` helpers that fill a stored setting with defaults |
| `db.py` | SQLAlchemy tables and the schema migrations (`MIGRATIONS`, `SCHEMA_VERSION`) |
| `storage.py` | Image files on disk: training samples, history frames, sound clips, thumbnails; written whole or not at all |
| `engine/` | The runtime — see below |
| `api/` | The REST API (`/api/v1/…`), one file per topic: `sensors.py` (CRUD, quality, export), `history.py` (the history: one filter for the list, its count and facets; history frames), `samples.py` (training images), `teach.py` (taught boxes; what is taught from a history frame is written into its row: `remember_taught`), `faces.py` (teaching a face on a sensor; the people and their faces, shared by every sensor), `plates.py` (the household's cars, shared by every sensor, with their plates and where their look was taught), `sounds.py` (trying a stream before a sound sensor is made; teaching own sounds from clips, uploaded recordings and recordings from the sensor's stream: start, stop, trim, teach), `cameras.py` (camera and entity lists, the light, previews), `benchmark.py` (the speed test), `review.py` (review queue and answers), `advice.py` (every threshold of a sensor with a suggestion from the answers, and setting one), `imports.py` (import), `backup.py` (backup of everything, restore), `esphome.py` (the ESP32 guide: the device's file, the ESPHome devices Home Assistant has and has found, checking a device with a password typed or with the one it tells through Home Assistant (`/esphome/connect`); a sensor's device, its microphone's and camera's controls and whether its firmware is old; Home Assistant's media players with their integrations, for a voice assistant's *Answer on*; what a sensor's light is to its camera, `/camera-light`), `system.py` (UI config, status, `alive` for Home Assistant's watchdog, AI models and deleting downloaded ones, storage, review rules, review reminder, teaching and face limits), `common.py` (input models and views shared by them) |
| `sources.py` | Camera sources: Home Assistant camera, HTTP snapshot, RTSP (on threads of its own; a stream grabbed often is kept open: `RtspStream`, read in one thread and decoded in another so that reading never waits, `_read_ahead`, the packets waiting beyond `RUNTIME["rtsp_queue_packets"]` dropped at the next key frame and beyond `RUNTIME["rtsp_queue_max_packets"]` at once, each packet stamped with when it was read so a grab never gets a frame read before it asked, which while a face or a plate is looked for, with the engine's scan (`ChecksMixin.stream_scan`: the face detector on head regions, the plate finder on vehicles) looks where they were in a frame every `FACES["scan_interval_s"]` and gives the frame of the best look and the other looks, `Look` (keeping only what was found and a little around it, `RUNTIME["look_margin"]`; a large region is cut at every few pixels for the scan, `RUNTIME["scan_side"]`, and the memory of the scan's model runs is given back at once); `crop_rgb` converts only the part of a frame it needs; a sensor with faces or plates keeps its stream open on standby, decoding only key frames until a burst asks for every frame, the packets since the last key frame kept for that, `RUNTIME["stream_standby_s"]`; a Home Assistant camera is read that way over WebRTC, `_grab_ha_stream` with a `webrtc.WebRtcFeed` (its frames decoded by `RtspStream._decode_feed` as an RTSP stream's packets), with snapshots while it opens and for one that cannot stream that way or gave no key frame in `RUNTIME["webrtc_first_frame_s"]`); a sound sensor's stream (`AudioStream`: its audio decoded on a thread of its own, the last seconds kept, video packets kept undecoded for clips with video; a Home Assistant camera's own stream through `HomeAssistant.stream_address`); address checks and size limits; the Home Assistant REST client (states, services, services that answer, notify services, the app's page); a snapshot of an ESP32 camera of ours asked with its own flash (`?flash=`, as strong as the sensor's `triggers.flash_level`; `CameraUses.flash`); `CameraUses` (on the runtime): the ESP32 cameras of ours (known by the `X-VisionState-Camera` header of their snapshots), how they said they are set up and how fast they take pictures, and what a snapshot asks them for: a sensor's camera settings (`settings.camera_settings`: `triggers.camera`, or its kind's preset), which every grab of a sensor passes along (`engine/checks.py` `camera_for`; shared pictures only among sensors with the same settings, `shared_frames.py`) — or, from a firmware before 1.5.0, the preset they are (`?use=`); a broken JPEG (`imaging.jpeg_broken`: its picture ends early and the rest of an older one follows, from an ESP32 camera's driver) is asked for again once and is an error the second time, never read |
| `shared_frames.py` | Sensors on the same camera asking at the same moment: one picture, taken after all of them asked, decoded once. Nothing kept afterwards; `together` batches any capture the same way, so sensors with the same light take one picture in it (`ChecksMixin._grab_in_its_light`, docs/READINGS_PLAN.md §3). One keeping its stream open (`ChecksMixin.keeps_stream`) or alone on its camera does not use it |
| `mqtt.py` | MQTT topics, Home Assistant discovery messages, the bridge (connect, publish, commands; a connect that fails is closed, `_close_unconnected`, since aiomqtt 2.5.1 leaves it open) |
| `webrtc.py` | A Home Assistant camera's video over WebRTC (`WebRtcFeed`): `camera/capabilities` and `camera/webrtc/offer` on Home Assistant's WebSocket API, aiortc with no ICE servers and H.264 only, on a thread with its own event loop; aiortc's receiver gives its encoded frames to a `_Tap` instead of its decoder (private names of the pinned aiortc, checked), `packets` gives them as `av.Packet` from the first key frame (`is_key`) |
| `ha_events.py` | Home Assistant WebSocket: state changes of trigger entities, entity registry (reading it, and switching on what a sensor's Settings → Home Assistant chose: `enable_entities`), a camera's own stream (`camera_stream`), devices Home Assistant found and are not added yet (`discovered`: the ESP32 guide) |
| `lights.py` | A sensor's light: switched on for checks and while someone looks, shared by both |
| `backbones.py`, `detectors.py`, `readers.py` | The three AI models and their registries (`*.json`): embedding backbone (state sensors), object detector, number reader (and the wheel reader for mechanical counters, `readers.WheelReader`; trained with `tools/wheelreader`) |
| `dials.py` | A mechanical counter's pointer dials, read without a model: each cut from the plane the counter is read in, its needle found by being redder than the dial's face (or, without colour, the dark part joined to its middle: `_dark_needle`; where that finds none, the darkest drop-shaped wedge against the face beside it, with a colour cast taken away and not on a dark face: `_pale_pointer`), its direction from its own hub to its tip, a probability over the positions the wheel decoder takes (`readers.wheel_decode` reads wheels and dials together); a turning dial's needle (`read_turning`: the circle inside its region); a gauge's needle (`read_long_needle`: the longest run of ink from a pivot near the middle, red first or a tapped colour, its angle the main axis of that ink; `read_gauge` in the gauge's circle, `gauge_value` its value from the marks of the scale, docs/GAUGE_PLAN.md); `place_picture` cuts a gauge's circle from the plane of its region for History and Review |
| `turns.py` | A turning dial's turns between checks (pure logic): a move counted once the next reading agrees with it, jitter and jumps left out, the count started again after a gap or a move too far to be sure of; the flow is `readers.counter_rate` of the turns (docs/TURNING_DIAL_PLAN.md) |
| `change_limit.py` | Counters: how much the value may go up since the last accepted reading — what it learns, time not seen (pure logic; the engine keeps a `Watch` per sensor) |
| `plates.py` | Licence plates in vehicle boxes (registry `plates.json`, never bundled): a plate model is a finder (PP-OCR's text detector or a YOLO plate finder) and a reader (PP-OCR or a plate reader); comparing a read with the household's plates (`distance`, `match`) |
| `faces.py` | Faces in person boxes (registry `faces.json`, never bundled): finding them (YuNet), the quality gate (`problem`; `look_rank` ranks a face before it is recognised), aligning, evening out the light (`even_light`), embedding, telling who it is |
| `sounds.py` | The sound model (registry `sounds.json`, never bundled) and its sounds; levels and the line a window must reach; clips (AAC, speech silenced); the head for own sounds (`SoundHead`) and the everyday sounds every head starts from (`ced-tiny-other.npy`); a built-in sound taught with clips (`correct`: heard from them too, held back by clips that are not it) |
| `advice.py` | A threshold suggested from review answers, one way for every sensor kind (`threshold_advice`); what each kind's answers are, and setting one: `api/advice.py` |
| `classifier.py` | The small per-sensor classifier ("head") on top of the backbone |
| `teach.py` | Object sensors: comparing detected boxes with the boxes the user taught |
| `imaging.py` | Decoding (also decoded small where that is enough: change signatures, thumbnails), regions (ROI), crops, a reading sensor's region straightened (`region_image`) and the plane it is read in (`reading_plane`, `Plane`: where pointer dials are cut from; `meter_face` for placing them), change signatures, drawing boxes, what a picture sent to Home Assistant tells about itself (`frame_exif`) |
| `uploads.py`, `bundle.py` | Uploaded files (images, ZIP, video) → frames; sensor export/import bundles |
| `backup.py` | A backup of everything (database copy + files, by the parts of `settings.BACKUP_PARTS`) and restoring one: staged, swapped in, undone on failure |
| `redact.py` | Masks credentials in URLs, messages and log lines |
| `esphome.py` | The ESP32 guide's ESPHome file for a board and kind (the packages in `esphome/`, the user's Wi-Fi and passwords left as fields the page fills in, never sent to the app), a device's stream and snapshot addresses, the device behind a sensor's address in Home Assistant's registries with its controls (`device_controls`), the media players with the integration each comes through (`media_players`), which device actions may tell a device's stream password (`password_services`), and a sensor's light: its camera's flash (`flash_of`), whether the light is that flash (`own_flash`) and, for the light in the settings, how it is switched and why (`camera_light`); a camera reached by a host name is found by its address (`address_of`) |
| `timing.py` | One check's clock, in a context variable: when its frame was asked for (the time in the EXIF of every picture sent: `imaging.frame_exif`), how long each part took and how long it waited for a model run (`step`, `lap`, `slot`; logged at debug level at the end of `run_once`) |

### `engine/`

`Runtime` is put together from one mixin per part. They all build on `RuntimeBase`
(`base.py`: the shared state and the few methods every part uses), and each part inherits the
parts it uses — its class line says what it depends on:

```
Runtime ── ChecksMixin ──┬─ ObjectChecksMixin ── FacesMixin, PlatesMixin, TeachingMixin ── ModelsMixin ── TrainingMixin
        │                │                    └─ PublishingMixin
        │                ├─ ReadingChecksMixin ── ModelsMixin, PublishingMixin
        │                └─ SoundMixin ── ModelsMixin, PublishingMixin
        ├─ HistoryMixin ── PublishingMixin                (all of them on RuntimeBase)
        └─ RemindersMixin ── PublishingMixin
```

| File | Part |
|---|---|
| `base.py` | `RuntimeBase`: the shared state (`__init__`), loading a sensor, its live state, waking it |
| `runtime.py` | Lifecycle (start/stop), sensors coming and going, waking a sensor, triggers |
| `state.py` | `SensorConfig` (a snapshot of a sensor row) and `LiveState` (everything a sensor knows between checks) |
| `logic.py` | Pure decisions, no I/O: debouncing object tracks, review, triggers, when to check next (on the moments the sensors on a camera have in common: `aligned`), looking for a face while a person is there (`steer_face_burst`), reading a plate while a vehicle comes (`steer_plate_burst`, `follow_plate_burst`: not for a vehicle where one was a minute before nor one too far to read (`plates.readable`), at most `PLATES["burst_max_s"]`), the pace of a burst (`burst_pace`), whether a sound is heard (`hear`) |
| `checks.py` | Each sensor's loop, change detection (probe), the frame of a check (`grab`: the stream kept open for faces and plates, `keeps_stream`; where it looks closely and for what, `stream_focus`, `stream_scan`, which skips a frame while the checks' model runs fill `RUNTIME["max_concurrent_inferences"]`), the light (for every check or only when the frame is dark; an ESP32 camera's own flash asked with the picture: `_own_flash`), `run_once` and the state sensors' check |
| `objects.py`, `reading.py` | The check of an object sensor (with its questions in Review; what a burst for a face leaves behind, its best look or a name it never confirmed: `follow_face_burst`; and "last seen" read back from the history at start: `restore_last_seen`) and of a reading sensor (a turning dial: `_run_flow`) |
| `second_look.py` | A rejected counter reading read again from the same picture with its region moved a little, and when those looks count (pure logic; `reading.py` makes them) |
| `models.py` | Loading and switching the three AI models; `detect_objects`, `read_number` |
| `sound.py` | Sound sensors: the sound model (on first use), listening (`_listen`, every hop instead of a check), deciding and publishing each sound, history rows, clips, review questions, own sounds (`train_sound_head`, the room's windows), recording one from the stream (`start_recording`, `stop_recording`) |
| `teaching.py` | Taught boxes of object sensors (index, embeddings); the comparison step of a check (`apply_taught`: a box at the same place as in the last check reuses its embedding, `teach.reusable`, kept in `LiveState.taught_seen`) |
| `plates.py` | Licence plates on object sensors: the plate model (downloaded and loaded in the background, let go when unused), the household's cars (own labels of a vehicle class become cars: `adopt_car_labels`), the plate step of a check (`apply_plates`, with the plates a stream saw between two checks: `_plates_between`, each read counting like a check's own in `_name_car`), its events (`announce_plates`), learning a car's look from its plate (`learn_from_plates`), how a car is known (`identified_by`) and cars that share a look (`grouped`) |
| `faces.py` | Faces on object sensors: the face model (downloaded and loaded in the background, let go when unused), the index of the people's taught faces (shared by every sensor), the face step of a check (`apply_faces`, with the faces a stream saw between two checks: `_looks_between`, `_name_between`), each person's own entities (where they are seen, when they were last seen) |
| `training.py` | Training the state sensors' heads; embeddings of samples |
| `benchmark.py` | The speed test: every sensor paused and every model let go, then each chosen model downloaded when needed, loaded, run on the sensor's camera or microphone and let go; what was downloaded only for it deleted again |
| `publishing.py` | Discovery and values to Home Assistant (pictures and object attributes only when they change, or now and then: `_send_on_change`; an object's snapshot: `_send_snapshot`; what the sensor's Settings → Home Assistant leaves out is not sent), the review queue entity, commands from it |
| `history.py` | History clean-up by age and size, disk use |
| `reminders.py` | The review reminder: a notification in Home Assistant (and a push) when frames waited long |

## How one check flows

```
sensor loop (checks._sensor_loop)          woken by: its interval, a trigger entity (runtime),
  │                                        change detection (checks.probe), the UI, an MQTT command
  ├─ load_sensor → SensorConfig            a fresh snapshot of the row, every pass
  ├─ light on? (checks._light_before)      lights.py, frames thrown away while it warms up; one light
  │                                        and picture for the sensors on the camera with the same light
  │                                        asking now (checks._grab_in_its_light)
  ├─ grab a frame (sources.FrameGrabber)   → LiveState.frames (the UI labels these); one picture
  │                                        for every sensor on the camera asking now (shared_frames.py)
  ├─ decode (imaging.decode)
  └─ by kind:
      state sensor   → checks._run_states  backbone embedding → head → probabilities
      object sensor  → objects._run_objects detector → taught boxes (teaching) → faces → tracks (logic)
      reading sensor → reading._run_reading reader → parse → plausibility (change_limit) → debounce
        a turning dial → reading._run_flow  its needle (dials.read_turning) → turns.observe → the flow;
                                           a move starts a burst of checks
  sound sensor (instead of all of the above, every hop): sound._listen  what the stream received →
      levels → loud enough? → model (sounds + embedding → own sounds' head) → logic.hear → clips
        │
        ├─ publish (publishing._send → mqtt.MqttBridge.publish)   state, attributes, image (its EXIF:
        │                                        when the frame was asked for, the part it shows)
        └─ history: a Prediction row + frame, when the value changed or the frame goes to review
```

Each part of a check is timed (`timing.step`; a wait for a model run apart: `timing.slot`); a new
part or a new wait for a model run uses them, so the debug line stays complete.

A camera problem makes the sensor *unavailable* (its availability topic `offline`); any other
error is kept in `LiveState.error` and shown in the UI.

## Data

- **SQLite** (`<data>/visionstate.db`): `sensor` (+ `state`), `sample` (+ `sample_label`,
  `embedding` cache), `prediction` (the history and the review queue), `reading_stat`,
  `reading_watch` (a counter's limit between readings), `model_info` (per sensor), `setting` (global settings as JSON), `person` (+ `face`,
  `face_embedding` cache: the people taught by face, shared by every sensor).
- **Faces** (`<data>/faces/`): crops of the people's taught faces — in the app's own storage, not
  the media folder (see `storage.Storage.face_path`).
- **Files**: `<data>/samples/<sensor>/` (training images; for object sensors the crops of taught
  boxes — next to the database that lists them, so a backup holds both), `<data>/thumbs/sample/`,
  `<data>/heads/` (trained heads, `<sensor id>.npz`; a sound sensor's room, `<sensor id>.room.npy`), `<data>/models/` (downloaded models; models and thumbnails are
  left out of backups); `<media>/history/<sensor>/` and `<media>/thumbs/history/`; sound clips of
  the history in `<data>/clips/<sensor>/` (`Storage.history_path` puts a clip there by its suffix). Versions before
  the move kept training images in `<media>/samples/`: they are read there until
  `engine.HistoryMixin.move_samples` has copied them (`settings.SAMPLES_MOVE`). A file is removed
  only after the row that lists it (`db.Database.after_commit`), and an image that is gone anyway
  is left out of training and of the taught boxes instead of stopping the sensor. The history clean-up
  (`engine.HistoryMixin.cleanup_history`) also removes frames no row lists, once they are old.
- **Object sensors' taught boxes** are `sample` rows with `object_label`, `detected`, `box` and
  `score`; own labels live in `sensor.objects["custom"]`. Readings and object events are
  `prediction` rows (see `db.py`).
- **Sound sensors' taught clips** are `sample` rows whose `object_label` is an own sound's key or
  `other`, the file a clip; own sounds live in `sensor.sound["custom"]`.
- **Settings of a sensor** that have many fields (`triggers`, `objects`, `reading`, `sound`, `review`) are
  stored as JSON and always read through `settings.merge_*`, so a field added later gets its
  default for existing sensors without a migration.

## Frontend map (`visionstate/frontend/src/`)

| Where | What |
|---|---|
| `lib/api.ts` | The only place that builds API URLs; one function per endpoint |
| `lib/types.ts` | Types of what the API returns |
| `lib/app.svelte.ts` | Shared state: config from `GET /api/v1/config`, status polling, the last restored backup (Settings is made again with it) |
| `lib/router.svelte.ts` | Hash routes (`paths`), a page's query (`route.query`, `setQuery`) |
| `lib/history.ts` | The history filter: from and to the page URL, and as the API takes it |
| `lib/poll.ts` | Polling that rests while the page is hidden (`pollWhileVisible`: status, dashboard, sensor page) |
| `lib/ui.ts` | UI constants (tabs per sensor kind, wizard texts); `tokens.css` colours, type, spacing |
| `lib/objects.ts`, `lib/reading.ts`, `lib/sound.ts`, `lib/roi.ts`, `lib/format.ts`, `lib/esp32.ts` | Helpers: names and colours of objects and own labels, reading values and units, sounds, region geometry, formatting, what an ESP32's check says (the guide and the source picker, which offers an ESP32 of ours first) |
| `pages/` | Dashboard, the new sensor wizard (`NewSensor.svelte`; its Detect step per kind in `pages/wizard/`), the ESP32 guide (`Esp32Device.svelte`: it hands the wizard the new sensor through `lib/prefill.svelte.ts`, in memory, so the password never goes into the URL), Review, History, People, Settings, and `SensorPage` with one file per tab in `pages/sensor/` (its History tab is `HistoryView`) |
| `lib/components/history/` | `HistoryView` (filters, list, paging, new rows) shared by the History page and the History tabs, and one row component per sensor kind |
| `lib/components/` | Building blocks (region editor, frames with boxes, editors for triggers, reading, a counter's pointer dials (`DialsEditor`, on the meter face `POST /preview/read` returns), a counter's own crop per wheel with the upright region `POST /preview/reading-region` returns (`WheelCropPreview`, in the reading editor), an ESP32 camera's *Picture orientation* in a sensor's settings (`CameraOrientation`), a reading sensor's *Correct rotation and perspective* switch shown with the region (`StraightenSwitch`), *Edit: Counter | Dials* or *Region | Gauge* (`CounterDialsSwitch`), a gauge sensor's gauge placed on the straightened picture, its marks and needle colour tapped on it (`GaugeEditor`), what is done to a whole region (`RegionButtons`), states, limits that inherit (`LimitsEditor`)…). Shared by the sensor kinds: `LabelPicker` (a model's labels, popular first: objects and sounds), `LiveChips` (what a sensor finds now), `ProbBars` (scores against thresholds: states and sounds), `EntitiesCard`, `ReviewAnswers` (yes / one of yours / a new one / no / skip: faces and sounds), `ReviewRulesEditor`, `ThresholdAdvice` (a threshold suggested from the answers, *Use* to set it) and `AdviceCard` (all of a sensor's, at the top of its Settings: every kind), `TabBar` (a sensor's tabs: what does not fit goes under *More*, the open tab stays in the row); each kind gives them its data (`objectPicker`, `soundPicker`, `objectChips`, `soundChips`). `sound/`: the clip player (video or sound, played after a tap), the level chart, the sound editor, the stream field, teaching a clip, the review question, recording from the stream (`SoundRecorder`), trimming a clip by its ends (`ClipTrimmer`) and an ESP32's microphone on the Live tab (`DeviceCard`) |

## Recipes

**A new setting of a sensor** (say, for reading sensors):
1. Default in `settings.READING_DEFAULTS` (limits in `READING_LIMITS`); `merge_reading` fills it in.
2. Accept it in the input model (`api/common.py`, `ReadingIn`).
3. Use it in the engine (`engine/reading.py`).
4. UI: the type in `lib/types.ts`, the field in its editor (`lib/components/ReadingParams.svelte`);
   defaults and limits come from `/config`, never hard-coded.
5. Tests: backend (`tests/test_reading.py`), and an e2e step when it changes the UI.

**A new sound** (one the model can hear): an entry in `sounds.json` (`group`, `classes`, `threshold`,
`device_class`, an icon of the set Home Assistant ships). Its key never changes once released, and
no two sounds share a class (`tests/test_sound.py` checks). The picker lists it by its group;
its threshold is a best guess users tune; `popular` (shown first) is for the ones recognised well
on real recordings (docs/SOUND_PLAN.md §5).

**A new Home Assistant entity**: its topic in `mqtt.topics` / `object_topics`, its discovery
config in the builder of its kind in `mqtt.py` (`_state_entities`, `_object_entities`,
`_reading_entities`; every sensor's: `discovery_messages`), when it can be chosen its line in
`mqtt.entity_options`, the value from the engine through `self._send`, removal in
`MqttBridge.remove_discovery`. Unique IDs and topics are never changed once released (entity IDs
in Home Assistant hang on them). A sensor's own entity id goes in `mqtt.SENSOR_ENTITY_IDS`, so no
object class, own label, person, car or sound gets it as its key (`mqtt.key_clashes`); a topic Home
Assistant sends commands on goes in `mqtt.COMMAND_TOPICS`, so removing a sensor never empties it.

**A new column**: the field in `db.py`, a new `SCHEMA_VERSION` with its entry in `MIGRATIONS`, and
a test that an old database is upgraded (see `tests/test_entity_ids.py`). Then a backup made by the
new version: `python -m tests.backup_fixture` (in `visionstate/backend`), committed —
`tests/test_backup.py` asks for it.

**A new table or folder of data**: its part in `settings.BACKUP_PARTS` (a folder that is made again
by itself: `BACKUP_LEFT_OUT`), so backups hold it; `tests/test_backup.py` fails until it is there.
A folder is a `Settings` property under the data or media folder.

**A new API endpoint**: in the `api/` file of its topic, input as a pydantic model, its function
in `lib/api.ts`, its type in `lib/types.ts`.

**A new history event**: its name in `settings.HISTORY_EVENTS`, which rows it matches in
`EVENT_ROWS` (`api/history.py`; every filter becomes SQL in `history_query`, nowhere else), its
label in `HISTORY_EVENTS` in `lib/ui.ts`.

**A new AI model**: a new entry in the registry JSON (never change a released one's file or
inputs), with its measured footprint (`ram_mb`, `time_ms`, `accuracy`; see `backbones.Footprint`).
`tests/test_models.py` checks every entry against real inputs once it is downloaded
(`python -m visionstate.backbones models --all`, as CI does).

**A new camera setting or preset** (how an ESP32 camera of ours is set up for a sensor): a setting
is read from the snapshot in the firmware (`asked_settings`, `apply_settings_` and `settings_text` in
`esphome/components/visionstate_stream/visionstate_stream.cpp`) and in the app
`settings.CAMERA_SETTING_KEYS` with its choices or limits (`CAMERA_*`), `CameraSettingsIn` in
`api/common.py` and `CameraSettingsEditor.svelte`; `tests/test_esphome.py` fails until the firmware
and the app agree. A preset is only values: `settings.CAMERA_PRESETS` (and `CAMERA_PRESET_BY_KIND`
if a kind should start from it). Measure on a board how long a change takes to settle
(`SETTLE_PICTURES*`).

**A new page or tab**: the route in `router.svelte.ts` (tab: `TABS_BY_KIND` in `ui.ts`; a section of a
sensor's Settings: `SETTINGS_SECTIONS` and `SETTINGS_SECTION_LABELS`, its cards in `SettingsTab.svelte`), the page
in `pages/`, and an e2e test in `e2e/ui.spec.ts` on all three devices.
