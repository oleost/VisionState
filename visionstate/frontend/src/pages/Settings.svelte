<script lang="ts">
  import { api } from '../lib/api';
  import { app, refreshStatus, toast, toastError, toastImported } from '../lib/app.svelte';
  import BackupCard from '../lib/components/BackupCard.svelte';
  import FaceLimitsEditor from '../lib/components/FaceLimitsEditor.svelte';
  import Icon from '../lib/components/Icon.svelte';
  import ModelCompare from '../lib/components/ModelCompare.svelte';
  import ReminderCard from '../lib/components/ReminderCard.svelte';
  import ReviewRulesEditor from '../lib/components/ReviewRulesEditor.svelte';
  import StorageCard from '../lib/components/StorageCard.svelte';
  import TeachLimitsEditor from '../lib/components/TeachLimitsEditor.svelte';
  import { bySize, mb, size } from '../lib/format';
  import { go, href, paths } from '../lib/router.svelte';
  import { SUPPORT_LINKS } from '../lib/ui';
  import type {
    FaceLimitsInfo,
    FaceOverrides,
    FaceStatus,
    ReviewRules,
    SettingsInfo,
    TeachLimitsInfo,
    TeachOverrides,
  } from '../lib/types';

  let info = $state<SettingsInfo | null>(null);
  let backbone = $state('');
  let detector = $state('');
  let reader = $state('');
  let faceModel = $state('');
  let plateModel = $state('');
  let plateAccepted = $state(false);
  let threads = $state(0);
  let saving = $state(false);
  let importInput: HTMLInputElement;
  let reviewRules = $state<ReviewRules | null>(null);
  let savingReview = $state(false);
  let teach = $state<TeachLimitsInfo | null>(null);
  let teachValues = $state<TeachOverrides>({});
  let savingTeach = $state(false);
  const setOnly = (v: TeachOverrides) => JSON.stringify(Object.entries(v).filter(([, x]) => x !== null && x !== undefined).sort());
  const teachChanged = $derived(teach !== null && setOnly(teachValues) !== setOnly(teach.values));
  let faceLimits = $state<FaceLimitsInfo | null>(null);
  let faceValues = $state<FaceOverrides>({});
  let savingFaces = $state(false);
  const facesChanged = $derived(faceLimits !== null && setOnly(faceValues) !== setOnly(faceLimits.values));

  function loadFaceLimits() {
    api
      .faceLimits()
      .then((f) => {
        faceLimits = f;
        faceValues = { ...f.values };
      })
      .catch(toastError);
  }
  loadFaceLimits();

  async function saveFaceLimits() {
    savingFaces = true;
    try {
      faceLimits = await api.saveFaceLimits(faceValues);
      faceValues = { ...faceLimits.values };
      toast('Face limits saved');
    } catch (err) {
      toastError(err);
    } finally {
      savingFaces = false;
    }
  }

  function loadTeach() {
    api
      .teachLimits()
      .then((t) => {
        teach = t;
        teachValues = { ...t.values };
      })
      .catch(toastError);
  }
  loadTeach();

  async function saveTeach() {
    savingTeach = true;
    try {
      teach = await api.saveTeachLimits(teachValues);
      teachValues = { ...teach.values };
      toast('Teaching limits saved');
    } catch (err) {
      toastError(err);
    } finally {
      savingTeach = false;
    }
  }

  api
    .reviewRules()
    .then((r) => (reviewRules = r))
    .catch(toastError);

  async function saveReview() {
    if (!reviewRules) return;
    savingReview = true;
    try {
      reviewRules = await api.saveReviewRules(reviewRules);
      toast('Review rules saved');
    } catch (err) {
      toastError(err);
    } finally {
      savingReview = false;
    }
  }

  api
    .settings()
    .then((s) => {
      info = s;
      backbone = s.backbone;
      detector = s.detector;
      reader = s.reader;
      faceModel = s.face_model;
      plateModel = s.plate_model;
      threads = s.inference_threads;
    })
    .catch(toastError);

  const selected = $derived(info?.backbones.find((b) => b.id === backbone));
  const selectedDetector = $derived(info?.detectors.find((d) => d.id === detector));
  const selectedReader = $derived(info?.readers.find((r) => r.id === reader));
  const wheelReader = $derived(info?.wheel_readers.find((r) => r.id === info?.wheel_reader));
  const selectedFace = $derived(info?.face_models.find((m) => m.id === faceModel));
  const selectedPlate = $derived(info?.plate_models.find((m) => m.id === plateModel));
  // A plate model whose weights state no licence is chosen only when the user accepts that.
  const plateNeedsAccept = $derived(!!selectedPlate && !selectedPlate.open && plateModel !== info?.plate_model);
  const retrains = $derived(info !== null && backbone !== info.backbone);
  const changed = $derived(
    info !== null &&
      (retrains ||
        detector !== info.detector ||
        reader !== info.reader ||
        faceModel !== info.face_model ||
        plateModel !== info.plate_model ||
        threads !== info.inference_threads),
  );
  // Up to one per CPU; a choice above that (made on a machine with more, restored here) stays shown.
  const threadChoices = $derived(
    info ? Array.from({ length: Math.max(info.threads_max, info.inference_threads) }, (_, i) => i + 1) : [],
  );

  async function save() {
    saving = true;
    try {
      const retrained = retrains;
      info = await api.saveSettings({
        backbone,
        detector,
        reader,
        face_model: faceModel,
        plate_model: plateModel,
        plate_model_accepted: plateAccepted,
        inference_threads: threads,
      });
      plateAccepted = false;
      toast(retrained ? 'AI model changed — state sensors are retraining' : 'AI models changed');
      refreshStatus();
      if (retrained) loadTeach(); // the defaults depend on the state model
      loadFaceLimits(); // and the face limits' on the face model
    } catch (err) {
      toastError(err);
    } finally {
      saving = false;
    }
  }

  async function importFile(e: Event) {
    const file = (e.currentTarget as HTMLInputElement).files?.[0];
    if (!file) return;
    try {
      const result = await api.importBundle(file);
      toastImported(result);
      go(result.faces_off || result.plates_off ? paths.sensorSettings(result.id, 'detect') : paths.sensor(result.id));
    } catch (err) {
      toastError(err);
    } finally {
      importInput.value = '';
    }
  }

  function faceStatus(f: FaceStatus): string {
    if (f.error) return f.error;
    if (f.progress) return `downloading… ${size(f.progress.done)} of ${size(f.progress.total)}`;
    if (f.embedding) return `learning the taught faces… ${f.embedding.done} of ${f.embedding.total}`;
    if (f.loaded) return info?.face_models.find((m) => m.id === f.model)?.name ?? f.model;
    if (f.loading) return 'loading…';
    return 'loaded when a sensor recognises faces';
  }

  const statusRows = $derived(
    app.status
      ? [
          { label: 'Version', value: app.status.version, ok: true },
          {
            label: 'MQTT',
            value: app.status.mqtt.connected ? `connected to ${app.status.mqtt.host}` : app.status.mqtt.error || 'not connected',
            ok: app.status.mqtt.connected,
          },
          { label: 'Home Assistant API', value: app.status.home_assistant ? 'available' : 'not configured', ok: app.status.home_assistant },
          {
            label: 'Trigger events',
            value: !app.status.ha_events.entities
              ? 'no trigger entities configured'
              : !app.status.ha_events.enabled
                ? 'Home Assistant API not available'
                : app.status.ha_events.connected
                ? `listening to ${app.status.ha_events.entities} entities`
                : app.status.ha_events.error || 'connecting…',
            ok: !app.status.ha_events.entities || app.status.ha_events.connected,
          },
          {
            label: 'State model',
            value: app.status.backbone_error || app.status.backbone_name || '—',
            ok: !app.status.backbone_error,
          },
          {
            label: 'Object detector',
            value: app.status.detector_error || app.status.detector_name || 'loaded when an object sensor exists',
            ok: !app.status.detector_error,
          },
          {
            label: 'Number reader',
            value: app.status.reader_error || app.status.reader_name || 'loaded when a display, or a counter read as text, is read',
            ok: !app.status.reader_error,
          },
          {
            label: 'Wheel reader',
            value: app.status.wheel_reader_error || app.status.wheel_reader_name || 'loaded when a mechanical counter is read',
            ok: !app.status.wheel_reader_error,
          },
          {
            label: 'Face model',
            value: faceStatus(app.status.faces),
            ok: !app.status.faces.error,
          },
        ]
      : [],
  );
</script>

<div class="page">
  <h1>Settings</h1>
  <div class="grid-2">
    <section class="card pad col">
      <h3>Status</h3>
      {#each statusRows as row (row.label)}
        <div class="row small">
          <span class="dot" style:background={row.ok ? 'var(--c-accent)' : 'var(--c-danger)'}></span>
          <span class="muted" style="width:150px">{row.label}</span>
          <span>{row.value}</span>
        </div>
      {/each}
    </section>

    <section class="card pad col" data-testid="speed-test-link">
      <h3>Speed test</h3>
      <p class="small muted">Measure AI models on this machine, with the camera or microphone of one of your sensors.</p>
      <a class="btn" style="align-self:flex-start" href={href(paths.speedTest())}>Open the speed test</a>
    </section>

    <section class="card pad col">
      <h3>AI model</h3>
      {#if info}
        <label class="field">
          State sensors (learned)
          <select class="input" bind:value={backbone}>
            {#each bySize(info.backbones) as b (b.id)}
              <option value={b.id}>{b.name}{b.installed ? '' : ` · download ${mb(b.size)}`}</option>
            {/each}
          </select>
          {#if selected}<span class="hint">{selected.description}</span>{/if}
        </label>
        <label class="field">
          Object sensors
          <select class="input" bind:value={detector}>
            {#each bySize(info.detectors) as d (d.id)}
              <option value={d.id}>{d.name}{d.installed ? '' : ` · download ${mb(d.size)}`}</option>
            {/each}
          </select>
          {#if selectedDetector}
            <span class="hint"
              >{selectedDetector.description} Pretrained on COCO ({selectedDetector.license}),
              <a href={selectedDetector.source} target="_blank" rel="noreferrer">source</a>.</span
            >
          {/if}
        </label>
        <label class="field">
          Faces (object sensors)
          <select class="input" bind:value={faceModel}>
            {#each bySize(info.face_models) as m (m.id)}
              <option value={m.id}>{m.name}{m.installed ? '' : ` · download ${mb(m.size)}`}</option>
            {/each}
          </select>
          {#if selectedFace}
            <span class="hint"
              >{selectedFace.description} {selectedFace.license}, <a href={selectedFace.source} target="_blank" rel="noreferrer">source</a>;
              {selectedFace.data} Faces are found with {selectedFace.detector.name} ({selectedFace.detector.license},
              <a href={selectedFace.detector.source} target="_blank" rel="noreferrer">source</a>). Downloaded when a sensor turns
              face recognition on; changing it compares every taught face again (the people are kept).</span
            >
          {/if}
        </label>
        <label class="field">
          Licence plates (object sensors)
          <select class="input" bind:value={plateModel} onchange={() => (plateAccepted = false)}>
            {#each info.plate_models as m (m.id)}
              <option value={m.id}>{m.name}{m.installed ? '' : ` · download ${mb(m.size)}`}</option>
            {/each}
          </select>
          {#if selectedPlate}
            <span class="hint"
              >{selectedPlate.description} {selectedPlate.license},
              <a href={selectedPlate.source} target="_blank" rel="noreferrer">source</a>; {selectedPlate.data} Downloaded when a
              sensor turns plate reading on.</span
            >
          {/if}
        </label>
        {#if plateNeedsAccept}
          <label class="check accept" data-testid="plate-accept">
            <input type="checkbox" bind:checked={plateAccepted} />
            <span class="small">
              Its makers state no licence for these model files, nor which plates they were trained on. I want to use it
              anyway.
            </span>
          </label>
        {/if}
        <label class="field">
          Reading sensors: displays
          <select class="input" bind:value={reader}>
            {#each bySize(info.readers) as r (r.id)}
              <option value={r.id}>{r.name}{r.installed ? '' : ` · download ${mb(r.size)}`}</option>
            {/each}
          </select>
          {#if selectedReader}
            <span class="hint"
              >{selectedReader.description} PaddleOCR ({selectedReader.license}),
              <a href={selectedReader.source} target="_blank" rel="noreferrer">source</a>. Also reads mechanical counters set to
              <em>Read with → Text reader</em>.</span
            >
          {/if}
        </label>
        {#if wheelReader}
          <div class="field" data-testid="wheel-reader">
            Reading sensors: mechanical counters
            <span class="model">{wheelReader.name} · included</span>
            <span class="hint"
              >{wheelReader.description} {wheelReader.license},
              <a href={wheelReader.source} target="_blank" rel="noreferrer">source</a>. New counters read with it
              (<em>Read with</em> under a counter's Settings → Region and reading).</span
            >
          </div>
        {/if}
        <label class="field" data-testid="inference-threads">
          Threads per AI model
          <select class="input" bind:value={threads}>
            <option value={0}>Automatic{info.threads_auto ? ` (${info.threads_auto})` : ''}</option>
            {#each threadChoices as n (n)}
              <option value={n}>{n}</option>
            {/each}
          </select>
          <span class="hint"
            >How many CPU cores each check may use. Automatic: one per core. On a virtual machine or NAS that shares its
            CPU, fewer can be faster; the speed test shows it.</span
          >
        </label>
        <div class="row">
          <button class="btn primary" disabled={!changed || saving || (plateNeedsAccept && !plateAccepted)} onclick={save}>
            {saving ? 'Switching (may download)…' : 'Apply'}
          </button>
          <span class="xsmall faint">A new state model retrains every state sensor from its stored images. Object and reading sensors need no training.</span>
        </div>
        <ModelCompare {info} ondeleted={(next) => (info = next)} />
      {/if}
    </section>

    <section class="card pad col">
      <h3>Review queue</h3>
      <p class="small muted">Which frames are collected for review. Each sensor can override these under its own Settings.</p>
      {#if reviewRules}
        <ReviewRulesEditor bind:value={reviewRules} />
        <button class="btn primary" style="align-self:flex-start" disabled={savingReview} onclick={saveReview}>
          {savingReview ? 'Saving…' : 'Save review rules'}
        </button>
      {/if}
    </section>

    <section class="card pad col" data-testid="teach-limits">
      <h3>Teaching object sensors</h3>
      <p class="small muted">
        How closely a box must resemble the boxes you taught an object sensor. Each sensor can override these under its own
        Settings → Objects.
      </p>
      {#if teach}
        <TeachLimitsEditor
          bind:value={teachValues}
          inherited={teach.defaults}
          inheritedFrom={`the default of ${info?.backbones.find((b) => b.id === teach?.backbone)?.name ?? 'the state model'}`}
        />
        <p class="xsmall faint">
          The state model also compares the taught boxes, so the defaults follow it. Values you set yourself stay when you
          switch the state model; check them afterwards.
        </p>
        <button class="btn primary" style="align-self:flex-start" disabled={!teachChanged || savingTeach} onclick={saveTeach}>
          {savingTeach ? 'Saving…' : 'Save teaching limits'}
        </button>
      {/if}
    </section>

    <section class="card pad col" data-testid="face-limits">
      <h3>Recognising faces</h3>
      <p class="small muted">
        For object sensors that recognise faces. Each sensor can override these under its own Settings → Objects (Faces).
      </p>
      {#if faceLimits}
        <FaceLimitsEditor
          bind:value={faceValues}
          inherited={faceLimits.defaults}
          inheritedFrom={`the default of ${info?.face_models.find((m) => m.id === faceLimits?.model)?.name ?? 'the face model'}`}
        />
        <p class="xsmall faint">
          The similarities' defaults follow the face model. Values you set yourself stay when you switch it; check them
          afterwards.
        </p>
        <button class="btn primary" style="align-self:flex-start" disabled={!facesChanged || savingFaces} onclick={saveFaceLimits}>
          {savingFaces ? 'Saving…' : 'Save face limits'}
        </button>
      {/if}
    </section>

    <ReminderCard />

    <StorageCard />

    <BackupCard />

    <section class="card pad col">
      <h3>Import a sensor</h3>
      <p class="small muted">Import a .zip exported from VisionState (Sensor → Export). It is added as a new sensor.</p>
      <input bind:this={importInput} type="file" accept=".zip" class="sr-only" id="settings-import" onchange={importFile} />
      <label class="btn" for="settings-import" style="align-self:flex-start"><Icon name="upload" /> Choose file</label>
    </section>

    {#if info}
      <section class="card pad col">
        <h3>App options</h3>
        <p class="small muted">Set these on the app's Configuration tab in Home Assistant.</p>
        {#each Object.entries(info.options) as [key, value] (key)}
          <div class="row small"><span class="mono muted" style="width:220px">{key}</span><span>{value}</span></div>
        {/each}
      </section>
    {/if}

    <section class="card pad col" data-testid="support">
      <h3>Support VisionState</h3>
      <p class="small muted">
        VisionState is free and open source, built and maintained in my spare time. If it is useful to you, please
        consider supporting the development costs.
      </p>
      <div class="row wrap">
        {#each SUPPORT_LINKS as link (link.href)}
          <a class="btn" href={link.href} target="_blank" rel="noopener noreferrer">{link.label}</a>
        {/each}
      </div>
    </section>
  </div>
</div>

<style>
  .model {
    font: 400 var(--fs-lg) var(--font-body);
    color: var(--c-text);
  }
</style>
