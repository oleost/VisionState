<script lang="ts">
  import { api } from '../api';
  import type { ReadingSettings, Roi, WheelBox } from '../types';

  let {
    sourceType, source, roi, reading, wheel, crop,
  }: { sourceType: string; source: string; roi: Roi | null; reading: Omit<ReadingSettings, 'items'>; wheel: number; crop: WheelBox } = $props();

  let region = $state<Awaited<ReturnType<typeof api.previewReadingRegion>> | null>(null);
  let error = $state('');
  let refresh = $state(0);
  const [left, top, right, bottom] = $derived(crop);
  const boxes = $derived(Array.from({ length: reading.digits }, (_, i): WheelBox =>
    reading.wheel_boxes?.[i] ?? [i / reading.digits, 0, (i + 1) / reading.digits, 1],
  ));

  // Only the source and main region affect the camera image. Editing a wheel just moves its
  // overlay and changes the viewBox of the enlarged crop of that same image.
  $effect(() => {
    const request = new AbortController();
    const settings = { sourceType, source, roi: $state.snapshot(roi), straighten: reading.straighten };
    void refresh;
    region = null;
    error = '';
    const timer = setTimeout(async () => {
      try {
        const next = await api.previewReadingRegion(settings.sourceType, settings.source, settings.roi,
          settings.straighten, request.signal);
        if (!request.signal.aborted) region = next;
      } catch (err) {
        if (!request.signal.aborted) error = (err as Error).message;
      }
    }, 250);
    return () => {
      clearTimeout(timer);
      request.abort();
    };
  });
</script>

<div class="col preview" data-testid="wheel-crop-preview">
  <div class="row wrap preview-heading">
    <strong class="small">Reading region</strong>
    <button class="btn sm" type="button" onclick={() => refresh++} disabled={!region && !error}>Refresh image</button>
  </div>
  {#if region}
    {@const cropWidth = (right - left) * region.width}
    {@const cropHeight = (bottom - top) * region.height}
    {@const aspect = cropWidth / cropHeight}
    <div class="region">
      <img src={region.image} alt="Meter reading region" />
      <svg viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
        {#each boxes as [l, t, r, b], i (i)}
          {#if i !== wheel}<rect class="wheel" x={l} y={t} width={r - l} height={b - t} />{/if}
        {/each}
        <rect class="selected-shadow" x={left} y={top} width={right - left} height={bottom - top} />
        <rect class="selected" data-testid="selected-wheel-box" x={left} y={top} width={right - left} height={bottom - top} />
      </svg>
    </div>
    <figure>
      <figcaption class="small">Wheel {wheel + 1} crop</figcaption>
      <svg
        role="img"
        aria-label="Enlarged crop of wheel {wheel + 1}"
        preserveAspectRatio="none"
        viewBox="{left * region.width} {top * region.height} {cropWidth} {cropHeight}"
        style:--aspect={aspect}
      >
        <image href={region.image} width={region.width} height={region.height} />
      </svg>
    </figure>
  {:else}
    <p class="small" role="status">{error || 'Loading the reading region…'}</p>
  {/if}
</div>

<style>
  .preview,
  figure {
    gap: var(--space-2);
  }
  .preview-heading {
    justify-content: space-between;
    gap: var(--space-2);
  }
  .region {
    position: relative;
    width: fit-content;
    max-width: 100%;
    background: var(--c-surface);
  }
  .region img {
    display: block;
    max-width: 100%;
    max-height: 15rem;
  }
  .region svg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    overflow: visible;
    pointer-events: none;
  }
  rect {
    fill: none;
    vector-effect: non-scaling-stroke;
  }
  .wheel {
    stroke: var(--c-text-2);
    stroke-dasharray: 3 3;
  }
  .selected-shadow {
    stroke: var(--c-bg);
    stroke-width: 4px;
  }
  .selected {
    stroke: var(--c-accent);
    stroke-width: 2px;
  }
  figure {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    margin: 0;
  }
  figure svg {
    display: block;
    width: min(100%, 16rem, calc(8rem * var(--aspect)));
    aspect-ratio: var(--aspect);
    border-radius: var(--radius-sm);
  }
</style>
