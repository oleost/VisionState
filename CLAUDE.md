# CLAUDE.md

VisionState — a Home Assistant app that turns camera images and sound into sensors, all locally:
**states** the user teaches it (garage door open/closed; embedding model + small per-sensor
classifier), **objects** found by a pretrained detector (people, cars, animals), **readings**
(a number on a display or the wheels of a meter) and **sounds** heard in a stream (sirens, alarms,
own sounds taught from clips). This file is the contributor guide for people
and AI assistants.

- **Language:** everything in the repository (code, comments, UI text, docs, commit messages) is
  written in English.
- Public repository `github.com/oleost/VisionState`, Apache-2.0, owned by its maintainer (oleost).
  The maintainer (and Claude working for them) commits straight to `beta`; everyone else opens a
  pull request against `beta`. Branches and releases: [`docs/RELEASING.md`](docs/RELEASING.md).

## Where things are written down

Every fact has **one** home; other files link to it instead of repeating it.

| What | Home |
|---|---|
| What the app does for a user, how to use it, the defaults a user sees | [`visionstate/DOCS.md`](visionstate/DOCS.md) (the app's *Documentation* tab) |
| The pitch, install, screenshots | [`README.md`](README.md) (and the short store text `visionstate/README.md`) |
| Design decisions and why, non-goals, roadmap, open ideas | [`docs/SCOPE.md`](docs/SCOPE.md) |
| Where the code is, how a check flows, data on disk, recipes for common changes | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| Values of defaults, limits and tunables | `settings.py` and the model registries — docs name the setting, not its value (DOCS.md may state what the user sees) |
| Branches, channels, CI, release steps | [`docs/RELEASING.md`](docs/RELEASING.md) |
| The weekly maintenance report, what to do about its items, what else to look at | [`docs/MAINTENANCE.md`](docs/MAINTENANCE.md) |
| How to work: principles, checks, testing, pitfalls | this file |
| The wheel reader model: data, licences, results, how to train it | [`tools/wheelreader/README.md`](tools/wheelreader/README.md) |
| The plan for better counter readings, and its status | [`docs/WHEEL_READER_PLAN.md`](docs/WHEEL_READER_PLAN.md) |
| Pointer dials: research, decisions, the plan and its status | [`docs/POINTER_DIAL_PLAN.md`](docs/POINTER_DIAL_PLAN.md) |
| Turning dials (a flow from one dial going round): research, decisions, the plan and its status | [`docs/TURNING_DIAL_PLAN.md`](docs/TURNING_DIAL_PLAN.md) |
| Gauges (a needle on a scale): research, the proposals, the plan and its status | [`docs/GAUGE_PLAN.md`](docs/GAUGE_PLAN.md) |
| Several readings in one picture (a sensor each, sharing pictures and light): the decision and its status | [`docs/READINGS_PLAN.md`](docs/READINGS_PLAN.md) |
| Face recognition: models, licences, privacy, the plan and the decisions made building it | [`docs/FACE_RECOGNITION_PLAN.md`](docs/FACE_RECOGNITION_PLAN.md) |
| Licence plates: models, licences, privacy, the plan and its status | [`docs/PLATE_RECOGNITION_PLAN.md`](docs/PLATE_RECOGNITION_PLAN.md) |
| Sound sensors: models, licences, privacy, measurements, the decisions, status and what is left | [`docs/SOUND_PLAN.md`](docs/SOUND_PLAN.md) |
| ESP32 microphones and cameras of our own: the plan, the decisions, what is checked | [`docs/ESP32_PLAN.md`](docs/ESP32_PLAN.md) |
| The ESPHome firmware: boards, wiring, how to install it | [`esphome/README.md`](esphome/README.md) |
| The sound model: how it is made and published | [`tools/soundmodel/README.md`](tools/soundmodel/README.md) |
| What changed in a version | `visionstate/CHANGELOG.md` (written at release, never edited afterwards, except that a stable release merges its betas' entries into one) |
| Test image sources | `visionstate/backend/tests/assets/README.md` |

- Update the home of a fact **in the same change** as the code; a change that makes a doc wrong is
  not finished.
- No "as of version X" or "currently vN" status lines outside the CHANGELOG and the roadmap: they go
  stale. Say what is, and let git say when.
- `tests/test_docs.py` (backend, runs in CI) checks every Markdown link, every repository path and
  every `module.name` / `settings.X["key"]` in backticks against the code — a rename that leaves a
  doc behind fails the tests.

## Principles (do not break these)

- **No telemetry, nothing "phones home".** Download counts on GHCR are the only usage signal.
  Libraries count too: ONNX Runtime's official builds send telemetry to Microsoft unless it is
  switched off (`ORT_DISABLE_TELEMETRY` in `backend/visionstate/__init__.py`
  and the Dockerfile; `tests/test_no_telemetry.py`), and CI's `scripts/network_watch.sh` fails on
  any connection the image makes beyond its broker and camera. Check a new or bumped library's
  privacy notes.
- **In Home Assistant only reachable through Ingress** (requests from other addresses are refused);
  outside Home Assistant (`compose.yaml`) the app has no login — documented, keep it that way:
  `VISIONSTATE_ALLOWED_CLIENTS`, `VISIONSTATE_ALLOWED_HOSTS` and a reverse proxy limit who reaches it
  (`docs/SCOPE.md` §4).
- **Credentials never leak:** `redact.py` masks camera credentials in logs, errors and exports (a full
  backup holds them only when the user ticks *Camera passwords*, unticked by default), and every log
  line, a library's debug output and uvicorn's included, goes through its formatter, which also masks
  tokens (the app's Home Assistant token, `settings.SECRET_FIELD_KEYS`).
- **No hard-coded defaults** outside `settings.py` / the registries; the UI reads them from
  `GET /api/v1/config`.
- **A backup holds everything:** every table and data folder belongs to a part of
  `settings.BACKUP_PARTS` (tests fail otherwise), and a new database version gets a kept backup in
  `tests/assets/backups/` (`python -m tests.backup_fixture`) that every later version restores.
- Home Assistant state values stay lower-case keys (`open`, `car_parked`); unique IDs and topics
  never change once released.
- Marketing text (README, release notes) promotes VisionState on its own merits — no comparisons
  with other products.

## Conventions

- `visionstate/` is the Home Assistant app (build context of the Dockerfile); the map of the code
  is [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — keep it current when the structure changes.
- Sensor kinds (`settings.SENSOR_KINDS`): `single_state`, `objects`, `reading`, `sound`. A new feature says
  which kind(s) it applies to.
- New engine code goes into the part (mixin) it belongs to. A long-running loop must survive any
  exception (log it once, try again) — only `CancelledError` may end it. Database work in an
  `async def` goes through `asyncio.to_thread` (`tests/test_event_loop.py` fails otherwise).
- What is sent to Home Assistant must not change at every check unless the result does (no
  timestamps, no needless decimals, pictures through `_send_on_change`): Home Assistant stores
  every change as a new row (`docs/SCOPE.md` §8).
- Model registries (`backbones.json`, `detectors.json`, `readers.json`, `faces.json`, `sounds.json`): entries are never changed
  or removed once released (their texts, measured footprint and similarity limits may be); a new model gets a new id, pinned by Hugging Face revision and SHA-256,
  and is checked against real inputs in the tests (one public ONNX conversion turned out to be
  broken and only a test with real photos showed it).
- Frontend: colours/type/spacing only in `tokens.css`, UI constants in `ui.ts`, API URLs only in
  `api.ts`, app paths in `router.svelte.ts`. There is **no formatter** for the frontend (single
  quotes, ~120-character lines, kept by hand) — never run Prettier on it. Backend: ruff format.
- Never rely on Ctrl/Shift/hover-only interactions; hide keyboard hints with `.kbd-only`.
- A new sensor kind or feature uses the UI the others use (the picker, chips, score bars, review
  answers, settings page: `docs/ARCHITECTURE.md` lists them). When it needs more, improve the shared
  component for every kind; never a copy of it for one.
- Test images must be CC0 / public domain (sources in `tests/assets/README.md`) or drawn by our own
  code (`tests/displays.py`). Local experiment data lives in `/VisionStateLocal/` (ignored by git,
  outside the Docker build context): images with other licences may be used there for trying things
  out, never in the repository, the tests or a shipped model; its `README.md` lists each source.

## Checks

- Backend: `cd visionstate/backend && .venv/Scripts/python -m pytest -q && .venv/Scripts/ruff check visionstate tests && .venv/Scripts/ruff format visionstate tests`
  and the types `.venv/Scripts/pyright --pythonpath .venv/Scripts/python.exe` (0 errors; on Linux and
  macOS the venv's programs are in `.venv/bin/`). Tests need
  the bundled models once: `python -m visionstate.backbones models` (`--all` adds the downloadable
  ones, so `tests/test_models.py` checks every model). CI fails below 88 % coverage;
  `--cov=visionstate --cov-report=term-missing:skip-covered` shows what is not tested.
- Frontend: `cd visionstate/frontend && npm run check && npm run build`.
- UI: see the routine below — every UI change, and before every beta release.

## Run it locally

```bash
cd visionstate/backend
py -3.14 -m venv .venv                     # inside the project: long paths break pip elsewhere on Windows
.venv/Scripts/pip install -r requirements-dev.txt
.venv/Scripts/python -m visionstate.backbones models
VISIONSTATE_DATA=./dev/data VISIONSTATE_MEDIA=./dev/media VISIONSTATE_BUNDLED_MODELS=./models \
  HA_URL=http://homeassistant.local:8123 HA_TOKEN=<long-lived token> \
  VISIONSTATE_MQTT_HOST=<broker> .venv/Scripts/python -m visionstate
```

The UI is then on port 8099 (no login: only on your own machine). `npm run dev` in
`visionstate/frontend` serves the UI with hot reload and proxies `/api` to it. On Windows set
`PYTHONUTF8=1` for scripts that read or write source files; the app handles the Windows event loop
itself (`__main__.py`).

- **Fake camera** (no Home Assistant needed): `python scripts/fake_camera.py 8765`, and use
  `http://127.0.0.1:8765/…` as an *HTTP snapshot URL*: `/snapshot.jpg` (a drawn garage door;
  `/set?state=open|closed|partial`, `/set?night=1`), `/photo/<name>.jpg` (the CC0 photos from
  `backend/tests/assets`, for object sensors), `/display.jpg?text=12:05&style=lcd|led` (a drawn
  seven-segment display), `/plate.jpg?text=VS 12345` (a real car, CC0, with that licence plate drawn on
  it) and `/counter.jpg?value=89939.5&digits=7&decimals=3` (a drawn mechanical
  counter; `.5` = the last wheel half way to the next digit; with `&camera=a`,
  `/set?wider=400&camera=a` makes it come back wider, like a camera that changed its size; with
  `&turn=125` the camera hangs askew, `&tilt=0.4` also sees it at an angle, and
  `/counter-region.json?digits=7&turn=125&tilt=0.4` is the region to straighten),
  `/meter.jpg?value=187.34565&turn=20&tilt=0.2` (a drawn water meter: five wheels and four pointer
  dials; `/meter-region.json` with the same `turn` and `tilt` gives its region and its dials as a
  sensor stores them) and `/dial.jpg?rpm=2` (a drawn gas meter test dial, a black needle with a
  counterweight, turning `rpm` times a minute in real time; `&position=4.7` holds it, `&ccw=1`), `/gauge.jpg?angle=0`
  (a drawn 0–10 bar gauge, its needle at that angle from the top) and `/panel.jpg?left=0&right=90` (an
  engine panel: an LCD hour meter between two gauges; `/panel-region.json` gives the region and the
  gauges' circles as a sensor stores them).
  For sound sensors (as the stream URL): `/sound.wav` (endless sound, like an ESP32 microphone) and
  `/camera.ts` (H.264 video with sound, like a camera); `/play?sound=siren|dog_bark|smoke_alarm|speech|chime`
  plays a sound once in both (`&gain=0.1`: quieter, so it is only just heard). An ESP32 camera of
  ours: `/esp32/snapshot.jpg` answers as the firmware does (the `X-VisionState-Camera` header;
  `?size=&quality=&clock=&exposure=&gain=` set it up), `/esp32/state` says how it is set up. The sound model comes with `python -m visionstate.backbones models --all`.
- **The Home Assistant side:** any local MQTT broker (e.g. Mosquitto on 1883) and
  `VISIONSTATE_MQTT_HOST=127.0.0.1`: discovery configs appear under `homeassistant/…`, values under
  `visionstate/<slug>/…`.
- **On a real Home Assistant, without a release:** build the working copy as a *local app*. Copy the
  `visionstate/` folder (without `node_modules`, `dist`, `.venv`, `models`) into the `local_apps`
  folder of Home Assistant (older versions: `addons`; reach it with the Samba or Terminal & SSH app),
  and in that copy's `config.yaml` delete `image:` and give it its own `name`, `slug`, `panel_title`
  and `VISIONSTATE_MEDIA` folder. Home Assistant then builds the Dockerfile itself, the same image
  as a release (*Local apps* in the app store; after a change: *Rebuild*). It shares MQTT topics and
  unique IDs with an installed VisionState, so never run both at once; it has its own data (move
  everything with Settings → Backup, or single sensors with export/import). This is how changes are tried on Home Assistant during development;
  a beta is released when the maintainer asks for one.

## UI testing routine

Many users run Home Assistant on phones and tablets.

- **Automated:** `cd visionstate/frontend && npm run build && VS_PYTHON=../backend/.venv/Scripts/python npm run e2e`
  (Playwright, `e2e/`; once: `npx playwright install chromium webkit`). It starts the backend and
  `scripts/fake_camera.py`, seeds one sensor of each kind (a trained state sensor, an object sensor
  on a real photo, reading sensors on a drawn display and a drawn mechanical counter, a sound sensor on
  the fake camera's stream with sound — skipped while the sound model is not on disk), and runs every
  page on **desktop** (1440×900, mouse), **mobile** (Pixel 7, real touch via CDP) and **iphone**
  (iPhone 14, WebKit like the Home Assistant app on iOS): no console errors, no sideways scrolling,
  no text running out of buttons or cards, plus the wizard, region editor gestures, labelling,
  review, boxes, teaching and readings. Add a test for every new page or gesture.
- Look at the full-page screenshots in `test-results/pages/{desktop,mobile,iphone}/` for every page.
- **Then by hand in a real browser** (Claude: the Chrome tools) — passing tests are not enough:
  start `scripts/fake_camera.py 8198` and the backend (`VISIONSTATE_PORT`, `_DATA`, `_MEDIA`,
  `_FRONTEND=frontend/dist`, `_BUNDLED_MODELS` as in `playwright.config.ts`; a copy of the last e2e
  run's `data` and `media` folders gives seeded sensors), use the changed screens at desktop width
  and at ~390 px, and check the console. Reload after a rebuild (a hash-only navigation keeps the
  old page). A Chrome window does not get narrower than 500 px: for a real phone width, open any
  same-origin URL (e.g. `/api/v1/status`) and replace the page with
  `<iframe src="/#/…" style="width:390px;height:844px">`.
- Handy: only the phone `npx playwright test --project=mobile`; one test `-g "reading sensor"`;
  watch it `--headed` or step through it `--ui`; after a failure `npx playwright show-trace
  test-results/<test>/trace.zip`.
- **Demo sensors:** `python scripts/seed_demo.py --url <app> --images <camera>` seeds one sensor of
  each kind (Driveway with Tom and "Our car MK19 HBW", Garage door, Water meter, and with `--sound <stream>`
  the sound sensor Hallway) on any instance: locally
  with `--images http://127.0.0.1:8765/photo` (the fake camera), or on an installed app with
  `--app <slug>` (photos from GitHub). Running it twice changes nothing.
- **Docs screenshots** (`docs/promo/`): seed the demo sensors on a local backend with a local MQTT
  broker (so the header shows *MQTT connected*), with the fake camera's stream for the sound sensor
  (`--sound http://127.0.0.1:8765/camera.ts`), then
  `VS_PROMO_PLAY="http://127.0.0.1:8765/play?sound=smoke_alarm" node e2e/promo.mjs <app URL>` in
  `visionstate/frontend` (1440 px wide, device scale 1.2; `sound.png` shows the smoke alarm heard). Not a broker another VisionState is
  connected to: both use the same client ID and push each other off every few seconds (on a test
  broker that is in use, `VISIONSTATE_DISCOVERY_PREFIX` keeps the entities out of Home Assistant,
  but not that).
  The Home Assistant screenshots (`ha-*.png`) are taken by hand on a real Home Assistant. Then
  `python scripts/promo_collage.py` puts them all on `docs/promo/collage.png` (to share; what it is
  made of: `docs/promo/README.md`). Show the maintainer before publishing.

## Test pitfalls found the hard way

- Sound tests need the sound model on disk (`python -m visionstate.backbones models --all`): without `backend/models/ced-tiny.onnx` the e2e sound seed and tests are skipped
  and look green. Check for "skipped" before calling a sound change tested.
- A test must not hang on a score near a line the code decides by. The full CC0 siren scores
  about 0.92, right at the review question's line (0.925 with threshold 0.85): asked or not by
  where the 2-s windows fall. The e2e plays it quietly (`/play?sound=siren&gain=0.1`: about 0.6,
  heard from 0.5, asked below 0.75), and about one play in 70 is not heard at all: play again until
  asked (`playSirenUntilAsked`). One sound can also be asked about as two (a siren as a smoke
  alarm too): answer whichever question shows and count the queue before and after.
- Playwright's `hasText` matches a case-insensitive substring: "Our siren heard" contains "siren
  heard". Find a row by its exact heading: `filter({ has: page.getByText('Siren heard', { exact: true }) })`.
- The fake camera gives every stream its own queue of what `/play` plays, so that each stream hears
  every sound. Remove a stream's queue by identity: `list.remove` compares by value, and empty queues
  are equal. A test helper with threads needs the same care as app code.

- The UI polls frames and status, so the network never goes idle — wait for elements or for
  `img.complete`, never for `networkidle`.
- History rows and retrains happen *after* a value or state is published. Never read them right
  after; poll with `wait_for` / `expect.poll`. A sensor reports `ok` with its first model — wait for
  `model.n_samples` when a test needs the model trained on all labels.
- Touch in Playwright goes through CDP (`e2e/helpers.ts`): a fast release starts a fling that
  swallows the next tap, so drags rest briefly before lifting. Full-page screenshots drop touch
  emulation — assert touch-only CSS in the test, not from a screenshot.
- A change that makes text longer while something reloads can shift the page on phones and make a
  tap land elsewhere; keep the last result on screen while re-testing.
- A Svelte `$effect` tracks every state read until the first `await` of any function it calls. If
  that function later sets what it read, the effect restarts it on every answer, which can
  poll the camera dozens of times a second. Call such functions with `untrack`, name the real dependencies with `void x`, and give a polling loop a counter so a
  restart ends the old loop. The e2e test "no page asks the server more often than it polls"
  counts requests per page.
- State set in a ResizeObserver's callback — which is what `bind:clientWidth` does — flushes every
  update the page has waiting while the browser is still delivering size changes; when one of
  them resizes what is observed, WebKit reports "ResizeObserver loop completed with undelivered
  notifications" (seen once in CI on the dashboard, never locally). Measure in a timeout instead,
  like `measure` in `DetectionBoxes.svelte` (not the next animation frame: none comes in a hidden tab).
  Seen once more in CI with that in place, while the cards' pictures came: observe only where the size is
  used (the dashboard's boxes have no labels, so nothing is observed there).
- The Chrome tab Claude drives counts as hidden (`document.visibilityState`), and every page polls
  only while visible (`lib/poll.ts`, live frames, history): there nothing updates by itself. Use
  `setVisibility` (e2e) or override it by hand.
- A backend test that swaps in a fake camera after `TestClient(create_app(...))` has started may
  see the first check use the real one (and the sensor go *unavailable*): wait for the state you
  expect with `wait_for`, never read it once.
