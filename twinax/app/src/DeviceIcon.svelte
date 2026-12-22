<script>
  // A device's picture in a list, a tile or a heading: the same drawing as on the lab, or the picture its icon names.
  import { GLYPHS, BOX, glyphOf } from "./lib/glyphs.js";
  import { iconUrl, iconFallback } from "./lib/devicons.js";
  // src: a picture that stands for the drawing (a 3D model); net: a network, drawn quieter
  let { name = "", size = 24, src = "", net = false } = $props();
  const kind = $derived(src ? null : glyphOf(name));
</script>

{#if kind}<svg class="dev-ic" class:net class:small={size < 34} style="width:{size / 16}rem;height:{size / 16}rem" viewBox="0 0 {BOX} {BOX}" aria-hidden="true">{@html GLYPHS[kind]}</svg>
{:else}<img class="dev-ic" class:blueprint={!src && !/\/uploaded\//.test(iconUrl(name))} src={src || iconUrl(name)} alt="" style="width:{size / 16}rem;height:{size / 16}rem" onerror={(e) => iconFallback(e, name)} />{/if}

<style>
  .dev-ic { flex: none; display: block; object-fit: contain; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; color: var(--device); }
  .small { stroke-width: 2.6; } .net { color: var(--muted); }
</style>
