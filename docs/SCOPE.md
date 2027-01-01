# Scope & Design Decisions

> The design as built, the decisions behind it, and the roadmap. Update it in the same change as
> the decision. How to use the app: [`visionstate/DOCS.md`](../visionstate/DOCS.md); where the code
> is: [`ARCHITECTURE.md`](ARCHITECTURE.md); channels and releases: [`RELEASING.md`](RELEASING.md).
> Setting names below are keys in `settings.py`, which holds their values.

## 1. Vision

A Home Assistant app (formerly "add-on") that lets anyone teach a local AI to recognise
**states** in camera images — e.g. a garage door being `open`, `closed` or `partial` —
and exposes the result as a regular Home Assistant sensor. Training happens by clicking
the matching state on a live image, or by bulk-uploading images/video. Everything runs
locally, on any CPU, with a polished UI inside Home Assistant.

A second sensor kind, **object sensors**, finds common objects (people, cars, animals …) with a
pretrained detector, and a third, **reading sensors**, reads a number from a display or the wheels
of a meter. Neither needs training. A fourth, **sound sensors**, listens to a stream's sound and
recognises sounds (sirens, alarms, a dog) with a pretrained model, and the household's own sounds
taught from a few clips.

## 2. Goals / Non-goals

**Goals**
- Generic: works with any camera Home Assistant knows about, plus direct URLs.
- Runs on Intel/AMD (amd64) and Raspberry Pi 4/5 and other aarch64 boards, CPU only — any
  64-bit x86 CPU (x86-64-v1), so also virtual machines with a generic CPU type.
- Very low effort to train: good results with ~10–30 images per state.
- Simple, polished UI via HA Ingress.
- Public, well-documented, configurable, multi-arch builds.
- Import/export of sensors with their training images.

**Non-goals (for now)**
- Tracking objects across frames (identities, paths, line crossing), zones within one sensor,
  custom-trained detectors.
- Multi-label sensors (the data model allows this later, see §10).
- Understanding speech: a sound sensor may know *that* someone speaks, never *what* is said (no
  transcription, keywords or speaker recognition) — see [`SOUND_PLAN.md`](SOUND_PLAN.md) §6.
- Cloud training or cloud inference; telemetry of any kind.
- armv7 / i386 (deprecated by Home Assistant).

## 3. Terminology

| Term | Meaning |
|---|---|
| **Sensor** | One thing to recognise, e.g. "Garage door". Becomes one HA device with entities. Its **kind** is `single_state` (learned states), `objects` (detector), `reading` (a number) or `sound` (sounds in a stream), fixed at creation. |
| **State** | One possible value of a sensor. Has a display name ("Open") and a key (`open`, derived from the name, used in HA). |
| **Source** | Where images come from: HA camera entity, HTTP snapshot URL, RTSP stream, or upload. A sound sensor's is a stream with sound (RTSP or HTTP). |
| **ROI** | Region of interest — a rectangle, or a polygon (up to `ROI_MAX_POINTS` corners), cropped from the frame before classification; outside a polygon is filled with a neutral colour. |
| **Sample** | A stored full frame with a state label; the ROI is applied when embedding, so moving the ROI never loses data. |
| **Backbone** | Pre-trained vision model that turns an image into an embedding vector. |
| **Head** | Small per-sensor classifier trained on embeddings. |
| **Trigger** | Something that makes a sensor check its camera besides the regular interval. |
| **Detector** | Pretrained object detector used by object sensors (registry `detectors.json`). |
| **Class** | One object type an object sensor looks for (a COCO label, e.g. `person`). |
| **Reader** | Text recognizer used by reading sensors (registry `readers.json`). |
| **Wheel reader** | Model that reads how far each wheel of a mechanical counter has turned (registry `readers.json`, `wheel_readers`). |

## 4. Platform & deployment

- Home Assistant app with **Ingress** (sidebar panel, HA handles authentication); requests
  from anything other than the Ingress proxy are refused.
- Architectures: `amd64`, `aarch64`. Prebuilt images on GHCR, pulled by Home Assistant.
- Two release channels, stable and beta ([`RELEASING.md`](RELEASING.md)).
- Also runs as a plain Docker container on a machine of its own (`compose.yaml`, 2026-12-14),
  configured by environment variables, with a long-lived HA token for cameras, triggers, lights and
  notifications. A light path, not a second product: no login of its own (complexity, a false sense
  of safety, and questions about logging in from people who run it in Home Assistant). Who reaches
  it is limited by binding the port to the machine, `VISIONSTATE_ALLOWED_CLIENTS` (addresses and
  networks; the container itself always, for its healthcheck) and, for anything beyond the home network, a reverse proxy
  with a login. Against DNS rebinding (a web page that points a name of its own at the app and uses
  it from the visitor's browser, so from an allowed address) a request must be sent to an address,
  `localhost` or a name in `VISIONSTATE_ALLOWED_HOSTS` (found in the branch review). Not chosen for now: a login, and triggers, lights and notifications without Home
  Assistant (over MQTT), which would make it usable with no Home Assistant at all.
- MQTT broker discovered automatically through the Supervisor services API
  (`services: mqtt:want`); manual override via app options.

## 5. ML approach

**Embedding + lightweight head** (transfer learning without fine-tuning):

1. Grab frame → crop ROI → letterbox to a square → normalise.
2. Backbone (ONNX Runtime) → L2-normalised embedding (CLS token + mean of patch tokens).
3. Per-sensor head: logistic regression (`C=30`, class-balanced) → probability per state.
4. Post-processing → published state (§7).

Why: training takes about a second even on a Raspberry Pi, works with few samples, and every
new label retrains immediately. Embeddings are cached per sample (keyed by backbone and ROI),
so retraining only runs the backbone on new or changed samples.

**Backbones** (registry: `backend/visionstate/backbones.json`):

| ID | Model | Use |
|---|---|---|
| `dinov2-small-q8` | DINOv2 ViT-S/14, 8-bit quantised (bundled) | Default everywhere |
| `dinov2-small` | DINOv2 ViT-S/14, fp32 (downloaded on demand, SHA-256 checked) | Optional, slightly more accurate |
| `dinov2-base` | DINOv2 ViT-B/14, fp32 (downloaded on demand, 347 MB) | Fast PCs; separates objects best |

- Each registry entry carries a rough footprint for **Compare and manage the models** in Settings
  (`backbones.Footprint`: extra memory, time per check on 4 threads of a desktop CPU, an accuracy
  rank within its kind), measured when the model was added. Texts and footprint may be updated in a
  released entry; its file and inputs never change.
- Memory before speed, since many run Home Assistant on small machines: ONNX Runtime runs without its
  memory arena (`backbones.cpu_session`), which kept the largest working memory any image had needed
  for the rest of the run (D-FINE S about 150 MB on Home Assistant OS), and every check ends with
  `backbones.trim_memory`, as glibc kept the freed memory as well. With the default models the app
  is about 190 MB smaller (a test installation with nine sensors and faces: 943 → 677 MB) for
  about 6 % more time per check. The footprints of the detectors were measured again this way.
  glibc also gives every thread (streams, model runs) memory of its own and keeps it, so the image
  allows two (`MALLOC_ARENA_MAX` in `visionstate/Dockerfile`), and a stream's scan for faces and
  plates trims after each scan too: a test installation with one doorbell sensor scanning faces and
  plates on a stream peaked at 942 MB without these and at 853 MB with them, the same as before it
  scanned on the stream at all (821 MB).
  ONNX Runtime's threads do not spin while they wait for work (`backbones.cpu_session`): by
  default they keep cores busy between runs, CPU taken from Home Assistant on the same machine.
  Measured again (2026-11-03, D-FINE N/S/M and DINOv2 small, spinning on against off): with no more
  threads than free cores spinning was 0–11 % faster for up to 250 % more CPU (a 12-core desktop, a
  2-vCPU VM); with more threads than cores, 75–127 % slower (the VM with 4 threads); a user's
  Ryzen V1500B NAS VM was sometimes faster, sometimes slower, and unstable with 8 threads. Shared
  and virtual CPUs are where most installations run, so spinning stays off and is not an option.
- **Threads per model run** (`backbones.inference_threads`): one per physical core unless the user
  chooses a number (Settings → AI model; it reloads the models, no restart). Not capped by
  default: on the desktop the light models were fastest at 4–8 threads, but D-FINE M kept gaining
  up to all 12 cores (321 ms at 4, 193 ms at 12). The choice is for shared CPUs: a user's NAS VM
  with 4 vCPUs (so 4 threads) and one guaranteed core was slower than with 2 vCPUs (D-FINE N 1.7 s
  against 0.97 s).
  The speed test shows the threads and the CPU features (AVX2, ASIMD…) so reports compare.
- DINOv2 base, evaluated (2026-10-11) with the crops of the 14 objects in the CC0 test photos, each
  also changed in light, framing, blur, JPEG quality and night colours: the gap between the same
  object changed (5th percentile) and other objects of its kind (90th percentile) was 0.12 for base
  fp32, 0.08 for small fp32, 0.06 for small 8-bit — and 0.04 for base 8-bit, whose quantisation
  squeezes everything together (other objects of a kind around 0.82), so base is offered in fp32
  only; fp16 saved disk but used more memory on CPU. Base needs slightly stricter teaching limits
  (`settings.TEACH_BY_BACKBONE`).

- MobileNet was dropped: the available ONNX exports only expose classification logits.
- Switching backbone retrains every sensor from its stored samples.
- Runs on the CPU only (`backbones.cpu_session`; ONNX Runtime's other providers, such as its
  Azure provider, are never offered or used). GPU/Coral
  were assessed and deliberately not pursued (little gain for this workload; Coral cannot run
  the transformer model and is often in use by other software).
- Heads of another format (`classifier.HEAD_FORMAT`), or for another backbone, are retrained
  automatically at startup, from the stored embeddings. Until a sensor has a head again its checks
  publish nothing (no "unknown" after an update).
- The head is logistic regression in NumPy (`classifier.fit`, L-BFGS): the objective of
  scikit-learn's `LogisticRegression` (lbfgs, L2 on the weights, balanced class weights), which
  trained the heads until 0.10 — importing scikit-learn and SciPy cost about 90 MB of memory on Home
  Assistant OS. The problem is convex: on real embeddings the heads matched a fully converged
  scikit-learn to within 0.05 percentage points (scikit-learn's own default stopping point is
  less exact). Its old heads (pickles, `<id>.joblib`) are retrained once. Each training puts
  `classifier.LEGACY_MARKER` in that file: an older version the app is taken back to (or that
  restores its backup) cannot read it and retrains from the stored images, as it does with a broken
  head — finding no file, it would call the sensor untrained until the next label, and an old pickle
  lacks the newer labels. Coming forward again, a head older than the sensor's model
  (`ModelInfo.version`, which the older version raised) is retrained too.
- **Quality check:** after each training, cross-validated predictions give the accuracy, the
  confusion matrix and a list of *possibly mislabelled* samples (label ≠ out-of-fold prediction).
- Not implemented: training-time augmentation (not needed so far), fine-tuning.

**Object sensors** use a pretrained detector instead (registry `backend/visionstate/detectors.json`,
with the 80 COCO labels, their keys, groups and the popular ones):

| ID | Model | Use |
|---|---|---|
| `dfine-s-coco` | D-FINE S, COCO, fp32 ONNX (bundled, 42 MB) | Default |
| `dfine-n-coco` | D-FINE N, COCO, fp32 ONNX (downloaded on demand, 15 MB) | Faster, misses more |
| `dfine-m-coco` | D-FINE M, COCO, fp32 ONNX (downloaded on demand, 79 MB) | Fast PCs; finds more small and hidden objects |
| `dfine-l-coco` | D-FINE L, COCO, fp32 ONNX (downloaded on demand, 125 MB) | Fast PCs; the most accurate |

D-FINE X (251 MB) was left out: twice the size of L for little more. At the default 60 % threshold
M and L find the same objects in the test photos as S, with fewer weak false boxes, so the
threshold is the same for every detector.

1. Crop the ROI's bounding box plus a margin (`DETECTION["context_margin"]`) so edge objects are
   seen whole; stretch to 640×640 (no letterbox), scale to 0–1.
2. DETR-style outputs (300 queries × 80 class logits, cx/cy/w/h boxes) → sigmoid → per-class
   non-maximum suppression → boxes mapped back to the frame.
3. An object counts when its bottom centre is inside the ROI (polygon aware), its score is at
   least the sensor threshold (default 60 %) and it is at least `min_size` of the region.
4. Per class: on after *N* checks in a row (`debounce`, default 1); off after `clear_after_s`
   (default 30 s) without it.

**Teaching object sensors** (`teach.py`, `api/teach.py`, tunables `settings.TEACH`). The detector
is never retrained (that needs a GPU and many labels, and a few examples make it forget what it
knew). Instead a second step compares boxes with boxes the user taught:

- A taught box is a `sample` row (the crop of the box plus `crop_margin`) with `object_label`
  (`none` = not what the detector said, a class, or an own label), `detected` (the detector's
  class; `None` = a box it missed, drawn by the user), `box` and `score`. Own labels live in
  `sensor.objects["custom"]` as `{key, name, parent}`; each active one (its parent class still
  selected) gets the two entities a class gets, and counts for its parent too.
- Each check: the counted boxes of every class that has taught boxes (at most `max_checked`, most
  certain first) are embedded with the DINOv2 backbone (always loaded) and compared with the taught
  boxes (cosine similarity, best per label). A box takes the closest label only when it is at
  least `match_similarity` (0.88) and beats the next label by `margin`; otherwise the detector's
  answer stands. Measured on CC0 photos: the same object in other light or framing scores
  0.87–0.97, other objects of the same kind mostly below 0.7.
- An object that stays (its box overlaps a box of the last check by `keep_iou`, 0.6) keeps the
  taught answer it had while it is at least `keep_similarity` (0.8) to that label: a parked car
  measured 0.94 between two checks seven minutes apart, and a 2 % shift of the detector's box
  alone costs 0.04 — enough to flip it around 0.88 every few checks. Such boxes carry `kept`.
- Unsure (`ask_similarity` 0.75 up to `match_similarity`, to an own label of the box's class): the
  box carries `ask`, counts neither for nor against that label (it keeps its published state), and
  goes to the review queue ("Is this Our car?", a history row `published_key = "ask"`, reason
  `ask`) — one waiting question per label, at most one per review cooldown, none with review off;
  about a face up to `FACES["ask_burst"]` (waiting, and per cooldown), `FACES["ask_gap_s"]` apart,
  and an answer resets that person's cooldown.
  Yes/no teach the box from that history frame (as the label / as its class); answering again
  replaces that taught box. Below 0.75 it is simply not that label.
- Switching off needs `DETECTION["clear_misses"]` (2) checks in a row without the object as well
  as `clear_after_s`; a missing object is looked for again after `recheck_s` (5 s) instead of at
  the next interval (`LiveState.recheck_at`).
- Results: `filtered` (not counted, still shown dashed; a history row "filtered" when a class
  starts being filtered, at most every `filtered_record_cooldown_s`), another class (`was` keeps
  the detector's), or an own `label`.
- Once a missed box was taught, the detector also returns boxes down to `rescue_floor`; up to
  `max_rescue` of those that overlap no counted box are compared and counted (`rescued`) when at
  least `rescue_similarity` (0.9) to a taught box. Drawing a box tells whether the detector sees
  anything there at all (`seen`).
- Nothing changes for a sensor until something is taught; **Use what you taught** off skips it.
  The analysed frames of the last checks are kept (`frames_kept`) so a box can be taught a while
  after it was shown. Export/import carries taught boxes and own labels.
- **Tunable** (`settings.TEACH_TUNABLE`): `match_similarity`, `keep_similarity`, `ask_similarity`,
  `rescue_similarity` and `rescue_floor` can be set by the user, globally (DB setting `teach`,
  `GET/PUT /api/v1/teach-limits`) and per sensor (`objects["teach"]`); unset values inherit.
  `settings.merge_teach`: the backbone's defaults (`TEACH`, with `TEACH_BY_BACKBONE` on top) <
  global < sensor. Asking and keeping must not start above a match (refused by the API). A user's
  value stays when the backbone changes; the UI says to look at it again.

**Reading licence plates** (`plates.py`, `engine/plates.py`, `api/plates.py`; registry
`plates.json`, tunables `settings.PLATES`, per sensor `objects["plates"]` with
`settings.PLATE_DEFAULTS`). The research, the benchmark, the licences and the decisions are in
[`PLATE_RECOGNITION_PLAN.md`](PLATE_RECOGNITION_PLAN.md). In short:

- Off by default; on only for a sensor that looks for a vehicle (`settings.VEHICLE_CLASSES`),
  after a confirmation. A plate model is a finder and a reader; the default is open (Apache-2.0:
  PP-OCRv6 small text detection and recognition), the others (fast-alpr's YOLOv9 plate finder and
  global plate reader) state no licence for their weights and are chosen only with
  `plate_model_accepted`. Never bundled; downloaded and loaded in the background like the face
  model, let go when no sensor reads plates.
- Each check: vehicle boxes (the largest first, at most `PLATES["max_vehicles"]`, wide enough) are
  cut from the full frame; the finder finds the plate (the text finder every text, kept only when
  the read looks like a plate: `plates.looks_like_plate`; two lines of a plate read line by line)
  and the reader reads it, and once more straightened (`plates.straighten`; the surer read is
  kept). The read closest to a car's plate wins (`plates.distance`: confusable
  characters and the plate's edge cost half). An exact read names the car at once, a close one when
  a second check of the same box agrees; a box keeps its car while no plate is read, and a sure car
  is carried for `recheck_every` checks without reading. A plate that is no car's is *unknown*
  after `unknown_after` equal reads.
- A car can also be taught by its look on each sensor (taught boxes under the car's key, teaching
  ran first: the box's `match`). When the look says a car and a read is at most the sensor's
  `objects["plates"]["look_distance"]` from that car's plate, it is that car at once; an exact read
  of another car, or a far plate read `unknown_after` times, overrules the look. With
  `objects["plates"]["learn"]` an exact, sure read on a box whose look does not know the car
  teaches that box as the car (origin "plate"; `PlatesMixin.learn_from_plates`, at most once per
  `learn_every_s` per car and sensor, up to `learn_max`: `settings.PLATES`; never from a box that
  overlaps another vehicle). A car's entities carry `identified_by` (`plates.identified_by`
  in `engine/plates.py`: plate, look or plate_and_look), sent only when it changes, and on a
  sensor that reads plates its own enum entity `<key>_identified` (`mqtt.IDENTIFIED_STATES`, a
  column of the Home Assistant tab: the on/off sensor stays on/off, so no automation breaks).
  Forgetting a car deletes its taught boxes on every sensor.
- Cars of the same look (asked for 2026-11-09: two white Teslas with different plates): a car's
  `look` is another car's key, one level deep. That car is the look of both: each keeps its own
  taught boxes, which count as that car's when the index is built (`SensorConfig.car_looks`), so
  unsharing undoes it (moving the boxes did not: tried on dev, a car made the look of another by
  mistake could not be taken back). Its plates move to a car of their own under it
  (`api/plates.py`); the cars under it are named by their plates only
  (`plates.grouped` gives such a box a `group`, and `teach.counts_for` counts it for both), so
  the look never guesses which of them is parked side-on.
- The cars are shared by every sensor (the DB setting `cars`: {key, name, plate, parent, look}; no plate:
  known by its look); a sensor gets each as an own label (`engine.with_shared`, not stored on the
  sensor) while it reads plates, and those whose look was taught on it. Every named vehicle is one:
  a new label of a vehicle class made while teaching is a car, and own labels of a vehicle class
  (from before, or brought by an imported sensor) become cars at start and after an import
  (`Runtime.adopt_car_labels`, keeping their key, so their boxes and entities stay). A sensor's
  export lists the cars taught on it as own labels; imported, they are the car of that key. Its
  `event` entity (`mqtt._object_entities`, events `settings.PLATE_EVENTS`) fires once per vehicle
  while it stays and per car or plate per `event_cooldown_s`; each event is a history row
  (`published_key` "plate", the plate in its detections). Unknown plates are only sent with
  `objects["plates"]["unknown"]` on; otherwise a read is not kept beyond the check's detections.

**Recognising people by their face** (`faces.py`, `engine/faces.py`, `api/faces.py`; registry
`faces.json`, tunables `settings.FACES`, per sensor `objects["faces"]` with `settings.FACE_DEFAULTS`;
the user's limits `settings.FACE_TUNABLE`).
Why it is a part of object sensors and not a kind, the research, the privacy rules and what is
left are in [`FACE_RECOGNITION_PLAN.md`](FACE_RECOGNITION_PLAN.md). In short:

- Off by default; on only for a sensor that looks for `person` (its Settings → Objects, or the wizard),
  after a confirmation that names what is stored and downloaded. The face models are never
  bundled: the first sensor that turns it on downloads them (`backbones.download` with progress)
  and loads them in the background — the sensor runs without faces meanwhile; a failed download waits for **Try again**. The last sensor
  turning it off lets the model go; its files can then be deleted (like any downloaded model not
  in use: `DELETE /api/v1/models/{kind}/{id}`, *Compare and manage the models*).
- The user's limits (`settings.FACE_TUNABLE`: the smallest face and the four similarities) work
  like the teaching limits: defaults (`FACE_DEFAULTS`, the similarities from the face model) <
  global (Settings, DB setting `faces`) < the sensor's own (`objects["faces"]`); an unset value
  inherits.
- Each check: person boxes (at most `FACES["max_faces"]`, new boxes first, then the ones searched
  longest ago) are cropped from the full frame in their upper part and tiled
  four to one YuNet run (640 × 640). One face counts for one person box. The quality gate (not
  cut by the frame's edge — the detector then guesses the eyes —, the face's width `min_face_px` —
  not the distance between the eyes, which shrinks as a head turns —, detector score, how far it
  is turned) makes a bad face *no face*, never *unknown*. Not its sharpness: that measured the
  camera (noise, lens, pixels) more than the face, and turned away faces the recogniser named
  right; a blurry face is *poor* below ([`FACE_RECOGNITION_PLAN.md`](FACE_RECOGNITION_PLAN.md) §12).
  Sharpness only keeps a face that matched nobody from counting towards *unknown*
  (`faces.clearly_seen`). A usable face is aligned on
  its five points (Umeyama + Pillow, no OpenCV), its brightness evened out (`faces.even_light`: a
  face in front of a bright sky is nearly black) and embedded as the mean of the face and its
  mirror image; cached embeddings carry `faces.EMBEDDING_VERSION`, so a change to that step
  recomputes them. The length of the model's raw embedding falls with the face's quality: below
  the recogniser's `min_quality` the face is *poor* (dark, grainy or blurry) — no face too, never
  named, asked about or taught (`faces.Recogniser.embed_with_quality`). The mirror image doubles the recogniser's time per
  usable face (its `time_ms` counts both); a poor face is not run mirrored, as it is not named.
- A person's score is the mean similarity to their `top_k` closest taught faces. Thresholds belong
  to the recogniser's registry entry (cosine values of one model mean nothing for another): a
  match needs `match_similarity` and `FACES["margin"]` over the next person, and is published at
  once from `sure_similarity`, else when a second check of the same box agrees; between
  `ask_similarity` and a match the box is `ask` (review: "Is this Kari?"); a box that stays keeps
  its name while no usable face is seen or the face is above `keep_similarity`. A sure name is
  carried for `recheck_every` checks without searching again. A box whose usable face matched
  nobody `unknown_after` checks in a row and never had a name counts for `unknown_person`
  (`settings.FACE_UNKNOWN_KEY`, its own entities). Only faces seen clearly count:
  `FACES["unknown_size"]` times the smallest face, turned at most `FACES["unknown_max_turn"]`,
  detector score at least `FACES["unknown_min_score"]`; a smaller, more turned or less certain face
  can be named but is otherwise *not sure who*, as not looking like anyone may only be the angle.
  Measured on the NASA test photos: the same person 0.64–0.95 (SFace) and 0.59–0.93 (AuraFace),
  different people at most 0.30 and 0.22.
- The people are shared by every sensor (a household, not a camera): `person` rows, each with
  `face` rows (`db.Face`: {box, points, score} in the crop, and the sensor it was taught on, null
  once that sensor is deleted — the face stays). The crop (the face with a margin, not aligned, so
  another recogniser can align it its own way) lives in `<data>/faces/`, not in the media folder;
  embeddings are cached per face model (`face_embedding`), deleted with the face, never in a sensor
  bundle; a full backup holds them with the faces (the database goes along whole, see §12).
  A sensor that recognises faces gets every person as an own label (`engine.with_shared`, not
  stored on the sensor): its entities, and a name its faces can get. One index of all taught
  faces serves every sensor. Only a human adds a face (teach sheet, review answer), on any sensor.
- Each person also has two entities of their own on the app's device: `sensor.visionstate_<key>_seen_by`
  (`mqtt.person_discovery_messages`): the slug of the sensor that sees them now — the one that saw
  them last when several do — or `settings.PERSON_NOT_SEEN`; when and where they were last seen
  are attributes, and when also a timestamp entity, `sensor.visionstate_<key>_last_seen` (a frame
  confirmed afterwards moves it: `engine.objects.seen_earlier`, published at once). Kept in memory, and at start read back from the history
  (`engine.objects.restore_last_seen`: the last "on", an "off" less `clear_after_s`, a box taught
  from a frame), so "last seen" survives a restart while the history keeps it. A box taught from
  a history frame or a review answer is written into that row (`api.teach.remember_taught`: its
  label, `taught`), so the History shows what was taught from it.
- `GET /people` and `/faces/{id}` (`api/faces.py`) list, rename, move and forget for all sensors;
  teaching stays on a sensor (`/sensors/{id}/faces`), or comes from photos (`POST /people/photos`:
  read like a state sensor's upload, `uploads.frames_from_file`; the best face of each picture
  through the same gate, at most `FACES["max_photos"]`; origin `upload`, no sensor). Export carries the faces taught on that
  sensor, with their people's keys and names, only with `?faces=true`; import adds them to the
  person with that key or name (or a new one) and turns face recognition off.

- Weights: D-FINE (Apache-2.0, COCO-trained; not the Objects365 variants, which carry other
  terms), ONNX conversions from Hugging Face pinned by revision and SHA-256. One conversion
  of D-FINE N was found broken during evaluation; tests with real CC0 photos
  (`tests/assets`, `tests/test_models.py`) now guard every model file. 8-bit variants were slower and worse on CPU.
**A reading sensor's region can be straightened** (`reading["straighten"]`; issue #58: an
ESP32-CAM that cannot hang straight above a meter): its four corners, the first edge the top, are
turned into an upright rectangle by one perspective transform (`imaging.region_image`), so
rotation at any angle and perspective are undone in one step — width and height the mean of the
opposite edges, as for a rectangle seen at an angle. It is the region the user already draws, no
new tool: the editor keeps it at four corners and marks the top (`RoiEditor` `quad`, *Turn*), and
the switch (*Correct rotation and perspective*, `StraightenSwitch.svelte`) sits with the region it
changes, not with the reading settings.
Reading sensors only (decided 2026-10-29): for states and objects the region is a border, and four
corners there are not a rectangle to straighten. A new reading sensor straightens; one saved before
has no key and reads as it did (`settings.READING_NEW_SENSOR`). Each reading records whether it was
straightened, so History, Review and the export cut its frame the same way.

**A counter read by the wheel reader reads finer than its wheels with pointer dials** (issue #59,
[`POINTER_DIAL_PLAN.md`](POINTER_DIAL_PLAN.md)): with `reading["dials"]` the meter's pointer dials
add one digit each (`settings.extra_digits`, `settings.value_decimals`). The last wheel's tenth as
one more digit without dials (`reading["fraction"]`) was offered in 0.12.0b1 and taken out again
(the plan's §4 says why). Dials are circles in the plane the counter
is read in (`imaging.reading_plane`: the straightened region, or its box), in units of the region's
height, so they move with the region and a dial seen at an angle is cut round with its 0 up. A
needle is read without a model (`dials.read_needle`: redder than the dial's face, else the dark
part joined to its middle; its direction from its own hub to its tip, a probability over 100 positions) and the wheels and dials are decoded together
(`readers.wheel_decode` with *smooth* links: a wheel or dial's tenth is the next one's digit), so
the ×0.1 dial settles the last wheel and a needle on a number is settled by the next dial. The
editor places dials on the straightened meter face around the region (`imaging.meter_face`), not
on the camera picture, so circles stay round. A counter has dials when the user adds them. The
change limit stays in the counter's own decimals; the settling tolerance and Home Assistant's display precision follow the
value's.

**A turning dial gives a flow, not a value** ([`TURNING_DIAL_PLAN.md`](TURNING_DIAL_PLAN.md) §3,
decided 2026-11-17): the test dial of a gas meter, a water meter's sweep hand. In the UI it is a
third *What does it look like?*, in the code the reading mode `flow` (`settings.READING_DISPLAYS`
`dial` goes with it), so region, straightening, Review, export and backup are the reading sensor's
and there is no fifth sensor kind. The region is the dial; its needle is read by the same reader as
a counter's dials (`dials.read_turning`), and `turns.py` counts the turns between checks: a move
counts once the next reading agrees with it, and a move too far or a gap starts the count again
rather than guessing, so the flow may be low for a moment but never more than flowed. The state is
the flow over `flow_window_s` in the flow unit of the dial's unit (`settings.READING_RATE_UNITS`),
plus a *running* binary sensor; no total (the meter's wheels are their own sensor). A move starts a
burst of checks, since a check costs only a picture.

**Reading sensors** use a CTC text recognizer (registry `backend/visionstate/readers.json`):

| ID | Model | Use |
|---|---|---|
| `ppocrv6-tiny` | PP-OCRv6 tiny rec, ONNX (bundled, 4.5 MB) | Default |
| `ppocrv6-small` | PP-OCRv6 small rec, ONNX (downloaded on demand, 21 MB) | Unusual fonts |

PP-OCRv6 medium (77 MB) was evaluated and left out (2026-10-11): on 280 drawn LCD/LED displays
(clean, blurred, low resolution, low contrast, noisy, tilted, heavy JPEG) and 49 drawn counters
it read 297 of 329 right, tiny 304 and small 316; it took 9 for 3 or 8 on seven-segment digits.

1. Crop the ROI's bounding box (no margin, no mask). Display *auto*: autocontrast greyscale;
   when the read is unsure (< `READING["segments_fallback_below"]`) also try the digits' own
   segments (two-stage Otsu on brightness for light-on-dark, on darkness for dark-on-light,
   removing faint unlit segments) and keep the more confident read. *led* / *lcd* force that.
   Display *counter* (mechanical counter, rolling digit wheels): the crop is split into
   `digits` equal cells, the middle `READING["counter_cell_share"]` of each cell is pasted into
   one line (no dividers), turned grey by each pixel's darkest colour channel (`readers.darkest`:
   red decimal wheels as dark as black ones), and several row bands of that line are read; the
   most confident read with exactly `digits` digits wins. That is the *text reader*
   (`counter_reader: "ocr"`); by default a counter is read by the **wheel reader** (below).
2. Resize to height 48, BGR, scale to −1…1; greedy CTC decoding **limited to** `0-9 . , : -`
   (the class indices are stored in the registry, so the dictionary file is not needed).
3. Parse: only digits count, the configured `decimals` place the decimal point; `time_left`
   reads `h:mm` → minutes. Reject when empty, below the threshold (default 70 %), a counter
   going down, a mechanical counter read with another number of digits than it has wheels, a
   counter going up faster than its limit (below), or another value changing more than
   `max_step`; otherwise publish after `debounce` equal reads (new sensors publish the first
   one: the checks above are what catch misreads — a misread from glare or a wheel between two
   digits comes back the same in the next reading, so equal reads let it through anyway — while a
   counter in use changes every reading, and waiting for two equal ones published nothing until
   the water stopped).
   A counter read exactly
   one step of its last digit below the value (`readers.settling`) is the last wheel turning: the
   value stays, but it is no rejection (no history row, no review item, counted as accepted) —
   seen in a user's export, where one too-high value made every right reading after it a "went
   down" rejection. A right value typed in the review (`readers.right_value`) is taken as written
   with a point or comma, and digits only are placed with the configured decimals.
   The last published value is restored from the history after a restart (or from
   `reading_watch`, when that is newer: a counter's, or a value confirmed in Review).

**Second look** (`engine/second_look.py`; counters read by a wheel reader): a reading rejected for
one of `READING["second_look_reasons"]` is read again from the same picture with each edge of its
region moved in and out by `READING["second_look_shift"]` of its height (eight looks; the pointer
dials stay where they are on the meter). A few hundredths of the height decide whether a blurred or
misted 9 is read as a 9 or an 8, and no one region is right for every picture.
- Taken is a value that at least `READING["second_look_agree"]` looks read, each one good enough to
  be accepted by itself (the sensor's threshold, the limit, not below the last value). The last value
  only says which answers are possible: no look is made surer by it, so a digit nobody can see is
  never filled in. It is not the average of shifted crops (`docs/WHEEL_READER_PLAN.md` §7), and no
  look at all is made for a reading that was accepted: it costs nothing until a reading is rejected.
- Not when looks read two values that differ by more than the last digit's jitter, nor when as many
  looks are sure of a value that does not fit: the last value may be the wrong one (the "went down"
  lock below), which is for a person to answer in Review.
- A look at a last wheel on a clean digit with the ×0.1 dial nearly round does not count: there the
  last value decides which digit it is (`readers.settle_turning_wheel`), so it would confirm itself.
- It never overrides the counter's limit, and needs one and a last value: without them nothing tells
  a right look from a wrong one.
- The history keeps such a reading with the region it was read in and `second_look` (how many looks,
  how many agreed), and an export says so.
- Measured on one meter (five wheels, four dials, an ESP32 camera; 35 kept readings of one afternoon,
  a third of them through condensation, all showing 01293): with the region as it was first drawn, 25
  instead of 19 were accepted; with one fitted by hand, 28 instead of 27. No wrong value was accepted
  in either. So it helps most where the region does not quite fit, and not where the glass is too
  misted for any look. Moving the edges by 0.07 gave about the same. On 420 drawn meters
  with random values, heavily blurred and misted and most with the region off, 261 instead of 215 were
  accepted, none of them wrong. More real meters and other digits have to show that it holds.
- Seen in those drawings with a last value one whole m³ too high: the first reading alone took it for
  right in 29 of 420 (the rule for a wheel on its digit), the looks in 6 more, where the last wheel has
  turned so far that one picture can not tell. 0.05 or 10 m³ too high was never taken for right.

**Counter limit** (`change_limit.py`, `settings.COUNTER_LIMIT`): how much a counter may go up
since a reading last confirmed its published value is a rate times the time it was *not seen*,
plus two steps of the last digit. (Confirmed, not merely accepted: a reading still waiting for
its debounce leaves the published value older than it, and during a long shower that is minutes.) A fixed `max_step` between two readings (what counters had until then) was both
too loose and too tight: issue #40's water meter (0.04 m³ per one-minute reading = 2.4 m³/h, four
times its busiest shower) rejected right readings after a 35-minute update.
- *Not seen* is time the app was down (a pause longer than `gap_checks` intervals), and time the
  readings were unsure. Once a reading was read with confidence over the limit (`held`), normal
  pauses stop counting: otherwise a wheel misread over and over would get through after a while,
  as the allowed rise grows. This is the reason the limit is not simply "rate × time since the
  last accepted value".
- *Learn it* (`auto`, the default for new counters): per local day `reading_stat` keeps the
  largest rise over `window_s` (600 s) and the day's rise, from the accepted readings (each with
  the lower of its value and the next one's, so one read too high adds nothing; published values
  would put a whole shower into one step) — only over stretches where the counter was read all
  the time, so a rise over a pause is never learned. The limit takes the
  second-largest day of the last `learn_days`, so one misread that slipped through does not count,
  times `safety`; for a long pause it is capped by that many busy days. It needs `min_days` days
  (a whole week: wash day and weekend). On issue #40's data, ×2 left room above every right
  reading (the largest was 1.1 × the learned rate). Replayed three times over with readings every
  minute, 14 times away (35 min to two days), 15 stretches of unsure readings and six wheels read
  a digit too high for 20–120 min: the fixed 0.04 per reading kept the value behind the meter for
  528 hours; learned, 32 hours (the debounce during long showers, as with a fixed rate), it
  learned 0.82 m³/h for a meter that ran at 0.75 at most, and after its first week no wrong
  value was published. A wheel read too high right after a long time away does get through —
  nothing tells it from water used meanwhile — and then the "went down" lock below applies.
  Until it learned, a rate applies: `max_rate`, or when that is 0 `standard_steps_per_min` steps
  of the last digit a minute (issue #40's 0.04 m³ a minute, three decimals). The last digit is the
  whole value's: with pointer dials the last dial's, in `standard_steps_per_min_dials` steps (one
  of them is tiny, and 40 stopped ordinary water use on both four-dial meters of issue #59); the
  always-allowed margin follows it too. Counted from the wheels alone, a counter of whole m³ with
  four dials could rise 2 m³ at any reading, and a misread 188.99 for 187.99 went through. A
  published value of other precision (dials or decimals changed since: `readers.same_precision`) is
  no measure: the next reading is taken like a first one. It once set no limit
  until then; on issue #40's meter, switched to *Learn it*, a wheel read two digits off went
  through as +2.09 m³ in its first week. The UI shows the rate in use, and fills in the standard
  one when *Fixed rate* or *Fixed per reading* is chosen without a value; 0 there stays "no
  limit", as it was before.
- *Fixed per reading* (`step`): `max_step` for every reading, however long since the last one —
  the limit counters had before the rate, which some users find easier to tune ("how many
  decimals may move between two checks"). Counters from before keep it unchanged (migration 14,
  `db.keep_change_step`); after a restart a real rise waits for Review.
- Readings over the limit are never accepted by themselves, however many agree: only an answer in
  Review (below) moves the counter on. A beta accepted a jump once readings agreed for five
  minutes, unless it looked like one misread wheel; the maintainer took it out again —
  the limit is there so that nothing overrides it without a person, and a camera that moved can
  misread the same wrong value over and over (issue #40). A real jump while the readings were
  unsure, or a counter that goes faster than it ever did, waits for Review.
- Confirmed in Review (*read correctly* for an unsure or implausible reading, or a typed right
  value) on a rejected reading newer than the last accepted one: that value becomes the last one
  (`engine.reading.anchor_reading`). It is also the way out for a counter stuck above its real
  value, the "went down" lock — never automatic, as Home Assistant takes a counter going down
  for a reset. A check that was under way when the answer came is dropped: it judged by the value
  before.
- A sensor given another mode (a counter made a value, a turning dial a counter) starts over: what
  it published, the state of its limit and its rate say nothing about the new readings. `engine.reading.forget_published`
  stores that, so a restart does not bring the old value back either, and a check that was under
  way in the old mode stores nothing of its value. A counter learns its limit from its days
  (`reading_stat`) as before: only a counter adds to them, so they are the days it was one.
- The limit's state (`reading_watch`) is stored with every reading, so a restart knows how long
  the app was away. Counters made before the limit (schema v14, and importing an older export:
  `db.keep_change_step`) keep theirs as `fixed`: the old `max_step` per check interval, as a rate.
- **Camera changed** (reading sensors with a region): the region is a share of the picture, so a
  camera back from a restart with another size reads something else (issue #40: an ESP32 camera
  whose picture moved, nobody near it). The first frame after the region or source changed sets
  `db.Sensor.frame_size`; a frame of another size is not read (`engine.reading.CAMERA_CHANGED`):
  the value stays, the frame is kept once in the history (not in Review: the card on the sensor
  asks), and Home Assistant gets a notification (`READING["camera_notification_id"]`). It ends
  when the size is back, or when the user says the region is right (`POST
  /sensors/{id}/accept-picture`) or draws a new one (both clear the size). Held rather than
  paused, so a camera that comes back at its old size needs nothing. A camera that moved without
  changing size is not caught by this: that is *camera drift* in `docs/WHEEL_READER_PLAN.md` §8.

**Wheel reader** (default for mechanical counters, `counter_reader: "wheels"`, registry
`wheel_readers` in `readers.json`; bundled: `wheels-v1`, 2.2 MB, ~2 ms for 8 wheels on one CPU
thread, `wheels-v2`, 6.1 MB, ~7 ms, and `wheels-v3`, the default for new counters, the same size and time): the crop is split into `digits` equal cells (whole cells, dividers included), or a wheel
is cut with its own crop when the user set one (`wheel_boxes`, below); each
cell, grey by its darkest colour channel, 32×48, full contrast, goes through a small CNN that
gives a distribution over 100 positions around the wheel (0.0–9.9). `readers.wheel_value` then
finds the most likely *consistent* value by dynamic programming from right to left: the last
wheel turns freely, every other wheel stands on its digit plus how far its right neighbour is
past 9. Wheels at rest may sit one bin off (`READING["wheel_slack_bins"]`), and all wheels may
appear shifted together by up to `wheel_max_shift_bins` (a region drawn a little above or below
the digits) at a cost of `wheel_shift_penalty` per bin. The last wheel is rounded to the nearest
digit; the confidence is the mean probability per wheel (`"confidence": "mean"`; with pointer
dials, each wheel's share where the dials let it stand, as the decode counted it). wheels-v2 also
reads every cell with half a cell of the frame on each side (`"context"`,
`readers.wheel_context_cells`) and averages both, and its confidence is the weakest wheel's
(`"confidence": "weakest"`); wheels-v3 is the same network trained also on wheels caught
turning during the exposure. It always returns `digits` digits, so
the digit count check does not apply. Counters made before it (no stored `counter_reader`) keep
the text reader: schema v12 stores `"ocr"` for them, and so does importing an older export
(`db.keep_text_reader`). The model, its training data and its
results: [`tools/wheelreader/README.md`](../tools/wheelreader/README.md); how it is to get better:
[`WHEEL_READER_PLAN.md`](WHEEL_READER_PLAN.md).

- Why a wheel reader (2026-10-09): on every meter tested it read more readings right than
  PP-OCRv6 small and gave no value too high, which the text reader did (numbers in its README).
  The remaining misses are ±1 on a half-turned last wheel.
- Why wheels-v2 (2026-10-24): leaving each of two meters out in turn, five training runs
  published no wrong value where wheels-v1 published six, read significantly more frames right
  on one meter and the same on the other, and stays right when the region does not fit. It
  publishes less often on a meter seen from the side whose last wheel turns; that was accepted.
  Counters keep the reader they were set up with (schema v16, `db.keep_wheel_reader`). Numbers:
  [`WHEEL_READER_PLAN.md`](WHEEL_READER_PLAN.md) §4.1.
- Why wheels-v3 (2026-12-07, issue #96): an infrared camera with a long exposure sees a wheel that
  turns while it takes the picture twice, and wheels-v2 read a 0 rolling to 1 as 6 — on one meter
  at every 0.1 m³, each time followed by an hour of correct readings held as *went down*. wheels-v3
  published none of those, and no significant difference on every other meter. Numbers:
  [`WHEEL_READER_PLAN.md`](WHEEL_READER_PLAN.md) §4.5.
- Why a crop per wheel (`settings.READING_DEFAULTS["wheel_boxes"]`, PR #95 by a user, 2026-12): on a water
  meter whose two decimal wheels sit narrower and further apart than the black ones, equal
  cells took in dividers and the frame, and under infrared its last wheel read 1 where it stood
  on 7. Cut with their own crops (left, top, right, bottom as parts of the upright region, by
  wheel index), the same pictures read 7 and every wheel more surely. A crop is the user's to
  set, by numbers with a live preview of the region (`POST /preview/reading-region`); without
  one a wheel's input is exactly the equal cell's, so counters without crops read as before.
  Context around a cropped wheel is a part of its own width, as for an equal cell.
- Evaluated (spike on Commons photos): PP-OCR read LCD, LED, dot-matrix and flip-segment
  displays correctly (7/7 with a tight region); it fails on small blurry LCDs, and on rolling
  counter wheels when the whole counter is read as one line. DINOv2 per digit (4/23) and a CNN
  trained on synthetic digits (12/23) were worse. The public meter-digit datasets/models found
  carry no licence, so they are not used.
- Evaluated for mechanical counters (2026-10, 742 frames of two water meters with a fixed
  camera, 53 distinct counter states, kept outside the repository): read as one line the
  counter was never right (half digits above/below and dividers read as extra digits). With
  one cell per wheel and the row-band search the first six wheels were right in 32/35 and 17/18
  states, and in every state where no wheel was turning (29/29, 17/17). Learning each digit
  from the meter's own labelled frames (DINOv2 + head, or matching against labelled wheels) was
  much worse and was dropped. Only one meter type was tested, and the settings were chosen on
  the same frames.
- Evaluated for red decimal wheels (2026-10, issue #40: 120 checked readings of a user's water
  meter with red-on-white decimals, from three exports): in a plain grey image a red "9" was
  read as "5". The darkest colour channel raised exact reads with PP-OCRv6 small from 61 to 70
  (17 images of the newest export: 13 → 15) and left the black-digit meters above as they were
  (small 97 → 99, tiny 92 → 91 of 106; every wheel at rest still right). Tiny reads that meter
  much worse than small (8/17) and its misreads go up, which passes the "went down" check, so
  the docs recommend small for mechanical counters. Using the last value to pick among the
  digits the reader hesitated between added only 4 more of 120 and was not built.
- **Model choice is global per kind** (Settings), so at most three models are loaded. The
  detector and the reader are loaded on first use and released when the last sensor of their kind is deleted. The
  chosen backbone and detector are stored in the database at first start, so a later release
  that recommends other defaults does not change an installation. Registry entries are never
  changed or removed once released.

**Sound sensors** (`sounds.py`, `engine/sound.py`, `api/sounds.py`; registry
`backend/visionstate/sounds.json`; the research, measurements and decisions in
[`SOUND_PLAN.md`](SOUND_PLAN.md)) listen all the time instead of checking frames. The stream
(`sources.AudioStream`, a thread of its own) decodes the audio of an RTSP or HTTP stream, or of a
Home Assistant camera's own stream (HLS; its address is asked of Home Assistant each time it is
opened), to 16 kHz mono and keeps the last seconds; the sensor's loop takes what is new every `SOUND["hop_s"]`, keeps
each hop's level (dBFS) and analyses the window that ends with each hop (a Home Assistant camera's
stream delivers several seconds at once) only when it is loud enough: above the
background it learns (a low percentile of the recent levels, not learned while a sound is heard,
so a long siren never becomes the background) by `above_db`, or above a fixed level. The model is
**CED-Tiny** (Apache-2.0; trained on AudioSet, accepted 2026-10-29) with an embedding output added
by `tools/soundmodel/make_model.py`: it takes the raw waveform and gives every AudioSet class's
score (already probabilities) and a 576-number embedding. Each of its *sounds* in the registry is
one or more classes with a threshold, in a group the picker lists it under; the well recognised
ones (measured on CC0 recordings) are `popular`, the others start from a best guess users tune. A sound is heard when its score
passed the threshold in `SOUND["on_windows"]` of the last `SOUND["of_windows"]` windows, and
stays heard while it scores above `SOUND["off_share"]` of it and for `clear_after_s` after
(`logic.hear`: two thresholds, more robust than a median filter).

*Own sounds* are a small head per sensor (`sounds.SoundHead`: logistic regression with
`classifier.fit` on the embedding, standardised over what it was trained on) for the own sounds
against `sounds.OTHER`: taught clips (`sample` rows whose `object_label` is the own sound's key or
`other`, embeddings cached under `roi_key` "sound"), the windows of the room that matched none of
them (`learn_room`, at most `SOUND["room_kept"]`, in the heads folder, never exported) and 200
everyday CC0 sounds every head starts from (`ced-tiny-other.npy`, `tools/soundmodel/make_other.py`):
without them, five clips of a doorbell made a head that took noise for the doorbell.

*Clips* (off by default): the seconds around a sound that was heard, cut from the stream's
buffer once its seconds after arrived; every second with a speech score of at least
`SOUND["speech_mute"]` is silenced first, and *Someone talking* never keeps one. On a stream with
video (`sound["video"]`, on by default) the stream's thread also keeps the last seconds of video
packets undecoded and the clip is an MP4 of the video copied from a key frame with the sound as
AAC (`AudioStream.video_clip`); otherwise AAC alone (`sounds.encode_clip`). A heard sound that
never scored above its threshold plus `SOUND["unsure_share"]` of the way to 1 is asked about in
Review (with its clip); the answer is kept in the row and teaches the clip to an own sound. What
a sound sensor never does: understand speech (§2).

## 6. Image sources

| Source | Details |
|---|---|
| HA camera entity (default) | `camera_proxy` via the Supervisor/HA API. Works with any `camera.*` entity. |
| HTTP snapshot URL | HTTP GET of a JPEG/PNG. |
| RTSP stream | First decoded frame via PyAV (bundled FFmpeg); kept open while frames are asked for often (below). |
| Upload | Images (JPG/PNG/WebP/BMP), ZIP archives, video (MP4/MKV/MOV/AVI/WebM). |

Video upload: one frame every *N* seconds (default 5), near-duplicates skipped by perceptual
hash, then the current model suggests a label for each frame. Upload and ZIP sizes are capped
(`UPLOAD_LIMITS`). A single camera can feed multiple sensors, each with its own ROI.

Sensors on one camera share their pictures (`shared_frames.py`, issue #63, by @Docter77): requests
within `RUNTIME["shared_frame_window_s"]` get one picture, taken after all of them asked (a batch
closes before the camera is asked), so even a trigger never gets a frame from before it. No cache:
it could not do this without pictures older than the sensors expect. That alone saves little:
measured on a test Home Assistant (four sensors on one HTTP camera at 3, 3, 6 and 6 s), 60 requests
a minute became 29 right after a restart, 50 ten minutes later, and 60 again once one check moved a
sensor, since each counted from its own last check. So their regular checks and probes fall on
moments the camera's sensors have in common (`engine.logic.aligned`): 20 a minute, whatever happened.
On real cameras (four object sensors at 10, 10, 20 and 30 s on a doorbell through Home Assistant and
four on a phone's RTSP stream, 15 minutes each): 17 RTSP connections a minute became 6; checks of the
doorbell no longer waited up to 10 s for a picture (four at once were too many for it), and the
phone's checks took a steady 2 s instead of 0.5–4 s. The gain is the camera's, not the CPU's:
inference still runs per sensor, and as the sensors now check at the same moment it comes in bursts
(the app's CPU 95th percentile about 87 % instead of 75 %, its average a few points higher, its
memory a little lower as each picture is decoded once). A sensor with a light does not share:
warm-up frames must be real, and a lit frame is no baseline. One alone on its camera changes in
nothing.

A sound sensor's address is checked when it is saved and again by its stream, since FFmpeg would open a local file too. Before a frame is fetched the address is checked (`sources.check_source`): a snapshot URL must be
`http(s)://`, a stream a network address (FFmpeg would also open local files and its own
pseudo-protocols), a camera an entity ID. A snapshot (a URL's or a Home Assistant camera's) is read
up to `RUNTIME["max_frame_mb"]`, and every image is refused above `RUNTIME["max_image_megapixels"]`
— checked from its header, before the pixels are decoded. An RTSP grab blocks a thread for seconds
(connecting, waiting for a key frame; FFmpeg's socket `timeout`), so it runs on threads of its
own (`RUNTIME["rtsp_workers"]`): cameras that do not answer never hold up the database or the
models, which share the default thread pool. Connecting for one frame took 1–2.8 s with a real camera (an iPhone
camera app, 2026-10-26: connecting, waiting for a key frame), so a stream grabbed again within
`RUNTIME["rtsp_keep_open_s"]` (a burst of checks, the live view) is kept open
(`sources.RtspStream`: threads of its own read and decode it and keep the newest frame; a grab takes a frame read
from the camera after it asked) — about 30 ms a frame, for 4–6 % of one core while it is open. It closes once
nobody asked for that long, so a check at the regular interval still connects for one frame and
nothing decodes in between.

**An RTSP stream is read in one thread and decoded in another** (`RtspStream._read_ahead`,
2026-12-05). One thread did both until 0.16.0b21: on the maintainer's Home Assistant host, which
took about 3 s to find the objects in a check, a doorbell's 5 MP `_main` stream read over RTSP
broke off 4–35 times an hour in the camera's night mode (162 times in one night), while the same
camera read over WebRTC (frames queued, the old ones dropped) broke off once in a day and night, and
a faster machine (0.4 s a check) read the same RTSP stream for six hours into the night without a
break. Made as slow (D-FINE L and two busy cores: 1.2–4 s a check), that machine read the stream up
to 7.6 s behind the camera in bursts, the camera stopped sending, and the stream broke off as on
the slow host; with reading apart from decoding, the same 42 minutes of the evening had no break
and were at most 1.5 s behind. Back on the slow host over RTSP, a whole night in night mode
(2026-12-05/06, 10 hours) had no break of ours, at most 0.9 s behind: the camera ended the stream
itself once, at 02:00, and it was opened again within a minute. Now reading never waits, and when more than
`RUNTIME["rtsp_queue_packets"]` packets wait to be decoded, they are dropped at the next key frame
(decoding needs one to go on from), as frames that old are of a moment already gone. Beyond
`RUNTIME["rtsp_queue_max_packets"]` (a camera that sends no key frames, or a decoder that hangs)
they are dropped at once, with the packets after them up to the next key frame: the queue never
grows without end. Each packet carries the time it was read (FFmpeg's `opaque`, copied to its
frame), so a grab waits for a frame read after it asked, not only decoded after: decoding may be
seconds behind, and a check of an old frame would see a moment gone. A decoder busy with one frame
(a scan on a slow host, a model loaded the first time) is not a stream without picture
(`RUNTIME["rtsp_stall_s"]`) until `RUNTIME["rtsp_decode_hang_s"]`. The debug log says every `RUNTIME["rtsp_lag_log_s"]` how far
behind the camera a stream is read, how many packets waited and how many were dropped.

**A Home Assistant camera for faces and plates: WebRTC** (`webrtc.py`, 2026-12-01). Faces and plates
need the frames between the checks, as they are filmed: a plate is readable for two or three
seconds as a car turns in. Home Assistant never gives a camera's stream address (it holds the
camera's password). Its HLS stream, which 0.16.0b12–b17 read (paced as filmed, opened again when it
fell behind), came 15–18 s late on the maintainer's doorbell, was opened again during a car's
arrival, and gave snapshots meanwhile: a plate was missed. The go2rtc that Home Assistant runs has
an RTSP server, but it listens on the host's loopback only (`127.0.0.1:18554`, no password), which
an app cannot reach (checked from an app on a Home Assistant OS test machine), and a camera's stream
is in it only after a WebRTC offer: not something to build on. WebRTC through Home Assistant's
WebSocket API (`camera/webrtc/offer`, what its camera card uses) is: on the doorbell five sessions
gave their first frame in 1.0–2.3 s, 2560 × 1920 at 20 frames a second, no packet lost; on a test
machine its frames were 0.0–0.1 s behind the same camera's RTSP (by motion). A *generic* camera
went through FFmpeg inside Home Assistant and lost 6–23 % of its packets (most sessions never got a
whole key frame): it falls back to snapshots after `RUNTIME["webrtc_first_frame_s"]`, and its users
have its `rtsp://` address to give instead. aiortc is the client (BSD); with no ICE servers given
(it would ask Google's STUN server, and Home Assistant offers its own) it talks to Home Assistant
only. It would decode every frame (a fifth of a core at 2560 × 1920, all day), so its encoded
frames are taken before its decoder and the stream decodes key frames only until a burst, as for
RTSP. Inside an app's container (a Home Assistant OS test machine) every session first failed: 6-8 %
of the packets were dropped and no key frame (about 400 kB, 350 packets at 2560 × 1920) ever came
whole, while a PC lost under 1 % of the same stream. The container's UDP counters said the
socket's buffer was full, at exactly 512 kB: aioice sets 256 kB on each socket it opens, after any
size set before (Linux doubles it). Raised to `RUNTIME["webrtc_receive_buffer"]` where aioice reads
it, the test machine lost no packet and gave its first key frame in 0.4-1.6 s. While none came,
the camera is asked for one every second, and a session that gives none is tried again after
`RUNTIME["webrtc_retry_s"]`; the debug log says per session what came and what was lost. Home Assistant itself loaded about 1–2 % of a core more per session. cryptography 51.0.0 (under pyOpenSSL, which aiortc's DTLS uses) never finished the DTLS handshake with aiortc 1.17.0, so no frame came (aiortc 1.17.2 fixed it): `backend/requirements.txt` pins both, and the whole-session test in `tests/test_webrtc.py` fails on a version that breaks it. Not chosen: ONVIF
(asking the camera for its RTSP addresses with its password) — with WebRTC, a Home Assistant
camera needs no address; kept as an idea in §14.

**Speed test** (discussion #71; `engine.benchmark`, tunables `settings.BENCHMARK`). The numbers in the
model registries are of one desktop CPU, which says little about a NAS or a Raspberry Pi, and a
machine's speed depends on its own camera too. So the test uses a sensor's own source and every model
that sensor could use, and does the work of a check, not only a model run. Everything is paused
(sensors, and their models out of memory): simple, and the memory of a model can be read from the
process, which is why it is only measured where `/proc` says so. Models are tested one at a time, as
two large ones at once would not fit on a small machine (a model that does not fit in the free memory
times `memory_room` is skipped). Results stay in memory, nothing goes in a backup. What is downloaded for
it is noted before the download (a file in the models folder), so even a crash leaves nothing behind
after the next start; a stopped download ends before anything is deleted, or its thread would put the
finished file back. It measures speed and memory, not quality: that needs a right answer per picture.

## 7. When and how a sensor decides

- **Triggers** (per sensor, `sensor.triggers`, defaults in `settings.TRIGGER_DEFAULTS`):
  - Regular interval (default 10 s) — the safety net, counted from the last check whatever
    caused it (on a camera with other sensors: to the moment they have in common before that). `regular: false` switches it off: the sensor then checks only when triggered and
    once after start-up.
  - State changes of chosen HA entities (WebSocket `subscribe_trigger`, attribute-only changes
    and `unavailable`/`unknown` ignored). `only_states` limits an entity to one new state
    (compared without regard to case).
  - Optional region change detection: a small greyscale copy of the ROI (`CHANGE_SIGNATURE_SIZE`
    cells a side) is compared every *N* seconds with the last check's; the AI only runs when
    `triggers.change_share` of its cells changed by more than `CHANGE_CELL_DIFFERENCE`
    (`imaging.change_score`). It used to be the mean difference over the region, which hid a car:
    on a doorbell looking down a driveway a car turning in 10-15 m away changed the mean by
    0.1-0.5 %, far below its 4 %, and only a person close to the camera got over it. Counting the
    cells that changed a lot is how motion detectors usually work (a threshold per pixel, then the
    area over it), and on that doorbell (recorded arrivals and an evening of the live stream, dusk
    into dark) it fired 1-5 s after a car came into view, about 2 s before its plate faced the
    camera, and never while nothing moved. Light that changes the whole picture a little stays
    under the cell threshold; a sudden large change (a light switched on) may start one burst of
    checks, as before. No background model: comparing with the last check is enough to decide
    whether to check now. The frame is decoded
    only as large as that copy needs (`imaging.decode_for_signature`: a JPEG decodes at 1/2, 1/4 or
    1/8 of its size), four to six times faster than whole, with the same result; history
    thumbnails are decoded the same way.
  - Every trigger starts a *burst* (default every 2 s for 30 s) to catch the final state.
  - A sensor that recognises faces starts one by itself when a check finds a person nobody is
    named for (`engine.logic.steer_face_burst`, tunables `FACES["burst_*"]`): someone walking up
    shows a usable face for a few seconds only. It runs while they come closer or show a face, ends
    once everyone is named, when they are gone, without progress or after `burst_max_s`, and comes
    again only after they have gone. The light is held through it like any burst.
  - The MQTT `classify` button checks once.
- **Light** (`triggers.light_entity`, `light_delay_s`; picked with the camera in the UI): a light,
  switch or input_boolean, switched over the HA REST API (`homeassistant.turn_on/off`). `lights.py`
  shares each light between its *holders*: a full check holds it from before its frame until the
  end of the burst (so it does not flash for every check), and a view with live frames (wizard
  region/test, the region editor, the Label tab) holds it with a lease (`POST /lights/hold`,
  renewed every `RUNTIME["light_view_renew_s"]`, let go after `light_view_lease_s` without renewal,
  swept every `light_sweep_s`). It is switched on by the first holder and off by the last — only if
  VisionState switched it on; a light that is already on is not touched. Frames are taken once it
  had `light_delay_s` to get bright; until then (and without a holder) the UI shows the last
  analysed frame instead of grabbing dark ones. The view shows the state and a per-viewer switch
  (browser storage). Change-detection probes do not switch it: they compare frames without the
  light, are skipped while it is held (a lit frame would always look like a change), and a change
  is checked on a new frame taken in the light (a lit check never sets the probe baseline). A
  failure is logged and shown in the settings; the check runs anyway.
  While a check waits for the light (`_grab_in_light`), frames are fetched and thrown away every
  `light_warmup_interval_s`, and the frame after the wait is checked. Found with an ESP32 camera
  (issue #32): ESPHome keeps one picture ready, taken right after the previous one was fetched (up
  to 1/`idle_framerate` = 10 s earlier), and the sensor only adjusts its exposure between
  pictures — so the first picture after the light came on was dark. RTSP is live and only waits.
  A light VisionState switched off less than `light_off_settle_s` ago counts as its own even when
  Home Assistant still reports it `on`, so a quick next check switches it on and waits.
- **Unknown state:** top probability below the threshold (default 70 %) → `unknown`.
- **Debounce:** the state changes only after *N* consecutive agreeing results (default 2).
- Camera unavailable → entities become `unavailable` (not a false state).
- **Review queue** (global rules in the DB, per-sensor overrides in `sensor.review`, defaults in
  `settings.REVIEW_DEFAULTS`): frames below 85 % (never below the sensor threshold), frames
  where the state flip-flops (3 changes in 10 min) and optional random spot checks (default 0 %);
  at most one per sensor per 5 minutes. Rejected readings always go there (no cooldown), but only
  once while the same one waits: a reading rejected for the same reason with the same value is
  counted on the waiting item (`repeats`, `last_seen`; `engine.reading._repeat_rejected`) and not stored
  again. A meter standing still on a rejected value all night filled the queue with one frame per
  check, all with the same answer. The waiting item keeps its first frame and time, so a value
  confirmed there counts from when it was first read; after *Skip* the next one is queued again.
  **Dismiss all** (per sensor, on the Review page and a reading sensor's Quality tab) marks every
  waiting item of that sensor as skipped — for clearing out what piled up while setting a sensor
  up; given answers and the reading counts stay.
  **Review reminder** (global, DB setting `reminder`, defaults in `settings.REMINDER_DEFAULTS`,
  `engine/reminders.py`, decision in `logic.reminder_action`): when at least `min_items` (1)
  frames wait and the oldest has waited `after_days` (7), a `persistent_notification` with a fixed
  `notification_id` (`visionstate_review`, so it is replaced, never piled up) links to the app
  (`/app/<slug>` from Home Assistant 2026.2, `/hassio/ingress/<slug>` before; the slug from the
  Supervisor). Optionally also a `notify.<service>` push (off by default; `data.url`/`clickAction`
  open the app). One reminder per round (`reminder_sent_at` in the DB, survives restarts); again
  every `repeat_days` only with `repeat` (off by default). The round ends — and the notification is
  dismissed — when it is no longer due. Looked at hourly and right after the queue changes. A
  failed push is logged and not retried (no hourly notifications); a failed notification is tried
  again. Not when a frame arrives: no nagging.
  An answer for a state sensor adds the frame as a `review` sample; `prediction.sample_id` links the
  two, so answering again (an answered frame clicked in the Review page's list, or the History tab)
  relabels that sample, or deletes it on *Skip*, instead of adding the frame twice.
  **A threshold from the answers** (`advice.threshold_advice`, one way for every kind; the UI's
  `ThresholdAdvice`): each answer is the score of what was asked about and whether it was right; the
  threshold that lets the most "yes" and the fewest "no" pass (a "yes" held back counting twice) is
  *suggested*, never set by itself — the user taps *Use*. It also says when no threshold separates
  them: then taught examples have to (own labels, own sounds, a built-in sound's clips). Questions
  are asked only near the threshold, so the answers cover that band; the suggestion stays within it
  in practice. Every kind has it, at the top of its Settings (`api/advice.py`, `AdviceCard`): a
  state sensor's threshold (a frame's confidence; asked about below it too), a reading sensor's (a
  reading's confidence), an object sensor's "recognised" line for own labels and for faces (the
  similarity; asked about between asking and that line, so it only ever suggests lower there), and
  each sound's threshold. A suggestion needs answers on the side it moves to: a lower one needs
  right answers below the threshold, so sounds are also asked about when *almost heard*
  (`SOUND["near_share"]`, a history row "near"). Answers keep whether they were right — a sound's
  and an object's question in `probs["answer"]`, a reading's in `read_ok`, a state's as the label
  of the sample its answer added (a state row's `probs` are its states' probabilities).

## 8. Home Assistant integration (MQTT Discovery)

One HA **device** per sensor (the entities a user sees are listed in DOCS.md). A state sensor:
the result as `sensor` with `device_class: enum` (options = state keys + `unknown`), its
confidence, an `image` of the region that was classified, a `button` to check now and a `switch`
to pause it.

**Object sensors** replace the first two with two entities per selected class:
`binary_sensor.<name>_<class>` (`device_class: occupancy`, attributes: confidence,
boxes, last seen, last trigger) and `sensor.…_<class>_count`. The image shows the region with the
boxes; the button is named "Detect now". Deselecting a class removes its entities. Each class
has its own Material Design icon (`icon` in `detectors.json`, checked against `@mdi/svg` 7.4.47,
the version Home Assistant ships) instead of the occupancy class's house icon.

**Reading sensors** publish the value on `sensor.<name>` with `unit_of_measurement`,
`device_class` and `state_class` from the mode (counter → `total_increasing`, value →
`measurement` except `monetary`, time left → `duration` in `min`), plus the confidence sensor.
Home Assistant's MQTT discovery refuses an entity whose unit its device class does not take (exact
match: `m3` with `water` made the value entity disappear without a word), so `mqtt.ha_unit` writes a
unit as Home Assistant does when that is clear (`m3` → `m³`, `kwh` → `kWh`, `mcf` → `MCF`; not where
the case is the unit: an `MPa` or `mpa` gauge is no `mPa`) and otherwise leaves the device class out (a warning in the log). The lists are `settings.HA_DEVICE_CLASS_UNITS`. Units
without a device class are never touched: those entities exist, with history in their unit.
Attributes: `read_text` (not for a turning dial: its needle moves at every check, so it is only the
raw reading), `rejected`, `last_trigger`. The button is "Read now".
Four more entities exist only when chosen under the sensor's Settings → Home Assistant (below): *Raw reading* (`raw`, diagnostic), *Problem* (`problem`, enum of
`settings.READING_PROBLEMS`, diagnostic), *Accepted (24 h)* (`accepted`, %, diagnostic, kept in
memory and starting over after a restart) and, for counters only, *Rate* (`rate`: the change over
about `rate_window_min` (15) minutes — the last accepted reading before the window anchors it, so
readings far apart give the average since the previous one; unit and device class from the
counter's unit via `settings.READING_RATE_UNITS`: kWh → kW power, m³ → m³/h and L → L/min volume
flow rate, else `<unit>/h`; `suggested_display_precision` from `mqtt.rate_precision`: enough
decimals for the counter's smallest rise over the window, as Home Assistant otherwise showed
0.03 m³/h as 0). A sensor that stops being a counter loses its rate entity. A fifth,
*Reader image* (`image`, `reader_image`, diagnostic, chosen in the same way), is the image the reader
saw at the last reading (the region after display processing), as on the Live tab.

Plus one app-wide **VisionState** device with `sensor.visionstate_review_queue` (frames waiting
for review; attributes: per-sensor breakdown, `oldest_waiting_since`). The review reminder (§7)
uses Home Assistant's REST API (`persistent_notification`, `notify`), not MQTT.

Attributes on the state entity: `probabilities`, `top_state`, `trained`, `last_trigger`
(`engine.logic.trigger_for_ha`: what started the last check, without its time or how much of the
region changed, so that a trigger alone does not make Home Assistant store a new row).

**Sound sensors** have one `binary_sensor` per sound (`mqtt.sound_topics`, unique ID
`visionstate_<slug>_<sound key>`): `device_class: smoke` for smoke and fire alarms (decided
2026-10-29; DOCS.md says it is no replacement for a smoke detector), `sound` for the others, and
the pause switch; no frame and no "check now". A sound no longer listened for (or an own sound
forgotten) loses its entity; each sound can be chosen away under Settings → Home Assistant. Only changes
are published: on/off, no scores. Paused, its sounds go off. It becomes unavailable only after
`SOUND["offline_after_s"]` without audio: a reconnect is not news, and "no sound" is logged once.

**Nothing changes at every check unless the result does** (decided 2026-10-26): the recorder of
Home Assistant writes a state row for every `state_changed` event, which an MQTT entity fires when
its state or attributes differ from the last message; an image entity's state is the time of its
last picture, so every picture, even an identical one, is a new row. Until 0.10.1 a state sensor
on the default interval wrote several rows a minute (a `last_update` timestamp in the attributes,
the confidence to one decimal, the picture). Now: no timestamps in attributes (Home Assistant
keeps `last_reported`), the confidence and the probabilities in whole percent
(`engine.logic.percent`), and the pictures and an object's attributes (boxes, last seen) through
`engine.publishing.PublishingMixin._send_on_change`: at once when what they are about changes (the published
state, the objects and their counts, the value), otherwise every `settings.PUBLISH["refresh_s"]`.
Every other value is sent only when it differs from what that topic got last
(`engine.publishing.PublishingMixin._send`), and again after the same time: Home Assistant would
only throw it away. What was sent is forgotten when discovery is published (MQTT connected again,
a sensor changed), so nothing waits for a change after the broker or Home Assistant restarted.

**What a sensor has in Home Assistant** (decided 2026-10-31; Settings → Home Assistant, one place
instead of a choice here and a switch there). `mqtt.entity_options` lists what can be chosen, with
its default (off: `settings.HA_ENTITIES_NOT_BY_DEFAULT` and the snapshots); `sensor.ha_entities`
holds what was chosen against it, and `sensor.in_ha` off means no entities at all. What is chosen
exists and is on: there is no `enabled_by_default` any more, as a second switch in Home Assistant
would only make the tab wrong. Nothing is sent for what is not chosen (`mqtt.muted_topics`), so
the broker holds no pictures nobody asked for.

- *Removing is confirmed, once.* A patch first empties the configs and values with MQTT QoS 1
  (`mqtt.MqttBridge.remove_confirmed`) and only then stores the choice; without a connection it
  refuses (503) and nothing changes. Discovery only announces what is chosen, so nothing brings an
  entity back, and no removal is repeated at every connection. The broker's answer does not prove Home
  Assistant got it, but the tab is only reached through Ingress, so Home Assistant is running.
  Without a broker at all there is nothing to remove.
- *Home Assistant remembers a removed entity* (seen on 2026.10): when the same unique ID comes back it
  gets its entity ID, name and switched-off state again. So what was ticked is switched on through the
  entity registry, once (`engine.runtime.Runtime._enable_chosen`, which makes Home Assistant reload
  its MQTT entities after about 30 s); one the user switches off there later stays off.
- *Sensors from before the tab* have `ha_entities` null: what they had stays until
  `engine.publishing.PublishingMixin.settle_entity_choices` reads Home Assistant's entity registry once
  (`ha_events.our_enabled`): what is on there stays chosen, what is off there is removed. Changing
  `enabled_by_default` alone would not have done it: Home Assistant uses it only when it first creates
  an entity, and the tab would have shown as on what is off.
- *Snapshots* (`image.…_<object>_snapshot`, object sensors; `imaging.snapshot`, tunables
  `snapshot_*` in `settings.PUBLISH`, `engine.publishing.PublishingMixin._send_snapshot`): the union of
  the object's boxes with a margin, at least a minimum size, kept inside the bounding box of the
  region, so it shows nothing the sensor's *Last frame* does not. No boxes drawn. Sent when the count
  changes or the boxes moved, not at a refresh (retained on the broker, so it survives restarts with
  no table or folder; a parked car would otherwise add a row every few minutes), and before the
  state, so an automation the state starts finds this picture. Nothing is sent when the object is
  gone: the last one is what "last seen" should show. Not one entity per object (a changing number
  of entities does not fit automations). Frigate's per-event picture URLs need its own integration;
  here it is MQTT only, so an automation gets the newest picture.
  *Shape* (`snapshot_aspect` in `settings.OBJECT_DEFAULTS`, discussion #62): free text on the Home
  Assistant tab, as near as the region allows; the object is never cut and nothing is padded or
  stretched, so a picture may miss the shape. *Movement* (`snapshot_move`): at a check the union of
  the boxes is compared with that of the last picture sent (`imaging.box_change`), not of the last
  check, so jitter does not add up and slow movement does. The default stands above what the
  detector does to objects that stand still (the CC0 photos shifted a few pixels, 2026-11-01: up to
  5 % with the same boxes, 15 % when a weak box's edge jumps); a weak box that comes and goes changes
  the count, which sends a picture whatever this limit says. A picture is at most one per check and
  each is a Home Assistant row, which is why it is a limit and the snapshot stays opt-in. Saving
  pictures to files is left to an automation (Home Assistant's `image.snapshot`): keeping them is
  an NVR's job, not decided here.
- *When a picture's frame was taken* (discussion #83, `imaging.frame_exif`, `timing.py`): a picture
  reaches Home Assistant seconds after its frame on a small CPU, and by how much varies with the
  check, so a saved picture could not be matched with a camera's recording. Every picture sent (the
  snapshots and *Last frame*, every kind) carries in its EXIF when the camera was asked for its
  frame, in UTC (the container's time zone is not always set), and the part of the frame it shows
  (`UserComment`, JSON). In the picture, not an attribute: the attributes are sent at other moments
  than a snapshot, so an attribute could belong to an older frame, and `image.snapshot` writes the
  bytes unchanged. The time asked, not answered: the frame is taken somewhere between the two, and
  the answer's time adds the camera's encoding and the transfer (about 0.35 s by the speed test
  quoted in #83). Nothing changes in what is sent when: each picture is sent only when it would
  have been anyway.
  Not done: sending the state after the detector and the rest (names, taught boxes) later. The
  taught comparison can filter a box out, add one (an unsure box rescued) or change its class, so
  the state would change twice (an automation starting for nothing, two rows); faces only add
  names, but they cost little (measured with the debug timing on the demo Driveway: detector
  0.14–0.25 s, taught comparison 0.22–0.37 s, faces 0.04–0.06 s). Where a check's time goes is
  shown by `log_level: debug` (one line per check, the wait for a model run apart), so a slow
  installation can be judged by its numbers.
  Done instead, from #83's numbers (a Celeron J3455: detector 0.9 s, taught comparison 4–7 s, about
  1 s per crop): the comparison's cost is the number of crops, each embedded alone (the 8-bit
  backbone gives a crop another vector in another batch, `teach.embed`), up to
  `settings.TEACH["max_checked"]` + `max_rescue` per check, at every check of a burst while someone
  stands in view. A box at the same place as one in the check right before (`reuse_iou`, below the
  jitter of a still object's box: a parked car on a real doorbell camera's 640×480 stream, 3 s
  apart, overlapped 0.98–0.99 with D-FINE N and S; a weak box that jumps more is just embedded
  again) reuses that embedding, and is embedded anew every
  `recheck_every`-th check, as the face step carries a sure name. The vector is reused, not the
  answer: `teach.apply` decides as before, so a box taught in between counts at once. Only from the
  check right before, so an object that left and another that came to the same place are looked at
  anew.

Availability: app-wide LWT plus per-sensor camera availability. Removing a sensor
removes its entities. **Don't send values** (`sensor.publish`, default
`settings.SENSOR_PUBLISH_DEFAULT`, DB migration 9 keeps existing sensors on): when off, discovery
stays (the entities and the IDs the user gave them are kept), but no value is published (the
engine routes every sensor value through `_send`) and the sensor's availability topic is
`offline`, so its entities are unavailable and record no statistics. The `enabled` switch's state
is still published. Turning it on publishes `online` and the last value at once. Kept by
export/import.

**Entity IDs** follow Home Assistant's convention: VisionState sends no `default_entity_id`, so
Home Assistant names each entity after the device (the sensor's name) and the entity name
(`has_entity_name`), e.g. `sensor.garage_door`, `image.garage_door_last_frame`. The `unique_id`s
(`visionstate_<slug>_<entity>`) never change. Sensors made before 0.6.3b6 have
`sensor.entity_prefix` set (DB migration 8) and keep sending the `default_entity_id`s they always
had (`sensor.visionstate_<slug>`, … — exactly the same discovery payload as before), also through
export/import (bundles without the field count as older). The UI shows the IDs from Home
Assistant's entity registry (`config/entity_registry/list` over the WebSocket API, read every
5 minutes and shortly after discovery), so IDs the user changed or that got `_2` are right;
outside Home Assistant it shows the expected IDs.

## 9. User interface (Ingress)

Principle: **easy by default, details on demand.** Dark theme, responsive.

1. **Dashboard** — cards per sensor: live thumbnail, state, confidence, 24 h timeline, health.
2. **New sensor wizard** — camera (a small picture from it, with a warning about a low-resolution
   stream) → *detect*: states (names), objects (popular first, all 80 behind "Show all") or a
   reading (display or counter), with the region drawn right there, because what a good region is
   depends on the kind; objects and readings are tested on a fresh frame → optional triggers.
3. **Label** — live view, one button per state (keys 1–9), current prediction, day/night
   coverage, last trigger, undo.
4. **Dataset** — at the top drag & drop images/ZIP/video, label them in a grid or accept all
   suggestions (*Needs a label*); below every image, filtered by state/unlabelled: relabel,
   unlabel, delete.
5. *(Upload was its own tab until it joined Dataset.)*
6. **Quality** — accuracy, confusion matrix, samples per state (day/night), suggestions,
   *possibly mislabelled* images with keep / change / delete. A red cell of the confusion matrix
   lists the images behind it (the cross-validation's wrong guesses, also those the user kept).
7. **History** — published state changes and flagged frames; "add as" to the dataset. The same
   list as the History page (11), fixed to this sensor.
8. **Sensor settings** — the button beside *Pause*, not a tab, in sections
   (`ui.SETTINGS_SECTIONS`): *General* (name, source, light), *Region*, what it looks for (states,
   objects with faces and *What you taught*, a reading with its region, sounds), *Checks and
   output* (when to check, output, review overrides, *From your answers*), *Home Assistant* (§8,
   saved on its own) and *Export or delete*. One form for all sections, so a change is kept while
   another is open; *Save changes* and *Undo* appear at the bottom of the screen once something
   changed. A phone lists the sections, each with a line of what is set, and opens one at a time;
   a wider screen shows the list as a menu beside the open one.
9. **Review** — the review queue across sensors, keyboard driven.
10. **Settings** — status, AI models (state backbone, object detector, number reader),
    global review rules, storage (disk use and history limits), backup and restore, import.
11. **History** — every sensor's history rows in one list, filtered by sensors, *what* (state,
    object class or own label — the row's `state_key`; never a reading), event, time window and
    *waiting for review*, newest or oldest first. Each filter takes several values (any of them
    matches); filters combine with *and*. Events are a registry per kind
    (`settings.HISTORY_EVENTS`: `change`, `flagged`; `appeared`, `cleared`, `filtered`, `asked`,
    `face_seen`; `value`, `rejected`, `verified`), sent to the UI in `/config`; `api/history.py`
    says which rows each matches. One function (`history_query`) turns a filter into SQL for the list
    (`GET /history`, paged by a cursor on `(created_at, id)` so rows arriving at the top never
    repeat a row), its count and the facets (`GET /history/facets`: rows per sensor, key and event,
    each counted without its own filter so other choices stay offered). The filter lives in the
    page URL (`#/history?sensor=3,5&key=our_car`); a sensor's History tab is the same view with the
    sensor fixed, and links to the page. New rows are counted every `HISTORY["poll_s"]`
    (`newer_than` = the newest row when loaded) and shown on request, so the list never moves
    under a finger. Index `(sensor_id, created_at, id)`; indexes added later are created at start-up.

**The same tabs for every kind** (decided 2026-11-08), most used first: what it sees now (**Live**,
a state sensor's **Label**), **History**, **Dataset** (what it was taught) and **Quality** (how well
it does), in `ui.TABS_BY_KIND`. Before, a state sensor had seven tabs (Upload, Settings and Home
Assistant among them) that did not fit a phone, people could not find where to delete a sensor
(the Settings tab was off the screen), and *Quality* meant three things: how well a state sensor
does, what an object sensor was taught, and a sound sensor's place was called *Own sounds*. Now
what was taught is *Dataset* everywhere and *Quality* is only how well it does; links to the old
tabs still open where they went (`ui.OLD_TABS`). A tab that does not fit a very narrow screen goes
under *More* (`TabBar`), and the open tab stays in the row.

Reading sensors have **Live** (value, last read, the analysed frame and the image the reader saw),
**Quality** (accepted share today / 7 / 30 days, by reason, per day, and the rejected and checked
readings with *read correctly* / *misread*) and **History** (new values and rejected readings);
nothing is taught per reading sensor, so no Dataset. Their Settings has the region and the reading
in one section (*Region and reading*: mode, decimals, unit, device class, display), because the
cells are drawn over the region. It starts with the type — *digital display* or *mechanical
counter* (with its number of digits; the cells are drawn over the region in the wizard and in
Settings, a straightened region's in its perspective, inside it).

Object sensors have **Live** (the exact analysed frame with its boxes and per-class status),
**Dataset** (taught boxes per answer, own labels, frames filtered away lately; before anything was
taught, how to teach it) and **History** (appeared / cleared / filtered away, expandable to the
frame with boxes). Every box on Live and on a history frame can be tapped to teach it (§5). The boxes on Live
change together with the frame they belong to, so the page does not move while the next frame
loads.

Sound sensors have **Live** (the level against its line, each sound's score against its threshold,
the stream), **Dataset** (teaching and forgetting own sounds, and clips of the built-in ones) and
**History** (heard / no longer heard, clips played after a tap); their Settings has *Listening*
(sounds, levels, clips) and *Review*.

## 10. Data model & extensibility

- SQLite; schema version in `PRAGMA user_version` (`db.SCHEMA_VERSION`) with additive migrations
  (`db.MIGRATIONS`). An older version started on a newer database ignores the columns it does not
  know (rollback works; checked by the upgrade test).
- `sensor.kind`: `single_state`, `objects` (`sensor.objects` holds the fields of
  `settings.OBJECT_DEFAULTS`, the classes and the own labels `custom`), `reading`
  (`sensor.reading` holds the fields of `settings.READING_DEFAULTS`) or `sound` (`sensor.sound`, the
  fields of `settings.SOUND_DEFAULTS`); reserved for `multi_label`. Every reading is
  counted per sensor and local day in `reading_stat` (reads, accepted, rejected per reason);
  every rejected reading is a `prediction` row with its frame and `review_reason` "rejected"
  (one while the same reading waits for review, see §7)
  (spot checks: "spot_check"), and `read_ok` / `correct_value` hold the user's verdict. Verified
  readings are excluded from the history clean-up — they are the data a later reader
  improvement would learn from (schema v7). Object events are `prediction` rows (class or own
  label, `on`/`off`, or `filtered` when a class starts being filtered away, with `detections`);
  boxes taught to an object sensor are `sample` rows with `object_label`, `detected`, `box`,
  `score` (schema v10; their embeddings are cached under `roi_key` "taught"); readings are `prediction` rows with `state_key` "reading" and the
  value (or none when rejected), `probs` = text, value, reason.
- Labels live in a separate `sample_label` table (many-to-many) → multi-label needs no schema change.
- Extension points: backbone registry (`backbones.json`), detector registry (`detectors.json`),
  reader registry (`readers.json`, also the wheel readers),
  `sources.SOURCE_TYPES`, trigger settings.
- Versioned REST API (`/api/v1`) used by the frontend; `GET /api/v1/config` exposes every
  default and limit so the UI never hard-codes them.

## 11. Storage

| What | Where | In HA backup |
|---|---|---|
| Settings, DB, embeddings, trained heads | `/data` (per app) | Yes |
| Downloaded backbone models | `/data/models` | Excluded (re-downloadable) |
| Training images (and boxes taught to object sensors, as crops) | `/data/samples/<sensor>/` | Yes |
| Thumbnails of training images | `/data/thumbs/sample/` | Excluded (made again when asked for) |
| The people's taught faces (crops, shared by every sensor) | `/data/faces/` | Yes |
| History frames | `/media/visionstate/history/` (beta: `/media/visionstate_beta`) | With the media folder. Limits: 7 days and 2 GB by default, whichever comes first (see below) |
| Sound clips of the history (`.m4a`, or `.mp4` with video) | `/data/clips/<sensor>/` (`Settings.clips_dir`; not the media folder: a clip may hold voices) | Yes; the same limits as history frames |

What the user taught lives in `/data`, next to the database that lists it: Home Assistant backs up
an app's `/data` (also by itself before every update) but not the media folder, so training
images in the media folder came back without their rows, or rows without their images, after a
restore (issue #45). The media folder is also shown to every Home Assistant user by the media
browser. Only the history stays there: large, removed by its limits, fine to lose. Training images are
what the user labelled or taught (a taught box is a small crop, a state sensor's image a whole
frame), usually tens of MB in all; Settings → Storage shows how much.

Versions up to 0.9.1b2 kept training images in the media folder. They are read there until they
are copied (`engine.HistoryMixin.move_samples`, in the clean-up loop, so start-up is not held up);
the old copies stay for `SAMPLES_MOVE["keep_old_days"]` after the first copy, so restoring the
backup made before the update still gives the older version its images, then they are removed.
Files no sensor lists are left in the media folder.

History frames are full camera frames: the camera's own JPEG when the frame is one and needs no
turning (`imaging.original_jpeg`; not encoded again, so no time spent and nothing lost, and usually
smaller), otherwise JPEG 90. Training images are always encoded again: that leaves out what an
uploaded photo carries besides its pixels (where it was taken), as they go into exports. They are removed by age (`history_days`;
frames waiting for review get twice as long) and by total size (`history_max_gb`, 0 = no limit):
oldest first, frames waiting for review only when that is not enough. Both limits are a DB
setting edited in Settings → Storage (`/api/v1/storage`, which also reports disk use);
the former app option `history_retention_days` was removed in 0.6.1 without carrying its value
over (early days; the release notes say so). The clean-up runs every
10 minutes and right after the limits change. Training images are never removed
automatically. A frame is removed only once the removal of its row is committed, and frames no row
lists (the app stopped between writing a frame and its row) are removed once they are older than
`HISTORY_CLEANUP["orphan_age_s"]` — only in the history folders. Every image is written next to its
name and then moved there (`storage.Storage._write`), so a power cut or a full disk never leaves
half a picture under a name a row lists.

The database is SQLite in WAL mode with `synchronous=NORMAL`: safe from corruption, and a power
cut can lose only the last commit (a crash of the app loses nothing); it saves a sync of the log
at every commit, which matters on SD cards. Nothing on the event loop waits for it: every query of
an `async` function runs through `asyncio.to_thread` (`tests/test_event_loop.py` fails otherwise),
as a busy database would otherwise stop every sensor, MQTT and the API with it.

## 12. Import / export

- **Sensor bundle** (`.zip`): `manifest.json` (schema, app version), sensor settings, states,
  ROI, triggers, review overrides, all samples with labels (object sensors: taught boxes with
  their label, detected class, box and score, and the own labels).
- Camera credentials are removed from exported URLs; the importer re-enters them.
- **Readings to share** (`GET /sensors/{id}/reading-export`, Quality tab of a reading sensor),
  so reading can be improved: the readings checked by hand, then the rejected ones nobody checked
  (each newest first), then the accepted ones nobody checked (`"answer": "unchecked"`; never used as labels without a check,
  see `docs/WHEEL_READER_PLAN.md`), spread over their time when not all fit (a busy meter makes about
  200 a day: a week of them does not fit, and the newest alone would be one day), whose frame is kept — each only the region it was read in
  plus `export_margin` (the region is kept with every stored reading since 0.7.1b2,
  `probs["roi"]`; older ones are cut with today's region, `"region": "current"`; `"box"`: the
  region inside the image in pixels, as the margin is cut off at the frame's edges). One ZIP of at
  most `READING["export_max_mb"]` (GitHub takes 25 MB per file; about 1,000 readings); the
  readings that did not fit are counted (`left_out`).
  **Only the new ones** (`?new=true`, the button once something was exported): checked readings
  are kept for ever, so every export of everything repeats them, and fills up with them. Each
  reading sent is noted with its answer then (`probs["shared"]` = `[read_ok, correct_value]`,
  written by `bundle.mark_shared` after the file was sent, not when it is made: a download that
  breaks off marks nothing); an export of the new ones holds those not noted, or answered since
  (so a reading checked after it was shared goes again, with its answer). In the JSON details, not
  a column of its own: no database version for it, and deciding on a few columns takes under 0.1 s
  for 20,000 readings; compared in Python, as SQLite's `json_array()` makes a stored `true` a `1`.
  The export decides on those columns and reads the rows it writes a few at a time
  (`READING["export_load_rows"]`): reading every row with its details first took 200 MB of
  memory for 20,000 readings, too much beside Home Assistant on a Raspberry Pi
  (`tests/test_reading_export.py` checks it). The images are the time it takes (about 5 ms each on a
  PC, several times that on a Pi), so an export of the new ones is also the quick one.
  `readings.json` (`"format": 11`; 10 had no `"rest"` and 9 no `"ahead"` in a reading with pointer dials, 8 no turning dial's settings, 7 had `"seconds"` from the export's oldest reading, so two exports could not be put together, and no `"only_new"`; 6 had no pointer dials, 5 no `"straightened"`, 4 no `"confidence_rule"`, 3 no `"box"`, 2 left out
  the rejected readings nobody answered, so a sensor's checks could not be replayed: read text, value, rejection reason, confidence, answer, right value, day only and
  seconds since the sensor was made (the same in every export); per reading the reader id and app version (kept with every
  stored reading since 0.7.1b5, null before), whether the picture was greyscale (IR), whether
  the sensor's light was on and the camera picture's size; for the wheel reader each wheel's position, probability (the one the confidence is made
  of, `"confidence_rule"`) and most likely positions, the common shift and the value with the last wheel's fraction; a meter's
  pointer dials as more rows with where the needle was found, and each dial's picture as read), the reading
  settings without anything that tells where the sensor is (no source, name or region), the
  user's optional "What meter is this?" text, a README and a CC0 LICENSE — shared images may then
  be used in tests and evaluations. Images are crops of the stored frames at their resolution.
  The same frame read several times is exported each time (duplicates are removed by the
  training tools). The reader itself does not learn from the answers.
- Import always creates a new sensor and retrains it; bundles are validated like API input.
  `manifest.json` is capped (`UPLOAD_LIMITS["max_manifest_mb"]`); an unreadable image in a bundle
  is skipped and counted (the response's `skipped`), so an import never stops halfway.
- Not implemented: a sensor bundle with its trained head (retraining is faster than shipping it).

### Backup of everything (`backup.py`, `api/backup.py`, Settings → Backup)

For moving between installations and between the stable, beta and dev apps (which have their own
data and share entities): one ZIP with everything, and a restore that **replaces** everything.
Adding to what is there is left to the sensor bundle above: merging people, IDs and history of two
installations is much code for a rare need.

- **A copy of the database, not an export of its rows**: SQLite's backup of the live database,
  with the rows of the parts left out deleted from the copy. A new table or column is in every
  backup without code; `settings.BACKUP_PARTS` names each table's and each folder's part, and
  `tests/test_backup.py` fails for one that is in none, so nothing added later goes missing.
  Files go along by folder (`files/<Settings folder>/…`), thumbnails never (made again).
- **Parts** (all ticked at export): sensors and settings (always: rows, trained heads), training
  images, people and faces, history (with `reading_stat`), downloaded models. A restore empties
  the folders of every part but the models, also when the backup does not have the part (its rows
  are gone); models are only added (a missing one is downloaded again).
- **Camera passwords** are masked like in a bundle unless the user ticks them (unticked by
  default, `BACKUP["credentials"]`): a full backup is for moving one's own installation, where
  typing every password again is the usual pain, but the file then holds them. A restore lists
  the sensors whose password was masked.
- **Versions**: `backup.json` has the archive's `format` and the database's `schema`. An older
  backup is migrated by the usual migrations; a newer one (format or schema) is refused with what
  to do — an older version cannot know what a newer one stored. A backup made by every database
  version and format is kept in `tests/assets/backups/` (`tests/backup_fixture.py`, a test fails
  when the current one is missing), and every one is restored by every later version's tests.
  `Database.init` never lowers `user_version`, so a rollback or such a refused case never makes
  data migrations run twice.
- **Safety**: the upload is checked and extracted next to the live data and its database migrated
  there first; only then is the runtime stopped, its database closed (its worker threads must not
  write into the restored one: `Database.close`, waited for — counted before its pool is disposed
  of, which counts none afterwards), the live data moved aside and the
  restored moved in, and a new runtime started. Any failure puts the old data back; a restore cut
  off by a stop is undone (or finished) at the next start (`backup.clean_leftovers`). Requests made
  meanwhile wait for the new runtime (`BACKUP["hold_requests_s"]`) instead of failing — not Home
  Assistant's watchdog, which asks `/api/v1/alive` and gives up after a few seconds. Archive paths
  outside the known folders are ignored. The download is streamed (no temporary file of its size);
  the restore needs the upload and its contents on disk for a moment: free space is checked on the
  data folder's disk and on the media folder's when that is another one, before the upload when
  its size is given and again once it is in. Uploads reach the app
  streamed (`ingress_stream: true` in `config.yaml`): without it the Supervisor reads a request
  into memory and refuses one over 16 MB, which had also kept videos and sensor bundles under that.
  The database files are moved aside first, so a restore cut off before that leaves the live
  database alone. Each folder is extracted on the disk it goes to (`<media>/.restore` for the
  history, `backup._stage_root`): the media folder may be network storage, and copying the history
  there while the app is stopped could outlast Home Assistant's watchdog; the swap only renames. The staging folder is left out of Home Assistant's backups (`backup_exclude`).
- **A backup is not trusted more than a sensor bundle**: every sensor in it is validated like a
  bundle import (`api.imports.validated_sensor`, shared by both), which also catches a setting of a
  newer version that needed no new database version (a new reading mode, a new display). A value
  that is only outside today's limits (`api.imports.OutOfLimits`: a limit narrowed since) is kept,
  as an update keeps it, so it never keeps anyone from restoring their own backup. Its
  database may hold only tables and indexes (a trigger would run with the app's writes); model
  files come back only when they are a registry's file with its SHA-256 (`_keep_known_models`:
  the app loads a model it finds without checking it again), and the heads folder keeps only
  `<id>.npz` and the marker files (`backup._keep_heads`; an old pickle becomes the marker, so no
  version ever unpickles a file from a backup). Not validated: the global settings
  in `setting` (read through `merge_*` with defaults, like those of an older version).
- **Bundle or backup**: the two archives tell each other apart (`manifest.json` / `backup.json`)
  and say where the other one goes (Import a sensor / Settings → Backup).
- **Home Assistant**: sensors and people that are only in the app before the restore have their
  entities removed — once the restored data runs and MQTT is connected (the runtime's
  `on_first_connect`), so a restore that fails keeps them; those in the backup keep their unique
  IDs and so their entity IDs.

## 13. Configuration

App options are only for logging and a broker Home Assistant does not provide (list in DOCS.md).
Everything else (AI models, review rules, sensor settings) lives in the UI and the database, so it
is part of backups and needs no restart.

## 14. Roadmap

| Milestone | Content | Version |
|---|---|---|
| **MVP** ✅ | HA camera source, sensor + ROI, labelling, training, MQTT sensor, amd64+aarch64 | 0.1.0 |
| **Training UX** ✅ | Upload (images/ZIP/video), review queue, dataset, quality, history | 0.1.0 |
| **Triggers** ✅ | HA entity triggers, region change detection, bursts | 0.2.0 |
| **Hardening** ✅ | Credential redaction, import validation, upload limits | 0.2.1 |
| **Review rules** ✅ | Global rules with per-sensor overrides | 0.3.0 |
| **Prebuilt images** ✅ | GHCR images, releases | 0.3.1 |
| **Data quality** ✅ | Possibly mislabelled samples, review queue entity, wizard triggers step | 0.4.0 |
| **Maintenance** ✅ | Dependency updates, version-safe head reload, image smoke test, beta channel, Python 3.14, clean exit on stop | 0.6.0 (betas 0.4.1b1–b3) |
| **Region shapes & mobile** ✅ | Polygon regions, mobile layout fixes, Playwright UI tests in CI | 0.6.0 (betas 0.4.1b5–b6) |
| **Object sensors** ✅ | Pretrained detector (D-FINE), per-class binary + count entities, Live tab | 0.6.0 (beta 0.5.0b1) |
| **Reading sensors** ✅ | OCR of displays (PP-OCRv6), counter / value / time left, plausibility checks | 0.6.0 (betas 0.6.0b2–b4) |
| **Mechanical counters** ✅ | Rolling digit wheels (water, gas): one cell per wheel, digit count check | 0.6.1 (beta 0.6.1b6) |
| **Teaching object sensors** ✅ | Correct a box (not it / something else), own labels ("Our car"), missed boxes, Quality tab | 0.6.3 (beta 0.6.3b10) |
| **Readings & light** ✅ | Reading Quality tab and review of rejected readings, extra reading entities (rate, problem, reader image), a light for each check, regular check off / trigger states, entity IDs without prefix | 0.6.3 (betas 0.6.3b1–b16) |
| **Hardening** ✅ | Loops that survive unexpected errors (MQTT bridge, sensor loops), redacted log lines and tracebacks, source address checks, frame and image size limits, sturdier import, engine split into a package, coverage in CI | 0.6.4 |
| **History** ✅ | History page with filters shared by every sensor's History tab, the images behind the Quality tab's mix-ups | 0.7.0 |
| **Wheel reader** ✅ | Mechanical counters read wheel by wheel with a model made for VisionState; wheels mid-turn read right; export v2 of readings | 0.8.0 (betas 0.7.1b3–b6) |
| **Review reminder** ✅ | A notification in Home Assistant (optionally a push) when frames have waited for review a long time | 0.8.0 (beta 0.7.1b1) |
| **Larger models, tunable teaching** ✅ | D-FINE M and L, DINOv2 base, a model comparison in Settings, teaching limits globally and per sensor | 0.9.0 (beta 0.8.1b1) |
| **Recognising faces** ✅ | Faces in person boxes (YuNet), people taught by face and shared by every camera (SFace, or AuraFace for a fast PC), a People page, an entity per person saying where they are, unknown person, review questions, export opt-in — phases 1–3 of [`FACE_RECOGNITION_PLAN.md`](FACE_RECOGNITION_PLAN.md), and teaching a face from photos | 0.9.0 (betas 0.8.1b3–b5) |
| **Counter limits** ✅ | A counter's limit grows with the time it was away (learned, a fixed rate or per reading), Review moves a counter on, readings held when the camera's picture changes size, training images in the app's storage (backups hold them) | 0.9.1 (betas 0.9.1b1–b6) |
| **Reviewing readings** ✅ | A counter's value sent at its first reading, decimals for its rate, a rejected reading that repeats waits in Review once, Review shows a reading's region large and one sensor at a time | 0.9.2 (betas 0.9.2b1–b4) |
| **Backup of everything** ✅ | One file with everything (parts to leave out, camera passwords only when ticked), a restore that replaces it and keeps the entities, backups of every database version kept in the tests; uploads over 16 MB through Ingress; much less memory (no ONNX Runtime arena, classifier without scikit-learn) | 0.10.0 (betas 0.10.0b1–b7) |
| **Wheel reader v2** ✅ | Benchmark, `wheels-v2` (cells with context, weakest-wheel confidence) the default for new counters, counters keep the wheel reader they read with, exports say where the region is in each image | 0.10.1 (betas 0.10.1b1–b4) |
| **Lighter on Home Assistant** ✅ | Far fewer recorder rows and MQTT messages (values sent when they change, pictures and boxes at a change or every few minutes), less CPU per check, RTSP streams kept open during bursts, history keeps the camera's own JPEG, pages rest while hidden | 0.11.0 (betas 0.11.0b1–b2) |
| **Straightened reading regions** ✅ | A reading sensor's region read upright: four corners with a marked top, any angle and perspective in one step (issue #58; tests read a counter turned 125° and seen at an angle). | 0.13.0 (betas 0.12.0b1–0.13.0b10) |
| **Pointer dials** ✅ | A water meter's pointer dials placed on its straightened face and read together with the wheels (issue #59; tests read a drawn meter with four dials turned and at an angle, and a real meter with pale, drop-shaped needles; a pale pointer under infrared is found by its shape, issue #96). Left: more real meters, at night, and placing dials by hand on a phone — status per step in [`POINTER_DIAL_PLAN.md`](POINTER_DIAL_PLAN.md) | 0.13.0 (betas 0.12.0b1–0.13.0b10) |
| **What a sensor has in Home Assistant** ✅ | A Home Assistant tab per sensor (send values, don't send, not in Home Assistant, and which entities), and a snapshot entity per object, with its shape and a new picture when it moves (discussion #62) | 0.13.0 (betas 0.12.0b6–0.13.0b6) |
| **Speed test** ✅ | Settings → Speed test: AI models measured on the user's own machine with a sensor's camera or microphone, models downloaded for it and deleted again, a report to share, and the threads per AI model to choose (discussion #71) | 0.14.0 (betas 0.14.0b1, b4) |
| **Sensors on one camera share pictures** ✅ | One picture for every sensor on a camera asking at the same moment, their checks on the moments they have in common (issue #63, with @Docter77) | 0.14.0 (beta 0.14.0b2) |
| **Teaching sounds, thresholds from answers** ✅ | Sound sensors hear a camera through Home Assistant; built-in sounds taught with the household's clips (and what they are not), own sounds recorded from the sensor's microphone, sounds almost heard asked about (by the AI's own score, quiet after five no); a threshold suggested from the Review answers on every kind of sensor, an answer counting while what it taught is there; clips with the camera's video and all their sound | 0.14.0 (betas 0.14.0b3, b5, b7, b8) |
| **Nothing phones home, checked** ✅ | ONNX Runtime's telemetry to Microsoft switched off, and CI fails when the image reaches anything beyond its broker and camera | 0.14.0 (beta 0.14.0b6) |
| **Pictures with their time, cheaper taught boxes** ✅ | Every picture sent carries in its EXIF when its frame was taken and which part of the frame it shows, each check's time part by part in the debug log, a taught box that stays where it was compared again every third check (discussion #83) | 0.15.0 (betas 0.15.0b1–b2) |
| **One sensor page for every kind** ✅ | The same tabs for every kind, Settings beside Pause in sections with one Save | 0.15.0 (beta 0.15.0b3) |
| **Licence plates** ✅ | Own cars known by their plate, by their look or both, one list of cars shared by every camera (cars that look the same told apart by their plates), unknown plates read into Home Assistant as one event per visit, a car's look learned from its plate, as many countries as possible — an open plate model and two made for plates (accepted first), a benchmark of 53 plates — [`PLATE_RECOGNITION_PLAN.md`](PLATE_RECOGNITION_PLAN.md) | 0.15.0 (betas 0.15.0b5–b17) |
| **ESP32 microphones and cameras of our own** ✅ | ESPHome firmware and a guide in the app (boards, wiring, install), a camera set up for what each sensor looks at, its own flash and a light only when it is dark, a microphone that can be a voice assistant too — [`ESP32_PLAN.md`](ESP32_PLAN.md), [`esphome/README.md`](../esphome/README.md) | 0.15.0 (betas 0.15.0b7–b23) |
| **Turning dials** ✅ | A reading sensor for one dial going round: the flow (ft³/min, L/min, kW …) and *running*, a black needle with print and a counterweight read (a public-domain US gas meter in the tests), checks every few seconds while it turns; US units (gal, ft³, CCF, MCF) for counters. Left: the flow compared with a real meter's counter — [`TURNING_DIAL_PLAN.md`](TURNING_DIAL_PLAN.md) §6 | 0.16.0 (betas 0.16.0b1, b23, b25) |
| **Faces and plates between the checks** ✅ | A camera's stream kept open (only its key frames decoded until someone comes), faces and plates looked for in it between the checks and in a burst while someone is there, Home Assistant cameras over WebRTC (about a second behind), streams that stall opened again — [`FACE_RECOGNITION_PLAN.md`](FACE_RECOGNITION_PLAN.md), [`PLATE_RECOGNITION_PLAN.md`](PLATE_RECOGNITION_PLAN.md) §11 | 0.16.0 (betas 0.16.0b6–b22) |
| **Wheel reader v3, pale pointers** ✅ | `wheels-v3` the default for new counters (a wheel caught turning under infrared read right), a wheel with its own crop for unevenly spaced wheels, a pale pointer found under infrared, by day and in a tinted picture (issue #96) — [`WHEEL_READER_PLAN.md`](WHEEL_READER_PLAN.md) | 0.16.0 (betas 0.16.0b20–b29) |
| **Better counter readings** | More shared meters, labels, loss and calibration for the next model, later the last value as an expectation — status per step in [`WHEEL_READER_PLAN.md`](WHEEL_READER_PLAN.md) | planned |
| **Several readings in one picture** ✅ | A reading sensor per thing read, the sensors on one camera sharing their pictures, and with the same light one picture in it — [`READINGS_PLAN.md`](READINGS_PLAN.md) | 0.17.0 (beta 0.17.0b1) |
| **Gauges** ✅ | A reading sensor for needles on scales (pressure, temperature, humidity), a sensor per gauge (an engine panel: several sensors on its camera): the needle reader's long-needle path, a scale set from marks the user points at — [`GAUGE_PLAN.md`](GAUGE_PLAN.md) | 0.17.0 (beta 0.17.0b1) |
| **Sound sensors** ✅ | A fourth sensor kind: sounds in a camera's or a microphone's stream, own sounds taught from clips, clips with the camera's video, review questions — status and what is left in [`SOUND_PLAN.md`](SOUND_PLAN.md) §13 | 0.13.0 (betas 0.13.0b1–b10) |

**Open ideas** (not scheduled): more on the History page (export of a filtered selection, a
summary per hour or day, "seen in the frame" as a filter, saved filters, bulk actions); merge
import of a backup;
less camera traffic (reuse the engine's latest frame in the UI); burst checks of sensors on one camera on shared
moments too (today they share when they happen to coincide); ONVIF in the RTSP source (the camera's
address and password give its stream addresses to pick from: for a camera not in Home Assistant, since
one in it is read over WebRTC, §6); a sensor's stream rewound when a vehicle first comes (the last
seconds of packets scanned for its plate) — only if the debug trace shows plates readable before
the burst started;
video de-duplication on the ROI instead of the full frame; light theme following Home
Assistant; per-sensor model
choice with unloading of idle models (DINOv2 stays loaded: object sensors that were taught use
it); zones and line crossing for object sensors; classes outside COCO (an open-vocabulary
detector) — until then, a state sensor covers many of them ("parcel on the doorstep"); for sound
sensors: stock ESPHome microphones, CLAP sounds described by a text.
