// Copy text for the user. The clipboard needs a secure page: on plain http (and when the browser refuses) the text in
// `el` is selected for Ctrl+C instead. -> true only when it really reached the clipboard, so the caller never says
// "Copied" for a selection (Duet C:32).
export const SELECTED = "Selected: press Ctrl+C to copy it (this page cannot reach the clipboard over http).";

export async function copyText(text, el, env = globalThis) {
  try {
    await env.navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    if (el && env.document) {
      const r = env.document.createRange(); r.selectNodeContents(el);
      const s = env.getSelection(); s.removeAllRanges(); s.addRange(r);
    }
    return false;
  }
}

// The same without an element to select (a terminal's own selection): on plain http the old copy command still works.
export async function copyPlain(text, env = globalThis) {
  try { await env.navigator.clipboard.writeText(text); return true; } catch (e) { /* plain http, or refused */ }
  const t = env.document.createElement("textarea");
  t.value = text; t.style.position = "fixed"; t.style.opacity = "0";
  env.document.body.appendChild(t); t.select();
  let ok = false;
  try { ok = env.document.execCommand("copy"); } catch (e) { /* refused */ }
  t.remove();
  return ok;
}
