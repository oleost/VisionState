<script lang="ts">
  // What the picture of a reading sensor edits (the wizard and Settings): its region, and a counter read
  // by a wheel reader's pointer dials or a gauge sensor's gauge (its circle and scale).
  type Editing = 'counter' | 'dials' | 'gauge';
  let { editing = $bindable(), dials, gauge = false }: { editing: Editing; dials: number; gauge?: boolean } = $props();
</script>

<div class="row wrap switch" role="group" aria-label="What the picture edits">
  <span class="small muted">Edit:</span>
  <button type="button" class="btn sm" class:primary={editing === 'counter'} aria-pressed={editing === 'counter'} onclick={() => (editing = 'counter')} data-testid="edit-region">
    {gauge ? 'Region' : 'Counter'}
  </button>
  {#if gauge}
    <button type="button" class="btn sm" class:primary={editing === 'gauge'} aria-pressed={editing === 'gauge'} onclick={() => (editing = 'gauge')} data-testid="edit-gauge">
      Gauge
    </button>
  {:else}
    <button type="button" class="btn sm" class:primary={editing === 'dials'} aria-pressed={editing === 'dials'} onclick={() => (editing = 'dials')} data-testid="edit-dials">
      Dials{dials ? ` (${dials})` : ''}
    </button>
  {/if}
  {#if editing === 'counter' && gauge}
    <span class="xsmall faint">Then place the gauge and set its scale under <em>Gauge</em>.</span>
  {:else if editing === 'counter' && !dials}
    <span class="xsmall faint">Has the meter pointer dials (×0.1, ×0.01 …)? Add them under <em>Dials</em>.</span>
  {/if}
</div>

<style>
  .switch {
    gap: 8px;
  }
</style>
