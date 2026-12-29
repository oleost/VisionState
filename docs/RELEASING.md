# Releasing

Branches, channels, versions and the release steps. How to work on the code is in
[`CLAUDE.md`](../CLAUDE.md).

## Channels and branches

| | Stable | Beta |
|---|---|---|
| Branch | `main` (branch-protected; changes only by promoting a tested beta) | `beta` (every change lands here first, directly or by a PR to `beta`) |
| Home Assistant repository | `https://github.com/oleost/VisionState` | `https://github.com/oleost/VisionState#beta` |
| App name | VisionState | VisionState (beta) |
| Version | `X.Y.Z` | `X.Y.ZbN` |
| Images | `ghcr.io/oleost/visionstate-{amd64,aarch64}:X.Y.Z` (+`latest`) | `…:X.Y.ZbN` (+`beta`) |
| Media folder | `/media/visionstate` | `/media/visionstate_beta` |
| GitHub release | latest | pre-release |

- **Changes go to `beta`.** The maintainer commits and pushes straight to `beta` (after the local
  checks): config.yaml keeps its version, so Home Assistant users get nothing new until the next
  tag, and a PR would only run CI twice. Contributors and Dependabot open a PR against `beta`. Edit
  `visionstate/DOCS.md` together with the feature it describes: the app's Documentation tab may
  show it from the repository before the feature is released.
- **Never commit to `main` directly.** Documentation-only changes (Markdown, images, issue
  templates) may go to `main` through a PR without a beta; merge `main` back into `beta` afterwards.
- `scripts/channel.py` is the only way to change the name, version and channel fields in
  `visionstate/config.yaml`.
- Home Assistant pulls prebuilt images (`image:` in config.yaml), so a version must never reach a
  branch before its images exist. CI refuses tags that do not match config.yaml and branches that
  carry the wrong channel.
- The slug (`visionstate`), the MQTT discovery prefix and node id (`homeassistant` / `visionstate`)
  and every `unique_id` never change: entity IDs in Home Assistant hang on them.

## What CI does

On every push to `main`/`beta`, every PR and every tag (`.github/workflows/ci.yml`): backend
(ruff, pyright, pytest with coverage ≥ 88 % — the docs check included —, the app options check
`scripts/check_options.py`, `pip-audit`), frontend (`svelte-check`, build, `npm audit`), e2e on
desktop, Android and iPhone (WebKit), then both images built on native runners and tested: a smoke
test against a real MQTT broker (start, discovery, the memory peak with all three models under
`MEMORY_LIMIT`, a clean `docker stop`), `scripts/network_watch.sh` (with a sensor of each kind at
work, any DNS question or connection beyond the broker and the camera fails it: nothing phones
home), `scripts/cpu_probe.py` under an emulated old CPU (amd64
`kvm64`, aarch64 `cortex-a53`) and `scripts/upgrade_test.sh` (from the last stable release and
back). The audits only warn on betas and block stable releases. Only a version tag publishes the
images; a beta tag then also creates the pre-release from the changelog entry and fast-forwards
`beta`.

If a tag's CI fails before the images are pushed, nothing was published. A beta: fix it and release the
next `bN`; the failed tag stays, without a release. A stable version: delete the tag
(`git push origin :refs/tags/vX.Y.Z`, `git tag -d …`), fix, and tag the same version again. When unsure, run CI first on a temporary
branch with a draft PR against `beta` and close it afterwards.

## Beta release

On `beta`, 10 to 35 minutes, unattended after the tag.

0. **The maintainer says "go" first.** Run the local checks (backend, frontend, e2e, hands-on in a
   browser; see `CLAUDE.md`), start a local instance for the maintainer to try (fake camera +
   backend with seeded sensors), give the URL of the changed screens, sum up what was done and show
   the release notes (the new `CHANGELOG.md` entry). Commit, version and tag only after an explicit
   "go".
1. `python scripts/channel.py beta X.Y.ZbN`, add a `## X.Y.ZbN` entry to `visionstate/CHANGELOG.md`
   (it becomes the release notes, below the support line at the top of the changelog:
   `scripts/release_notes.py`), commit. Do **not** push `beta`.
2. `git tag vX.Y.ZbN && git push origin vX.Y.ZbN` (**tag only**); `gh run watch` follows it.
3. `git fetch origin && git status` — local `beta` should equal `origin/beta`. If the release
   changed a file under `.github/workflows/`, CI may not push the branch: run `git push origin beta`
   yourself once the images exist (the registry answers 200 for
   `https://ghcr.io/v2/oleost/visionstate-<arch>/manifests/X.Y.ZbN` with an anonymous pull token).
   A tagline for the release title is optional: `gh release edit vX.Y.ZbN --title "X.Y.ZbN — …"`.

## Before promoting a beta to stable

There is no separate release candidate: the beta being promoted is checked as it is. Go through
all of it and tell the maintainer what was checked and what was found.

1. **CI on that beta is green**, including what only blocks stable releases (the audits).
2. **On the test Home Assistant** (a Home Assistant OS VM with the beta app installed):
   - update the beta app to the beta being promoted; the standing test sensors (one of each kind)
     keep working, their entities keep their IDs, the log has no warnings or errors;
   - restart Home Assistant, reboot the host and restart the MQTT broker: the app and its entities
     come back by themselves;
   - make a backup of the app and restore it: the sensors are back, with their training images;
   - **backup round trip** (Settings → Backup): first give the standing test sensors what the
     release adds (a new setting, a new kind of data, a person…), so that the backup has to carry
     it. Download a full backup from the beta app (camera passwords ticked), restore it into a
     freshly installed app (a local app with its data and media folder emptied first) and back into
     the beta app. Compare both sides: every sensor with all its settings, its training images and
     what it was taught, people and their faces, the app's settings and limits, downloaded models,
     history, and the Home Assistant entities with their IDs. Anything that does not come back
     blocks the release;
   - **soak** with the sensors checking, while the release builds, until CI is done (for an hour when
     memory still grows or the log is not clean), judged before the merge to `main`: the app's memory (Supervisor app stats) and its
     data on disk level off instead of growing, the log stays quiet;
   - open the app in Home Assistant at desktop width and on a phone (Ingress);
   - prepare the **update from the last stable release**: the stable app is installed there too. It
     shares MQTT topics and unique IDs with the beta app, so never run both: stop the beta app,
     start the stable one, and give it one sensor of each kind (exports of the standing test sensors,
     `scripts/seed_demo.py --app <slug> --sound <a camera's RTSP stream with sound>`, or a backup of
     the beta app once the stable release can restore one).
3. **What changed since the last stable release**: new or upgraded dependencies have a licence that
   fits Apache-2.0 (`git diff vX.Y.Z -- visionstate/backend/requirements.txt
   visionstate/frontend/package.json`); `homeassistant:` in config.yaml still names the oldest Home
   Assistant that works; the docs describe what is being released (the roadmap in `SCOPE.md` and
   the status in `WHEEL_READER_PLAN.md` included), and the README screenshots show today's app
   (`docs/promo/`, how to take them in `CLAUDE.md`).

## Promote to stable

Only when the maintainer says the beta is tested, after the checks above.

1. `git switch -c promote/X.Y.Z beta`; `python scripts/channel.py stable X.Y.Z`; in the changelog,
   merge the `X.Y.ZbN` entries into one `## X.Y.Z` entry, with the support line (the changelog's
   preamble) first in it: Home Assistant's update dialog shows only the entries; commit.
2. `git merge origin/main`; if `visionstate/config.yaml` conflicts, re-run
   `python scripts/channel.py stable X.Y.Z`; commit.
3. `git tag vX.Y.Z && git push origin vX.Y.Z` (tag only); wait for the images.
4. Push the branch, open a PR to `main`, wait for CI, merge it. Right away, update the stable app on
   the test Home Assistant (reload the store): its sensors keep working, their entities keep their
   IDs, the log has no warnings or errors. Only then `python scripts/release_notes.py X.Y.Z > notes.md && gh release create vX.Y.Z --latest
   --notes-file notes.md` (the support line on top, like every beta's); stop the
   stable app (only that one; the beta app is started when it is needed).
5. Merge `main` back into `beta`, keeping beta's config: `git switch beta && git merge main`, then
   `python scripts/channel.py beta <last beta version>` and commit (a beta version whose images
   exist); the next beta release sets the next version.

## The ESPHome firmware

`esphome/` is released on its own, with its own versions (not the app's). Devices fetch the
packages and the component from GitHub by the ref in their file, the firmware's **line**
`esphome-vN`: it is moved to each new version of that line, so a device gets it at its next
*Install* with nothing changed in its file (`esphome/README.md`, *Updating the firmware*). Each
version also gets a tag `esphome-vN.M.P` that is never moved or deleted (to stay on one, or go back).
A change that would break the files devices have (a substitution renamed or removed, a package
gone) starts the next line, `esphome-v(N+1)`; v1 then stays where it is.

- CI (`.github/workflows/esphome.yml`) compiles every configuration in `esphome/tests` with the
  oldest ESPHome the packages accept and the newest: on a change under `esphome/`, on an
  `esphome-v*` tag, and weekly (a new ESPHome that breaks the component is seen before users
  compile it).
- The guide writes the line `settings.ESPHOME["ref"]` into a device's file, and the examples name the
  same. The version is `project: version:` in `esphome/packages/common.yaml` and
  `settings.ESPHOME["firmware_version"]` (`tests/test_esphome.py` keeps them the same); a device of
  ours that reports an older one is told on its sound sensor's Live tab to install again.
- A new version, in the same app beta (after the ESPHome CI on that commit is green): bump both
  versions, tag `esphome-vN.M.P` on the commit `beta` holds, and move the line to it
  (`git tag -f esphome-vN <commit> && git push -f origin esphome-vN`). The line is the one tag that is
  ever moved.

## Dependencies and platforms

- Dependabot opens one grouped PR per ecosystem monthly, against `beta`. What else is watched, and the
  weekly report: [`MAINTENANCE.md`](MAINTENANCE.md).
- Python is **3.14** everywhere (Dockerfile image, CI `setup-python`, ruff `target-version`, the
  local `.venv`). Upgrade all of them together; Dependabot ignores Python image upgrades for that
  reason.
- **Old CPUs and virtual machines must keep working** (x86-64-v1, e.g. Proxmox `kvm64`; ARMv8.0,
  e.g. Raspberry Pi 3/4 and Home Assistant Yellow with CM4). NumPy is pinned below 2.4 because newer
  wheels need x86-64-v2 (found through issue #29; Dependabot ignores them). When `cpu_probe.py`
  fails after a dependency update, that update needs a newer CPU — keep the old version.
