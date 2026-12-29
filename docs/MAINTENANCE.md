# Keeping VisionState healthy

What watches by itself, what the weekly report says and what to do about it, and what to look at by
hand in the same round. Releases themselves: [`RELEASING.md`](RELEASING.md).

## What watches by itself

| When | What | Where |
|---|---|---|
| Every push | Tests, both images, the network check, known vulnerabilities (they block a stable release) | `.github/workflows/ci.yml` |
| Mondays | The firmware compiled with the oldest ESPHome we accept and the newest | `.github/workflows/esphome.yml` |
| Tuesdays | The maintenance report: a comment on the issue *Weekly maintenance report*, which GitHub emails | `.github/workflows/maintenance.yml`, `scripts/maintenance_report.py` |
| Monthly | Dependabot's pull requests against `beta` | `.github/dependabot.yml` |

The report reads only public data and this repository, nothing from anybody's installation. It is
public, like the repository. Numbers of issues stand as code in it, so that it leaves no "mentioned"
line in other people's threads every week. To see one now, without posting:
`GITHUB_TOKEN=$(gh auth token) python scripts/maintenance_report.py` (the image scan runs only in the
workflow).

## The report's items

**Action needed** is the list to finish. When it is done, answer the comment with what was done and what
is left open, and why that is no risk.

| Item | What to do |
|---|---|
| A finding in the stable image | Judge it first: does VisionState use that part, and can anything from outside reach it (a camera's picture or stream, an uploaded file or backup, MQTT, the API)? If it can: fix it and release now. If not: the next release. Debian packages are fixed by building a new image, so by any release. |
| A finding in the UI's packages | The same; the fix goes in `visionstate/frontend/package-lock.json`. |
| A dependency pull request | Read the release notes of what changes, telemetry included (`CLAUDE.md`, *Principles*); merge when CI is green, and let it ride in a beta before stable. Never lift a hold (`.github/dependabot.yml`) without its reason being gone. |
| A new Home Assistant month | Update the test VM and check that the sensors, Ingress, discovery, lights and Home Assistant cameras work. |
| A Home Assistant beta | Read its breaking changes for MQTT, camera and WebRTC, Ingress and the Supervisor; fix before its release day. |
| The firmware no longer compiles | New users cannot install it: find out whether it is ours or upstream's. Upstream's: `KNOWN_ESPHOME_FAILURES` in the script, with the reason. |
| A model file does not answer | Users who choose that model cannot download it. Look again a day later; if it is gone, publish the same file (same SHA-256, licence permitting) somewhere we control. |
| CI failed | Find the cause; never call it flaky and run it again until green. |

## Look at in the same round

The report cannot see these:

- **Conversations** (the report lists them): is it a bug, a question or a thank-you? Several people with
  the same problem go first. Read the whole thread before answering.
- **The issues of what we stand on**, when something new is out: ONNX Runtime, PyAV, aiortc, D-FINE,
  Home Assistant's camera and MQTT integrations.
- **A running installation**, when the maintainer says yes to looking: warnings in the log, memory and
  disk since last time, sensors that are unavailable or ask for review more than before.
- **Monthly:** are the holds still needed (`.github/dependabot.yml`, `--ignore-vuln` in
  `.github/workflows/ci.yml`, `KNOWN_ESPHOME_FAILURES`)? Does `beta` hold fixes that stable users wait
  for? Does a backup from an older version still restore on the test VM?
- **Every three months:** one area of the code read critically for bugs, and the plans in `docs/`
  against what is built.
