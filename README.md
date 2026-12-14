<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/promo/logo-dark.png">
    <img alt="VisionState" src="docs/promo/logo-light.png" width="360">
  </picture>
</p>

<p align="center">
  <b>Turn your cameras and microphones into Home Assistant sensors — with a local AI you teach in minutes.</b><br>
  Is the garage door open? Who just came home, and is that our car? What does the water meter say? Is the smoke alarm going off?
</p>

<p align="center">
  <a href="https://github.com/oleost/VisionState/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/oleost/VisionState/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Version" src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2Foleost%2FVisionState%2Fmain%2Fvisionstate%2Fconfig.yaml&query=%24.version&label=version&color=7ee2b8">
  <img alt="Architectures" src="https://img.shields.io/badge/arch-amd64%20%7C%20aarch64-5aa9ff">
  <img alt="Runs locally" src="https://img.shields.io/badge/runs-100%25%20local-c39bff">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/oleost/VisionState?color=ffa24c"></a>
  <a href="https://buymeacoffee.com/o1ep"><img alt="Buy me a coffee" src="https://img.shields.io/badge/buy%20me%20a-coffee-ffdd00?logo=buymeacoffee&logoColor=black"></a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Foleost%2FVisionState">
    <img src="https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg" alt="Add repository to my Home Assistant">
  </a>
</p>

<p align="center">
  <img src="docs/promo/dashboard.png" alt="VisionState with a driveway, a garage door and a water meter sensor" width="900">
</p>

## Four kinds of sensor

### 🚪 States

*Garage door open, closed or halfway*, the gate shut, the lights on in the shed.

Click a few examples of each state; it learns in about a second.

### 🧍 Objects & people

*Tom is home*, *our car is in the driveway*, a cat and a bicycle on it, an unknown person at the door.

Pick from 80 objects — no training. Name people by their face once; every camera knows them.
Your own cars are known by their look, their licence plate or both — and a car that is not yours
can be reported with its plate.

<p align="center">
  <img src="docs/promo/objects.png" alt="An object sensor recognising Tom by his face and telling our car from any car" width="900"><br>
  <em>Tom recognised by his face, and our own car told apart from any other car.</em>
</p>

<p align="center">
  <img src="docs/promo/people.png" alt="The People page with the faces taught for Tom" width="900"><br>
  <em>A few photos from your phone are enough to start; faces never leave your Home Assistant.</em>
</p>

### 🔊 Sounds

*The smoke alarm is going off*, a siren, the dog barking, the baby crying — and your own doorbell or the washing machine beeping when it is done.

Pick from about 80 sounds, or teach your own from a few clips. A camera's microphone or an ESP32 with a microphone; it hears what kind of sound it is, never what is said.

<p align="center">
  <img src="docs/promo/sound.png" alt="A sound sensor hearing a smoke alarm, with its level and each sound's score" width="900"><br>
  <em>A smoke alarm heard in the hallway; the doorbell is an own sound, taught from a few clips.</em>
</p>

### 🔢 Readings

*The water, gas or power meter*, the minutes left on the washer.

Draw a box around the number. Counters only go up and land in the Energy dashboard.

## Read a water, gas or power meter with an ESP32-CAM

Put an ESP32-CAM (or any camera) above the meter — the app's own guide sets one up with
VisionState's ESPHome firmware, or use any camera's snapshot URL — and draw a box around the
digits — a camera that cannot hang straight sees the meter turned or at an angle: put the box's corners on it, and it is read upright. VisionState reads the rolling wheels of a
mechanical water or gas meter — down to the litre with the small pointer dials many water meters
have — and the digits of an LCD or LED power meter, checks every value
before it is published (a counter never goes down or jumps), and the total lands in the Energy
dashboard — with a rate (m³/h, kW) if you want one. A gas meter's test dial or a water meter's
sweep hand can be its own sensor too: how fast it turns is the flow right now, and whether gas or
water runs. For a dark meter cabinet it switches a light
on for each reading (or the ESP32-CAM's own flash); a battery camera can trigger a check when it
has a new picture.

<p align="center">
  <img src="docs/promo/reading.png" alt="A reading sensor reading the wheels of a real water meter" width="900"><br>
  <em>The rolling wheels of a real water meter, read right even while a wheel is half way between two digits.</em>
</p>

## Highlights

- 🧠 **100 % local on any CPU** — Intel, AMD, Raspberry Pi 4/5. No cloud, no GPU, no subscription, no telemetry.
- 🏠 **Native Home Assistant** — a sidebar app; every sensor is a normal device through MQTT discovery.
- 🎥 **Any camera** — every `camera.*` entity (an ESP32-CAM with ESPHome, Reolink, Frigate …), or an RTSP / HTTP snapshot URL; for sound, a camera's RTSP stream or an ESP32 microphone.
- 🎯 **Watch only what matters** — draw a region around the door or the driveway; the rest is ignored.
- ⚡ **Checks when something happens** — on motion, a door contact or a change in the image, and can switch on a light for a camera in the dark.
- 🔁 **Gets better as you use it** — unsure frames go to a review queue, wrong boxes are fixed with a tap, and suspicious labels are flagged.

## In Home Assistant

<p align="center">
  <img src="docs/promo/ha-states.png" alt="A garage door state sensor as a Home Assistant device" width="340">
  <img src="docs/promo/ha-objects.png" alt="The driveway object sensor as a Home Assistant device, with Tom and our car" width="340">
</p>

- **State sensor** — the state with its confidence, the last frame, a button to check now and a switch to pause it.
- **Object sensor** — an on/off sensor and a count for every object, person and own label.
- **Sound sensor** — an on/off sensor for every sound it listens for (a smoke alarm as a *smoke* sensor), on while it is heard.

Use them like any other sensor — for example, tell me when the garage door has been open for
10 minutes:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.garage_door
    to: open
    for: "00:10:00"
actions:
  - action: notify.notify
    data:
      message: Garage door open!
```

## Install

**Requirements:** Home Assistant OS or Supervised (2025.10 or newer), the **Mosquitto broker** app
with the **MQTT** integration, and a camera (for sound: a camera with a microphone, or a microphone of its own).

1. Click **Add repository** above — or add `https://github.com/oleost/VisionState` under
   **Settings → Apps → App store → ⋮ → Repositories**.
2. Install **VisionState**, start it and open it from the sidebar.
3. **New sensor** → pick a camera, choose what to watch and draw a region around it. The wizard
   tests it on a fresh frame right away.

New features come to a separate **beta** app first: add `https://github.com/oleost/VisionState#beta`
instead. Run only one of the two at a time (they publish the same sensors); move everything with
**Settings → Backup**, or single sensors with **Export** and **Import**.

Home Assistant Container or Core, or another machine with more CPU: VisionState also runs in Docker
with [`compose.yaml`](compose.yaml) and a Home Assistant token — *Running it on a machine of its own* in
[`visionstate/DOCS.md`](visionstate/DOCS.md).

The user guide — every entity, triggers, faces, readings, review — is on the app's
*Documentation* tab ([`visionstate/DOCS.md`](visionstate/DOCS.md)).

## How it works

```
camera
 ▼  your region
 ▼  pretrained model (ONNX, CPU)
 ▼  small per-sensor model
 ▼  debounce
 ▼  MQTT
Home Assistant
```

- **States:** [DINOv2](https://github.com/facebookresearch/dinov2) turns the region into a feature
  vector; a tiny classifier per sensor, trained on *your* examples, picks the state.
- **Objects:** [D-FINE](https://github.com/Peterande/D-FINE) finds the COCO objects; boxes you
  corrected or gave an own label teach it your camera.
- **Plates:** a text finder and reader ([PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)'s,
  or two models made for plates) read the plate of each vehicle, matched with your cars' plates.
- **Faces:** [YuNet](https://github.com/opencv/opencv_zoo) finds a face on each person, and only a
  clear one is compared ([SFace](https://github.com/opencv/opencv_zoo), or
  [AuraFace](https://huggingface.co/fal/AuraFace-v1) on a fast PC) with the faces you named.
- **Readings:** [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) reads digits; mechanical
  counters use a small wheel reader made for VisionState ([`tools/wheelreader`](tools/wheelreader)),
  read together with the meter's pointer dials; a turning dial's needle is read without a model.
  Every value is checked before it is published.
- **Sounds:** [CED-Tiny](https://huggingface.co/mispeech/ced-tiny) listens to what is loud enough and
  tells which sound it is; your own sounds are learned from its embedding of your clips
  ([`tools/soundmodel`](tools/soundmodel)).

## Privacy & security

- Nothing leaves your machine; there is no telemetry.
- Only reachable through Home Assistant Ingress (a Home Assistant login).
- Camera passwords are hidden in logs and removed from exports; a backup holds them only if you
  tick it.
- Face recognition is off until you turn it on for a camera; faces are kept in the app's own
  storage and exported only if you tick it (a backup holds them unless you untick it).
- Licence plates are off until you turn them on for a camera; a plate that is not one of your cars
  is forgotten at once unless you choose to report unknown plates.
- A sound sensor hears what kind of sound it is, never what is said: there is no speech
  recognition. Clips are off until you turn them on, and the seconds in which someone talks are
  silenced before a clip is kept.

## Contributing

Pull requests go to the `beta` branch. [`CLAUDE.md`](CLAUDE.md) is the contributor guide (run it
locally against a fake camera, checks, UI tests on desktop and phones) and
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) maps the code. Issues and ideas:
[GitHub Issues](https://github.com/oleost/VisionState/issues). Security: [`SECURITY.md`](SECURITY.md).

## Licence

[Apache-2.0](LICENSE). Bundled models: DINOv2 (Meta), D-FINE, PaddleOCR PP-OCRv6 and the
VisionState wheel reader, all Apache-2.0. Face models, downloaded only when a camera recognises
faces: YuNet (MIT), SFace or AuraFace (Apache-2.0). The sound model, downloaded when the first sound
sensor is made: CED-Tiny (Apache-2.0, trained on AudioSet). The plate model, downloaded when a camera
first reads plates: PP-OCRv6 small (Apache-2.0), or one of two models made for plates whose weights
state no licence, offered only after you accept that. The screenshots use CC0 and public-domain
images.

VisionState is free and open source, built and maintained in my spare time. If it is useful to you,
please consider supporting the development costs: [GitHub Sponsors](https://github.com/sponsors/oleost) · [Buy me a coffee](https://buymeacoffee.com/o1ep) · [Patreon](https://www.patreon.com/AirBound) ❤️
