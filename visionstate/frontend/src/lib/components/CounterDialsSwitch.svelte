<script lang="ts">
  // What the picture of a reading sensor edits (the wizard and Settings): its region; a counter read by a
  // wheel reader's pointer dials; and its own gauge and further items (gauges, displays) in the same picture.
  type Editing = 'counter' | 'dials' | 'items';
  let {
    editing = $bindable(),
    dials,
    canDial,
    items,
    gauge = false,
    counter = false,
  }: { editing: Editing; dials: number; canDial: boolean; items: number; gauge?: boolean; counter?: boolean } = $props();
</script>

<div class="row wrap switch" role="group" aria-label="What the picture edits">
  <span class="small muted">Edit:</span>
  <button type="button" class="btn sm" class:primary={editing === 'counter'} aria-pressed={editing === 'counter'} onclick={() => (editing = 'counter')} data-testid="edit-region">
    {counter ? 'Counter' : 'Region'}
  </button>
  {#if canDial}
    <button type="button" class="btn sm" class:primary={editing === 'dials'} aria-pressed={editing === 'dials'} onclick={() => (editing = 'dials')} data-testid="edit-dials">
      Dials{dials ? ` (${dials})` : ''}
    </button>
  {/if}
  <button type="button" class="btn sm" class:primary={editing === 'items'} aria-pressed={editing === 'items'} onclick={() => (editing = 'items')} data-testid="edit-items">
    {gauge ? 'Gauge' : 'Gauges'} &amp; items{items ? ` (${items})` : ''}
  </button>
  {#if editing === 'counter' && canDial && !dials}
    <span class="xsmall faint">Has the meter pointer dials (×0.1, ×0.01 …)? Add them under <em>Dials</em>.</span>
  {:else if editing === 'counter' && gauge}
    <span class="xsmall faint">Then place the gauge and set its scale under <em>Gauge &amp; items</em>.</span>
  {/if}
</div>

<style>
  .switch {
    gap: 8px;
  }
</style>
