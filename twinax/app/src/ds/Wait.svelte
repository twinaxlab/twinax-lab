<script>
  // What stands where content is coming the first time it is asked for (row 15): quiet bars of its size, never a sentence.
  let { rows = 5 } = $props();
</script>
<div class="ds-wait" aria-busy="true" aria-label="Loading" role="status">{#each Array(rows) as _, i (i)}<i></i>{/each}</div>
