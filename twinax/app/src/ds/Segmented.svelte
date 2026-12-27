<script>
  // A small choice of two to four options shown side by side. options: [{ value, label, n }] (n: how many, said smaller)
  import { nextIndex } from "./logic.js";
  let { value = $bindable(), options = [], label = "", attr = "", onchange } = $props();
  let root = $state(null);
  // an onchange that ends in false was refused: the choice goes back (Duet C-508)
  async function pick(v) { const was = value; value = v; if ((await onchange?.(v)) === false && value === v) value = was; }
  function key(e, i) {
    const j = nextIndex(e.key, i, options.length); if (j === i) return;
    e.preventDefault(); pick(options[j].value); root?.querySelectorAll("button")[j]?.focus();
  }
</script>
<div class="ds-seg" role="radiogroup" aria-label={label} bind:this={root}>
  {#each options as o, i}
    <button type="button" role="radio" aria-checked={value === o.value} tabindex={value === o.value || (i === 0 && !options.some((x) => x.value === value)) ? 0 : -1}
      {...(attr ? { [attr]: o.value } : {})} onclick={() => pick(o.value)} onkeydown={(e) => key(e, i)}>{o.label}{#if o.n != null}<small>{o.n}</small>{/if}</button>
  {/each}
</div>
