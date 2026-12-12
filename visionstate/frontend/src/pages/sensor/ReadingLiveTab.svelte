<script lang="ts">
  // Reading sensors: the published value, the last read and exactly what the reader saw.
  import { api } from '../../lib/api';
  import { app, toastError } from '../../lib/app.svelte';
  import EntitiesCard from '../../lib/components/EntitiesCard.svelte';
  import AnalysedFrame from '../../lib/components/AnalysedFrame.svelte';
  import Icon from '../../lib/components/Icon.svelte';
  import { ago, pct } from '../../lib/format';
  import { READING_MODE_INFO, TRIGGER_SOURCES } from '../../lib/ui';
  import { CAMERA_CHANGED_REASON, readingRunning, readingText, readingUnit, rejectReason } from '../../lib/reading';
  import { href, paths } from '../../lib/router.svelte';
  import type { Sensor } from '../../lib/types';

  let { sensor, onchange }: { sensor: Sensor; onchange: () => void } = $props();

  let checking = $state(false);
  const reading = $derived(sensor.reading!);
  const last = $derived(reading.last);
  const dial = $derived(reading.display === 'dial');
  // A counter that reads with an older wheel reader than new counters get is offered the newer one.
  const newerWheels = $derived.by(() => {
    const latest = app.config?.reading_defaults.wheel_reader;
    if (reading.display !== 'counter' || reading.counter_reader !== 'wheels' || !latest) return null;
    if (!reading.wheel_reader || reading.wheel_reader === latest) return null;
    return app.config?.wheel_readers.find((w) => w.id === latest) ?? null;
  });

  async function readNow() {
    checking = true;
    try {
      await api.classify(sensor.id);
      setTimeout(onchange, 800);
    } catch (err) {
      toastError(err);
    } finally {
      setTimeout(() => (checking = false), 800);
    }
  }
</script>

<div class="layout">
  <div class="col main">
    <section class="card frame">
      <AnalysedFrame {sensor} />
      <div class="row wrap bar">
        <span class="small">
          {#if sensor.live.error}
            <span class="danger-text">{sensor.live.error}</span>
          {:else if !last}
            <span class="muted">Waiting for the first reading…</span>
          {:else if last.reason === CAMERA_CHANGED_REASON}
            Not read: the camera's picture changed size <span class="faint"> · {ago(last.at)}</span>
          {:else if dial}
            {#if last.text}The needle points at <span class="mono">{last.text}</span> · {pct(last.score)} sure{:else}No needle found{/if}
            <span class="faint"> · {ago(last.at)}</span>
          {:else}
            Read <span class="mono">“{last.text || '—'}”</span> · {pct(last.score)} sure
            <span class="faint"> · {ago(last.at)}</span>
          {/if}
        </span>
        <span class="spacer"></span>
        <button class="btn sm" disabled={checking || !sensor.enabled} onclick={readNow}>
          <Icon name="refresh" size={14} />
          {checking ? 'Reading…' : 'Read now'}
        </button>
      </div>
    </section>

    {#if reading.display === 'counter' && reading.counter_reader === 'ocr'}
      <div class="notice small" data-testid="try-wheel-reader">
        <span
          >New: the <strong>wheel reader</strong> reads how far each wheel has turned, so a wheel between two digits is
          read right. Try it under <a href={href(paths.sensorSettings(sensor.id, 'detect'))}>Settings → Region and reading → Read with</a>.</span
        >
      </div>
    {:else if newerWheels}
      <div class="notice small" data-testid="try-newer-wheel-reader">
        <span
          >New: <strong>{newerWheels.name}</strong>. {newerWheels.description} Try it under
          <a href={href(paths.sensorSettings(sensor.id, 'detect'))}>Settings → Region and reading → Read with</a>.</span
        >
      </div>
    {/if}

    {#if reading.has_image && last}
      <section class="card pad col">
        <div class="card-title"><h3>What the reader sees</h3><span class="xsmall faint">the region after display processing</span></div>
        <img class="seen" src={api.readingImageUrl(sensor.id, last.at)} alt="The region as the number reader saw it" />
        <p class="xsmall muted">
          {#if dial}
            The dial with the needle that was found drawn on it. If it points elsewhere than the needle, draw the region
            round the whole dial under Settings → Region and reading, or check which way it turns.
          {:else if reading.display === 'counter'}
            One wheel per field{reading.counter_reader === 'wheels' ? '' : ', without the dividers between them'}{reading
              .dials?.length
              ? ', then each pointer dial with the needle that was found drawn on it'
              : ''}. If a
            digit is cut off or sits in two fields, adjust the region or the number of digits under Settings → Region and reading.
          {:else}
            If digits are cut off or faint segments show up here, draw the region tighter around the number or pick the
            display type under Settings → Region and reading.
          {/if}
        </p>
      </section>
    {/if}
  </div>

  <aside class="col">
    <section class="card pad col value-card">
      <span class="eyebrow">{READING_MODE_INFO[reading.mode].title}</span>
      <span class="value mono">{readingText(sensor)}</span>
      {#if last?.reason === CAMERA_CHANGED_REASON}
        <span class="chip warn">Not read: the camera's picture changed size</span>
        <span class="xsmall muted">The value above stays.</span>
      {:else if last?.reason}
        <span class="chip warn">Last reading rejected: {rejectReason(last.reason, reading.display)}</span>
        <span class="xsmall muted"
          >{dial ? `Needle at ${last.text || '—'}` : `Read “${last.text || '—'}”`}{last.value ? ` (${last.value} ${readingUnit(reading)})` : ''}; the
          value above stays.</span
        >
      {:else if last?.settling}
        <span class="chip info">Last wheel turning</span>
        <span class="xsmall muted">Read “{last.text || '—'}”, one step below; the value above stays until the counter gets there.</span>
      {:else if last && dial}
        <span class="chip {readingRunning(reading.value) ? 'info' : 'ok'}">{readingRunning(reading.value) ? 'Running' : 'Standing still'}</span>
      {:else if last}
        <span class="chip ok">Last reading accepted</span>
      {/if}
      <div class="trigger">
        {#if sensor.live.in_burst}<span class="chip info">Reading every {sensor.live.burst_interval_s ?? sensor.triggers.burst_interval_s} s</span>{/if}
        {#if sensor.live.last_trigger}
          <span class="xsmall muted">
            {TRIGGER_SOURCES[sensor.live.last_trigger.source] ?? 'Triggered'} {ago(sensor.live.last_trigger.at)}:
            <span class="mono">{sensor.live.last_trigger.detail}</span>
          </span>
        {:else}
          <span class="xsmall faint">
            {sensor.triggers.regular ? `Reads every ${sensor.interval_s} s.` : 'Only reads when triggered.'}
            <a href={href(paths.sensorSettings(sensor.id, 'checks'))}>Change when it reads</a>.
          </span>
        {/if}
      </div>
    </section>

    {#if reading.items?.length}
      <section class="card pad col items-card" data-testid="items-live">
        <div class="card-title"><h3>Also read here</h3></div>
        {#each reading.items as item (item.key)}
          {@const state = reading.item_states?.[item.key]}
          {@const at = state?.last?.at}
          <div class="item-row">
            {#if state?.has_image && at}
              <img class="item-seen" src={api.itemImageUrl(sensor.id, item.key, at)} alt="{item.name} as the reader saw it" />
            {/if}
            <div class="col item-text">
              <span class="small muted">{item.name || item.key}</span>
              <span class="mono item-value">{state?.value != null ? `${state.value} ${readingUnit(item)}`.trim() : '—'}</span>
              {#if state?.error || state?.last?.error}
                <span class="chip warn">{state.error || state.last?.error}</span>
              {:else if state?.last?.reason}
                <span class="chip warn">{rejectReason(state.last.reason, item.display)}</span>
              {:else if state?.last}
                <span class="xsmall faint">{pct(state.last.score)} sure · {ago(state.last.at)}</span>
              {:else}
                <span class="xsmall faint">Not read yet</span>
              {/if}
            </div>
          </div>
        {/each}
      </section>
    {/if}

    <EntitiesCard {sensor} />
  </aside>
</div>

<style>
  .layout {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 340px;
    gap: var(--space-6);
    align-items: start;
  }
  .main,
  aside {
    gap: var(--space-4);
  }
  .frame {
    overflow: hidden;
  }
  .bar {
    padding: 14px 18px;
    gap: var(--space-3);
  }
  .seen {
    max-width: 100%;
    max-height: 140px;
    align-self: flex-start;
    border-radius: var(--radius-sm);
    border: 1px solid var(--c-border);
  }
  .value-card {
    gap: var(--space-2);
    align-items: flex-start;
  }
  .eyebrow {
    font-size: var(--fs-xs);
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--c-faint);
  }
  .value {
    font-size: 34px;
    font-weight: 600;
    line-height: 1.1;
    overflow-wrap: anywhere;
  }
  .trigger {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 6px;
    margin-top: var(--space-2);
    padding-top: var(--space-3);
    border-top: 1px solid var(--c-border);
    align-self: stretch;
  }
  .danger-text {
    color: var(--c-danger);
  }
  .items-card {
    gap: var(--space-3);
  }
  .item-row {
    display: flex;
    gap: var(--space-3);
    align-items: center;
  }
  .item-seen {
    width: 64px;
    height: 64px;
    object-fit: contain;
    border-radius: var(--radius-sm);
    border: 1px solid var(--c-border);
    flex: none;
  }
  .item-text {
    gap: 2px;
    min-width: 0;
    align-items: flex-start;
  }
  .item-value {
    font-size: var(--fs-lg);
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  @media (max-width: 1000px) {
    .layout {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
