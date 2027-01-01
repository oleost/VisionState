<script lang="ts">
  // Boxes around detected objects, drawn over an image (place inside RoiEditor, which is the
  // positioned frame). Boxes are normalised to the whole frame. Labels never overlap: the most
  // certain object gets its label above the box, the next one inside the box if that is free,
  // and a label that fits nowhere is left out (the box stays). The labels are drawn over every box
  // (a box listed later never covers another one's label). Boxes filtered away by what the
  // sensor was taught are dashed and grey. With `onpick`, every box can be tapped. A face found in a
  // person box (a sensor that recognises faces) is drawn as a small rounded box inside it.
  import { pct } from '../format';
  import { boxName, objectColor } from '../objects';
  import type { Detection, OwnLabel } from '../types';

  let {
    detections,
    classes,
    own = [],
    labels = true,
    selected = null,
    onpick,
  }: {
    detections: Detection[];
    /** The sensor's classes and own labels, in order (they pick the colours). */
    classes: string[];
    own?: OwnLabel[];
    labels?: boolean;
    selected?: number | null;
    onpick?: (index: number) => void;
  } = $props();

  let width = $state(0);
  let height = $state(0);

  /** The layer's size in px, for placing the labels. Read in a task of its own, not in the
   * ResizeObserver's callback (as bind:clientWidth does): a state change there flushes every
   * update the page has waiting while the browser is still delivering size changes, and a card
   * that changes size with it (a status poll) made WebKit report "ResizeObserver loop completed
   * with undelivered notifications" on the dashboard. A timeout, not the next animation frame:
   * that one never comes in a hidden tab. Only with labels: the dashboard shows none, and its
   * observer still gave that report when several cards got their pictures at the same moment. */
  function measure(node: HTMLElement) {
    if (!labels) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const observer = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        width = node.clientWidth;
        height = node.clientHeight;
      });
    });
    observer.observe(node);
    return () => {
      clearTimeout(timer);
      observer.disconnect();
    };
  }

  const TAG_H = 17; // px, matches .tag (font-size xs + padding)
  const CHAR_W = 6.6; // px per character at font-size xs, a safe estimate

  type Rect = [number, number, number, number]; // x1, y1, x2, y2 in px
  const overlaps = (a: Rect, b: Rect) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];

  const tagText = (d: Detection) => (d.filtered ? `${boxName(d, own)} · filtered` : `${boxName(d, own)} ${pct(d.score)}`);

  /** Per detection: 'above', 'inside' or null (no label). */
  const placement = $derived.by(() => {
    const result: ('above' | 'inside' | null)[] = detections.map(() => null);
    if (!labels || !width || !height) return result;
    const placed: Rect[] = [];
    // Counted boxes first, then by certainty: a filtered box never takes a counted one's label place.
    const rank = (d: Detection) => (d.filtered ? -1 : 0) + d.score;
    const order = detections.map((_, i) => i).sort((a, b) => rank(detections[b]) - rank(detections[a]));
    for (const i of order) {
      const d = detections[i];
      const w = tagText(d).length * CHAR_W + 14;
      const x = d.box[0] * width;
      const top = d.box[1] * height;
      const above: Rect = [x, top - TAG_H, x + w, top];
      const inside: Rect = [x, top, x + w, top + TAG_H];
      if (top >= TAG_H && !placed.some((r) => overlaps(r, above))) {
        result[i] = 'above';
        placed.push(above);
      } else if (!placed.some((r) => overlaps(r, inside))) {
        result[i] = 'inside';
        placed.push(inside);
      }
    }
    return result;
  });
</script>

<div class="layer" {@attach measure}>
  {#each detections as d, i (i)}
    {@const color = d.filtered ? 'var(--c-unknown)' : objectColor(classes, d.label ?? d.key)}
    {@const left = `${d.box[0] * 100}%`}
    {@const top = `${d.box[1] * 100}%`}
    {@const w = `${(d.box[2] - d.box[0]) * 100}%`}
    {@const h = `${(d.box[3] - d.box[1]) * 100}%`}
    {#if onpick}
      <button
        type="button"
        class="box pickable"
        class:filtered={d.filtered}
        class:selected={selected === i}
        style:left
        style:top
        style:width={w}
        style:height={h}
        style:--c={color}
        aria-label="{tagText(d)}: correct it"
        onclick={() => onpick(i)}
      ></button>
    {:else}
      <div class="box" class:filtered={d.filtered} style:left style:top style:width={w} style:height={h} style:--c={color}></div>
    {/if}
  {/each}
  {#each detections as d, i (i)}
    {#if d.face?.box && !d.filtered}
      <div
        class="face"
        class:unusable={!!d.face.problem}
        style:left="{d.face.box[0] * 100}%"
        style:top="{d.face.box[1] * 100}%"
        style:width="{(d.face.box[2] - d.face.box[0]) * 100}%"
        style:height="{(d.face.box[3] - d.face.box[1]) * 100}%"
        style:--c={objectColor(classes, d.label ?? d.key)}
      ></div>
    {/if}
  {/each}
  {#each detections as d, i (i)}
    {#if placement[i]}
      {@const color = d.filtered ? 'var(--c-unknown)' : objectColor(classes, d.label ?? d.key)}
      {#if onpick}
        <!-- Tapping the label picks its box, as before; the box's button is the one a keyboard or screen reader uses. -->
        <button
          type="button"
          class="tag pickable"
          class:inside={placement[i] === 'inside'}
          style:left="{d.box[0] * 100}%"
          style:top="{d.box[1] * 100}%"
          style:--c={color}
          tabindex="-1"
          aria-hidden="true"
          onclick={() => onpick(i)}>{tagText(d)}</button
        >
      {:else}
        <span
          class="tag"
          class:inside={placement[i] === 'inside'}
          style:left="{d.box[0] * 100}%"
          style:top="{d.box[1] * 100}%"
          style:--c={color}>{tagText(d)}</span
        >
      {/if}
    {/if}
  {/each}
</div>

<style>
  .layer {
    position: absolute;
    inset: 0;
    pointer-events: none;
  }
  .box {
    position: absolute;
    padding: 0;
    margin: 0;
    background: transparent;
    border: 2px solid var(--c);
    border-radius: 3px;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.35);
    font: inherit;
  }
  .box.filtered {
    border-style: dashed;
  }
  .box.pickable {
    pointer-events: auto;
    cursor: pointer;
  }
  .box.pickable:hover,
  .box.selected {
    background: color-mix(in srgb, var(--c) 18%, transparent);
  }
  .box.selected {
    border-width: 3px;
  }
  /* At the box's top left corner: above it (over its top border), or inside it. */
  .tag {
    position: absolute;
    transform: translateY(calc(-100% + 2px));
    margin: 0;
    border: none;
    padding: 1px 6px;
    border-radius: 3px 3px 0 0;
    background: var(--c);
    color: #12151a;
    font-size: var(--fs-xs);
    font-weight: 600;
    line-height: 15px;
    font-family: inherit;
    white-space: nowrap;
  }
  .tag.pickable {
    pointer-events: auto;
    cursor: pointer;
  }
  .face {
    position: absolute;
    border: 2px solid var(--c);
    border-radius: 40%;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.35);
  }
  .face.unusable {
    border-style: dotted;
    opacity: 0.7;
  }
  .tag.inside {
    transform: none;
    border-radius: 3px 0 3px 0;
  }
</style>
