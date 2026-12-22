<script>
  // A list of commands shown as a menu (the lab's menus, the account's and every right-click menu).
  // Keyboard: arrows move, Enter runs, Esc closes. Disabled items say why on hover.
  import { onMount, untrack } from "svelte";
  import { ICONS } from "./lib/icons.js";
  import { i_check as Check } from "./lib/lucide.js";
  // beside: the edges { left, right } of what it is about: it opens next to it, never over it (owner 12-20)
  // plain: no box of its own (inside another drop-down); onWarm(c): a row was reached by
  // pointer or keyboard, so the popup it opens can load first and open filled (D1)
  let { items = [], ctx, target = undefined, x = 0, y = 0, beside = null, fixed = false, plain = false, onDone = () => {}, onWarm = () => {} } = $props();
  let active = $state(-1);
  let box = $state(null);
  const usable = (c) => c.enabled(ctx, target) === true;
  const shown = $derived(items.filter((c) => !c.visible || c.visible(ctx, target)));
  const rows = $derived(shown.map((c, i) => ({ c, sep: i > 0 && c.group !== shown[i - 1].group })));

  function run(c) {
    if (!usable(c)) return;
    const t = target, cx = ctx;                  // closing the menu clears its props: keep what the command needs
    onDone();
    c.run(cx, t);
  }
  function key(e) {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); onDone(); return; }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); e.stopPropagation();
      const n = shown.length, d = e.key === "ArrowDown" ? 1 : -1;
      for (let i = 1; i <= n; i++) { const j = (active + d * i + n) % n; if (usable(shown[j])) { active = j; onWarm(shown[j]); break; } }
    } else if (e.key === "Enter" && active >= 0) { e.preventDefault(); e.stopPropagation(); run(shown[active]); }
  }
  // Keep a right-click menu inside the window: re-measured whenever it opens somewhere new or its items change (the same
  // menu is reused when you right-click another device, so a one-time check on mount left it hanging off the bottom).
  // It starts hidden until measured, so it never flashes at the wrong place.
  let px = $state(untrack(() => x)), py = $state(untrack(() => y)), placed = $state(untrack(() => !fixed));   // first place; re-measured below
  // Between the top bar's and the status bar's real edges, read when it opens (F14: never over the top bar; the bar's height
  // changes with the UI size), with a maximum height: a long menu on a short window scrolls instead of flipping into the bar.
  let maxH = $state(null);
  function place() {
    if (!fixed || !box) return;
    const edge = (sel, side, dflt) => { const e = document.querySelector(sel); return e ? e.getBoundingClientRect()[side] : dflt; };
    const top = Math.max(4, edge("[data-twinax=topbar]", "bottom", 0) + 4), bottom = Math.min(innerHeight, edge("[data-pane=status]", "top", innerHeight)) - 4;
    maxH = Math.max(120, bottom - top);
    const r = { width: box.offsetWidth, height: Math.min(box.scrollHeight, maxH) };   // layout size: the open animation scales it to 96%
    px = !beside ? Math.max(4, Math.min(x, innerWidth - r.width - 4)) : beside.right + r.width + 8 <= innerWidth ? beside.right + 4 : Math.max(4, beside.left - r.width - 4);
    const want = y + r.height <= bottom ? y : beside ? bottom - r.height : y - r.height;   // no room below: upwards from the pointer, or only as far as it must beside a device
    py = Math.max(top, Math.min(want, bottom - r.height));                    // and never past either bar
    placed = true;
  }
  $effect(() => { x; y; items.length; target; requestAnimationFrame(place); });
  $effect(() => {                                                          // its size settles after icons render: place again
    if (!fixed || !box) return;
    const ro = new ResizeObserver(() => place());
    ro.observe(box);
    return () => ro.disconnect();
  });
  onMount(() => { if (!plain) box?.focus(); });
</script>

<div class="menu" class:fixed class:plain bind:this={box} style={fixed ? `left:${px}px;top:${py}px;visibility:${placed ? "visible" : "hidden"}${maxH ? `;max-height:${maxH}px` : ""}` : ""} role="menu" tabindex="-1" onkeydown={key} data-menu>
  {#each rows as { c, sep }, i (c.id)}
    {#if sep}<div class="sep"></div>{/if}
    {@const ok = usable(c)}
    {@const Icon = ICONS[c.iconFor?.(target) || c.icon]}
    <button class="item" class:on={i === active} role="menuitem" data-cmd={c.id} disabled={!ok}
            title={ok ? "" : c.enabled(ctx, target)} onmouseenter={() => { active = i; onWarm(c); }} onclick={() => run(c)}>
      <span class="ico {c.tone || ''}">{#if c.checked?.(ctx, target)}<Check size={16} strokeWidth={2.5} class="tick" />{:else if Icon}<Icon size={16} strokeWidth={2} />{/if}</span>
      <span class="label">{c.title?.(ctx, target) || c.label}</span>
      {#if c.keys}<span class="keys">{c.keys}</span>{/if}
    </button>
  {/each}
</div>

<style>
  .menu { min-width: 250px; background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-box); box-shadow: var(--shadow-2); padding: 6px; outline: none; z-index: 50; animation: twinax-pop var(--t-fast) var(--ease-out); transform-origin: top left; }
  .menu.plain { border: 0; box-shadow: none; border-radius: 0; animation: none; min-width: 0; }
  .menu.fixed { position: fixed; max-height: calc(100vh - 8px); overflow-y: auto; }
  .item { display: flex; align-items: center; gap: 10px; width: 100%; background: none; border: 0; padding: 6px 12px 6px 8px; border-radius: var(--r-box); cursor: pointer; text-align: left; color: var(--text); font-size: var(--fs-md); }
  .ico { width: 22px; display: grid; place-items: center; color: var(--muted); flex: none; }
  .ico.go { color: var(--ok-text); } .ico.stop, .ico.bad { color: var(--bad); } .ico.warn { color: var(--warn-text); }
  .ico :global(.tick) { color: var(--accent); }
  .item.on:not(:disabled) { background: var(--accent-soft); color: var(--accent-text); }
  .item:disabled { color: var(--disabled); cursor: not-allowed; }
  .item:disabled .ico { opacity: .45; }
  .label { flex: 1; white-space: nowrap; }
  .keys { color: var(--faint); font-size: var(--fs-xs); margin-left: 18px; }
  .sep { height: 1px; background: var(--border); margin: 4px 6px; }
</style>
