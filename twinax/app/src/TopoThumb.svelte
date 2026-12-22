<script>
  import { iconUrl, iconFallback } from "./lib/devicons.js";
  import { GLYPHS, BOX, glyphOf } from "./lib/glyphs.js";
  // The mini topology picture used by the lab cards (landing page and catalogue): device icons and wires drawn from a
  // lab's `thumb` ({nodes, nets, ids, links}). Children are drawn on top (chips, buttons); `running` lights it up.
  let { thumb = null, running = 0, empty = "empty lab", children } = $props();

  function layout(t) {
    if (!t) return null;
    const pts = t.nodes.map((n) => [n[0] + 30, n[1] + 22]);
    const nets = Object.values(t.nets).map((w) => [w[0] + 20, w[1] + 20]);
    const all = [...pts, ...nets];
    if (!all.length) return null;
    const xs = all.map((p) => p[0]), ys = all.map((p) => p[1]);
    const x0 = Math.min(...xs), y0 = Math.min(...ys), w = Math.max(60, Math.max(...xs) - x0), h = Math.max(40, Math.max(...ys) - y0);
    const k = Math.min(250 / w, 104 / h, 1.4);
    const px = (p) => [25 + (p[0] - x0) * k + (250 - w * k) / 2, 18 + (p[1] - y0) * k + (104 - h * k) / 2];
    const at = (id) => { if (String(id).startsWith("w")) return t.nets[id] ? px([t.nets[id][0] + 20, t.nets[id][1] + 20]) : null; const i = t.ids.indexOf(String(id)); return i >= 0 ? px(pts[i]) : null; };
    return { nodes: t.nodes.map((n, i) => ({ p: px(pts[i]), icon: n[2] })), nets: nets.map(px), lines: t.links.map(([a, b]) => [at(a), at(b)]).filter(([a, b]) => a && b), size: Math.max(t.nodes.length <= 24 ? 16 : t.nodes.length <= 60 ? 11 : 7, Math.min(24, 50 * k)) };
  }
  const t = $derived(layout(thumb));
  // Drawn when it comes near the screen: a page of hundreds of labs builds only the pictures someone can see (F60).
  let seen = $state(typeof IntersectionObserver === "undefined");
  function near(el) {
    if (seen) return;
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { seen = true; io.disconnect(); } }, { rootMargin: "300px" });
    io.observe(el);
    return { destroy: () => io.disconnect() };
  }
</script>

<div class="art" use:near>
  {#if t && seen}
    <svg viewBox="0 0 300 140" width="100%" height="100%">
      {#each t.lines as [a, b]}<line x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} class="wire"></line>{/each}
      {#each t.nets as p}<circle cx={p[0]} cy={p[1]} r="5" class="hub"></circle>{/each}
      {#each t.nodes as n}{@const g = glyphOf(n.icon)}
        {#if g}<g transform="translate({n.p[0] - t.size / 2} {n.p[1] - t.size / 2}) scale({t.size / BOX})" class="glyph">{@html GLYPHS[g]}</g>
        {:else}<image class:blueprint={!iconUrl(n.icon).includes("/uploaded/")} href={iconUrl(n.icon)} onerror={(e) => iconFallback(e, n.icon)} x={n.p[0] - t.size * .58} y={n.p[1] - t.size * .58} width={t.size * 1.16} height={t.size * 1.16}></image>{/if}{/each}
    </svg>
  {:else if !t}<span class="empty">{empty}</span>{/if}
  {@render children?.()}
</div>

<style>
  /* a calm plan of the lab on the canvas colour: no glow, no moving packets (a list of labs is read, not watched) */
  .art { position: relative; aspect-ratio: 300 / 140; background: var(--canvas); display: grid; place-items: center; overflow: hidden; }
  .art::before { content: ""; position: absolute; inset: 0; background-image: radial-gradient(circle, var(--grid) 1px, transparent 1.3px); background-size: 16px 16px; opacity: .7; }
  .art svg { position: relative; }
  .wire { stroke: var(--link); stroke-width: 1.6; }
  .hub { fill: var(--link); } .glyph { fill: none; color: var(--device); stroke: currentColor; stroke-width: 2.6; stroke-linecap: round; stroke-linejoin: round; }
  .empty { position: relative; color: var(--muted); font-size: var(--fs-sm); }
</style>
