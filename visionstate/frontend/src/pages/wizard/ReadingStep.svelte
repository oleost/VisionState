<script lang="ts">
  // Wizard, "Detect" step of a reading sensor: what is read (display, digits, unit…), a test on a
  // fresh frame whose region can be fine-tuned right there, and its entity in Home Assistant.
  import { onMount, untrack } from 'svelte';
  import { api } from '../../lib/api';
  import CounterDialsSwitch from '../../lib/components/CounterDialsSwitch.svelte';
  import DialsEditor from '../../lib/components/DialsEditor.svelte';
  import DigitCells from '../../lib/components/DigitCells.svelte';
  import GaugeEditor from '../../lib/components/GaugeEditor.svelte';
  import ReadingEditor from '../../lib/components/ReadingEditor.svelte';
  import RegionButtons from '../../lib/components/RegionButtons.svelte';
  import RoiEditor from '../../lib/components/RoiEditor.svelte';
  import StraightenSwitch from '../../lib/components/StraightenSwitch.svelte';
  import { pct } from '../../lib/format';
  import { digitsSeen, extraDigits, readingUnit } from '../../lib/reading';
  import { toPoints, toRectangle } from '../../lib/roi';
  import type { ReadPreview, ReadingSettings, Roi } from '../../lib/types';
  import HaPreview from './HaPreview.svelte';
  import TestCard from './TestCard.svelte';

  let {
    sourceType,
    source,
    entity,
    roi = $bindable(),
    reading = $bindable(),
    frame,
  }: { sourceType: string; source: string; entity: string; roi: Roi | null; reading: ReadingSettings; frame: string | null } = $props();

  // The frame, what the reader saw, and what it read.
  let result = $state<ReadPreview | null>(null);
  let error = $state('');
  let busy = $state(false);
  // A counter read by a wheel reader can also have pointer dials, and a gauge its circle and scale: the
  // picture edits the region or those.
  let editing = $state<'counter' | 'dials' | 'gauge'>('counter');
  const canDial = $derived(reading.display === 'counter' && reading.counter_reader === 'wheels');
  const digitsRead = $derived(reading.digits + extraDigits(reading));
  const dial = $derived(reading.display === 'dial');
  const gauge = $derived(reading.display === 'gauge');

  /** Read a fresh frame with the current region and settings (also called when the light is on).
   * Only the last read asked for is shown; a choice made while a read was under way (the first
   * one too, before the retest below starts) is read again when it comes back. */
  let asked = 0;
  const choices = () => JSON.stringify([roi, reading]);
  export async function test() {
    const n = ++asked;
    const sent = choices();
    busy = true;
    error = '';
    try {
      const read = await api.previewRead(sourceType, source, roi, reading);
      if (n === asked) result = read;
    } catch (err) {
      if (n === asked) error = (err as Error).message;
    }
    if (n !== asked) return; // a newer read is under way
    busy = false;
    if (untrack(choices) !== sent) test();
  }

  onMount(() => {
    test();
  });

  // A straightened region has four corners: a polygon of more becomes its bounding box.
  $effect(() => {
    if (reading.straighten && roi && toPoints(roi).length > 4) roi = toRectangle(roi);
  });

  // Read again when the region or the settings change (the frame is editable), so what is shown
  // always matches the current choices.
  let retestTimer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const snapshot = JSON.stringify([roi, reading]);
    // The result is read untracked: the test updates it and must not re-trigger this.
    if (!untrack(() => result)) return;
    clearTimeout(retestTimer);
    retestTimer = setTimeout(() => snapshot && test(), 500);
    return () => clearTimeout(retestTimer);
  });
</script>

<div class="col" style="gap:var(--space-3)">
  <h3>What are you reading?</h3>
  <ReadingEditor bind:value={reading} seen={result?.text} {sourceType} {source} {roi} />
</div>
<TestCard {busy} onretest={test}>
  {#snippet status()}
    <!-- While re-testing, the last result stays so the page does not jump. -->
    {#if busy && !result}
      <span class="muted">Reading… the first time loads the reader, which takes a moment.</span>
    {:else if error}
      <span class="danger-text">{error}</span>
    {:else if dial && result?.needle != null}
      The needle points at <strong class="mono">{result.needle.toFixed(1)}</strong> · {pct(result.score)} sure
      <span class="muted">— the flow comes once it has turned for a while.</span>
    {:else if dial && result}
      <span class="muted">No needle found. Draw the region round the whole dial in the image below.</span>
    {:else if gauge && result?.off_scale}
      <span class="danger-text">The needle points outside the scale.</span>
      <span class="muted">Tap the gauge's marks under <em>Gauge</em>.</span>
    {:else if gauge && result && result.gauge_needle == null}
      <span class="muted">No needle found. Put the gauge's circle on its needle's pivot under <em>Gauge</em>.</span>
    {:else if gauge && result && !result.value}
      <span class="muted">No value. Check the gauge's marks under <em>Gauge</em>.</span>
    {:else if result?.wrong_digit_count}
      <span class="danger-text">
        Read <span class="mono">“{result.text || '—'}”</span> — {digitsSeen(result.text)} digits, not {digitsRead}.
      </span>
      <span class="muted">Make the box cover exactly the {reading.digits} wheels, or change the number of digits.</span>
    {:else if result?.value}
      Read <span class="mono">“{result.text}”</span> →
      <strong class="mono">{result.value} {readingUnit(reading)}</strong> · {pct(result.score)} sure
    {:else if result}
      <span class="muted">No number found. Drag a tight box around the digits in the image below.</span>
    {/if}
    {#if busy && result}<span class="faint"> (reading…)</span>{/if}
  {/snippet}
  {#if result && (canDial || gauge)}
    <div class="edit-switch">
      <CounterDialsSwitch bind:editing dials={reading.dials.length} {gauge} />
    </div>
  {/if}
  <div class="read-images" class:wide={gauge && editing === 'gauge' && result}>
      {#if canDial && editing === 'dials' && result}
        <DialsEditor preview={result} bind:dials={reading.dials} decimals={reading.decimals} />
      {:else if gauge && editing === 'gauge' && result}
        <GaugeEditor preview={result} bind:gauge={reading.gauge} />
      {:else}
      <div class="col" style="gap:6px">
        <!-- The first step's frame until the test has one: the first test loads the reader, and may fail. -->
        <RoiEditor src={result?.image ?? frame} bind:roi editable quad={reading.straighten}>
          {#snippet overlay()}
            {#if reading.display === 'counter'}
              <DigitCells {roi} digits={reading.digits} whole={reading.counter_reader === 'wheels'} wheelBoxes={reading.wheel_boxes} straightened={reading.straighten} />
            {/if}
          {/snippet}
        </RoiEditor>
        <StraightenSwitch bind:checked={reading.straighten} display={reading.display} />
        <div class="row wrap" style="gap:8px"><RegionButtons bind:roi quad={reading.straighten} /></div>
        <span class="xsmall faint">
          {#if dial}
            Draw a square round the whole dial, its circle touching the sides{reading.straighten
              ? ' — with four corners when the camera sees it at an angle, the edge marked Top at its top'
              : ''}; see on the right the needle as it was found.
          {:else if gauge}
            Draw a square round the whole gauge{reading.straighten
              ? ' — with four corners when the camera sees it at an angle, the edge marked Top at its top'
              : ''}; then place its circle and set its scale under <em>Gauge</em>.
          {:else if reading.straighten}
            Put the corners on the corners of the {reading.display === 'counter' ? 'wheels' : 'digits'}; see on the right
            how the reader sees it, upright.
          {:else if reading.display === 'counter'}
            Drag a box from the first wheel to the last, so each field holds one wheel. A little room above and below is
            fine — it is read again right away.
          {:else}
            Drag a tight box around the digits only — it is read again right away.
          {/if}
        </span>
      </div>
      {/if}
      {#if result && !(gauge && editing === 'gauge')}
      <div class="col" style="gap:6px">
        <span class="xsmall faint">What the reader sees{dial || gauge
            ? ' — the dial, with the needle that was found drawn on it'
            : reading.display === 'counter'
              ? reading.counter_reader === 'wheels'
                ? ` — one field per wheel${reading.dials.length ? ', then the dials' : ''}`
                : ' — the wheels without their dividers'
              : ''}</span>
        <img class="seen" src={result.read_image} alt="The region as the reader saw it" />
      </div>
      {/if}
  </div>
</TestCard>
<HaPreview>
  <span class="mono">sensor.{entity}</span>
  {#if dial}<span class="mono">binary_sensor.{entity}_running</span>{/if}
  <span class="mono xsmall muted">
    {reading.mode === 'counter' ? 'state_class: total_increasing' : 'state_class: measurement'}{readingUnit(reading)
      ? ` · unit: ${readingUnit(reading)}`
      : ''}
  </span>
</HaPreview>

<style>
  .danger-text {
    color: var(--c-danger);
  }
  .edit-switch {
    padding: 0 16px 12px;
  }
  .read-images.wide {
    grid-template-columns: minmax(0, 1fr);
  }
  .read-images {
    display: grid;
    grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
    gap: var(--space-3);
    padding: 0 16px 16px;
    align-items: start;
  }
  .seen {
    max-width: 100%;
    border-radius: var(--radius-sm);
    border: 1px solid var(--c-border);
  }
  @media (max-width: 600px) {
    .read-images {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
