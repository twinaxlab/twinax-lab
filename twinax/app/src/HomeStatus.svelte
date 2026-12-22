<script>
  // The Labs page's one status line (design 2026-12-19, row 13): machines online, then the load, then the way to Machines. The cards, the
  // per-kind counts and the platform facts live on Machines and in Server status; nothing here repeats them.
  // Real data only: a dash until the first answer; when a refresh fails the last values stay, marked with their time (F74).
  import { count } from "./lib/format.js";
  import { i_refresh_cw as RefreshCw, i_triangle_exclamation_point as Warn } from "./lib/lucide.js";

  // Home asks for the status on its one timer (F38: one timer, one request per address) and passes the answer down:
  // s = the last answer (null until the first), at = when it came, err = why the last ask failed, retry = ask now.
  let { role = "", onManage = () => {}, onUpdates = () => {}, s = null, at = null, err = "", retry = () => {} } = $props();

  const num = (v) => (typeof v === "number" && isFinite(v) ? v : null);
  const pct = (u, t) => (num(u) != null && num(t) ? Math.round(Math.max(0, Math.min(100, (100 * u) / t))) : null);
  const show = (p) => (p == null ? "–" : `${p} %`);
  const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  const admin = $derived(role === "admin");
  // the machines a person may use: the rest of the cluster is the administrator's (row 58)
  const machines = $derived(s?.cluster?.machines?.filter((m) => admin || m.counted) || null);
  const online = $derived(machines ? machines.filter((m) => m.answers ?? m.counted).length : 0);
  const loads = $derived([["CPU", num(s?.cpu_pct) == null ? null : Math.round(Math.max(0, Math.min(100, s.cpu_pct)))],
    ["Memory", pct(s?.mem_used_mb, s?.mem_total_mb)], ["Disk", pct(s?.disk_used_gb, s?.disk_total_gb)]]);
</script>

<div class="line" data-home-status role="group" aria-label="Server status">
  {#if machines}<span class="m"><i class="dot" class:ok={online === machines.length} class:warn={online < machines.length}></i>{online} of {count(machines.length, "machine")} online</span>{/if}
  {#each loads as [k, p] (k)}<span class="l" title={k}>{k} <b>{show(p)}</b></span>{/each}
  {#if err}<span class="stale" role="status"><Warn size={16} />{s && at ? `Not answering since ${clock(at)}` : "Not answering"}<button class="ds-btn quiet s" onclick={retry}><RefreshCw size={16} />Retry</button></span>{/if}
  <!-- a newer release the daily look found (an admin turned it on: owner 12-20); nothing installs until he chooses -->
  {#if admin && s?.release}<button class="ds-btn quiet s news" data-release-news onclick={onUpdates}>twinax lab {s.release} is out</button>{/if}
  {#if admin}<button class="lnk" onclick={onManage}>Machines</button>{/if}
</div>

<style>
  .line { display: flex; align-items: center; justify-content: flex-end; gap: var(--sp-4); min-width: 0; white-space: nowrap; color: var(--muted); font-size: var(--fs-md); }
  .m { display: inline-flex; align-items: center; gap: var(--sp-2); color: var(--text); }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--border-strong); } .dot.ok { background: var(--ok); } .dot.warn { background: var(--warn); }
  .l b { color: var(--text); font-weight: var(--fw-medium); font-variant-numeric: tabular-nums; }
  .stale { display: inline-flex; align-items: center; gap: var(--sp-2); color: var(--warn-text); }
  .stale .ds-btn { --ctl-h-s: 26px; }
  .lnk { border: 0; padding: 0; background: none; color: var(--accent-text); font: inherit; text-decoration: underline; text-underline-offset: 2px; cursor: pointer; }
  .lnk:hover { color: var(--text); }
  .news { --ctl-h-s: 26px; color: var(--accent-text); font-weight: var(--fw-medium); }
  /* a narrow list keeps the machines and the way on; the three loads follow when there is room */
  @container labs (width < 52rem) { .l { display: none; } }
</style>
