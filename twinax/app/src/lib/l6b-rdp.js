// A guest's own remote desktop in the page. The RDP client is IronRDP's web client (MIT or Apache-2.0), two files this
// server serves from /static/vendor like the terminal's, never a CDN, loaded the first time a remote desktop is opened.
// It reaches the guest through this server's gateway only (gconsole.py, mode=rdp).
const VENDOR = "/static/vendor";
let loading = null;

// The client, ready: its <iron-remote-desktop> element is registered and its module (Backend) is returned.
export function loadRdp(load = (url) => import(/* @vite-ignore */ url)) {
  if (!loading) {
    loading = (async () => {
      await load(`${VENDOR}/iron-remote-desktop.js`);
      const mod = await load(`${VENDOR}/iron-remote-desktop-rdp.js`);
      await mod.init("ERROR");
      return mod;
    })().catch((e) => { loading = null; throw new Error("The remote desktop client could not be loaded from this server"); });
  }
  return loading;
}

// The client's element, put in the page -> what drives it (its "ready" event), or a sentence when it never starts.
// `attach()` puts `el` in the page; `env` is the page's own globals (given in tests).
export async function whenReady(el, attach, { wait = 15000, env = globalThis } = {}) {
  const restore = await quietClipboard(env);
  let timer = null;
  try {
    const ready = new Promise((ok, fail) => {
      el.addEventListener("ready", (ev) => ok(ev.detail.irgUserInteraction), { once: true });
      timer = setTimeout(() => fail(new Error("The remote desktop client did not start in this browser")), wait);
    });
    attach();
    return await ready;
  } finally {
    clearTimeout(timer);
    restore();
  }
}

// While it starts, the client finds out what the clipboard allows. A browser that cannot be ASKED about reading it
// (Firefox has no such permission to query) is tested by reading it, which there shows a Paste bubble and waits for the
// viewer: the client never became ready (found 2026-12-05: the session opened in Chromium only). For that start alone
// such a browser's clipboard reads as text-only, which is what the client would have concluded anyway.
async function quietClipboard(env) {
  const c = env.navigator?.clipboard;
  if (!env.isSecureContext || !c || typeof c.read !== "function") return () => {};
  try { await env.navigator.permissions.query({ name: "clipboard-read" }); return () => {}; } catch (e) { /* it cannot say */ }
  try {
    Object.defineProperty(c, "read", { value: undefined, configurable: true });
    return () => { delete c.read; };
  } catch (e) { return () => {}; }
}

// What went wrong, in words: the client says a kind (its IronErrorKind) and, for the gateway, a status. A guest that offers
// only RDP's old encryption is refused on purpose (TLS only): the sentence names the guest's setting (audit 12-13, C2-18)
const GUEST_TLS = "The guest's remote desktop needs TLS: set its security layer to SSL (TLS), or turn NLA on";
const KINDS = {
  1: "Wrong user name or password",
  2: "The guest refused this sign-in",
  3: "The guest denied access to this account",
  5: "This server's remote desktop gateway did not answer",
  6: GUEST_TLS,
};
export function rdpProblem(err) {
  let kind = null, status = null;
  try { kind = err?.kind?.(); status = err?.rdcleanpathDetails?.()?.httpStatusCode ?? null; } catch (e) { /* not the client's error */ }
  if (status === 426) return GUEST_TLS;                          // this server's gateway: the guest chose no TLS
  if (kind === 4) return status === 409 ? "The device's remote desktop does not answer yet" : "The device's remote desktop could not be reached";
  if (KINDS[kind]) return KINDS[kind];
  const said = err instanceof Error ? err.message : "";
  return said && said.length < 160 ? said : "The remote desktop session could not be opened";
}

// The desktop a session asks for: the pane's own size, even numbers, inside what every guest takes.
export function rdpSize(box) {
  const even = (v, lo, hi) => Math.max(lo, Math.min(hi, Math.floor((v || 0) / 2) * 2));
  return { width: even(box?.clientWidth, 800, 3840), height: even(box?.clientHeight, 600, 2160) };
}
