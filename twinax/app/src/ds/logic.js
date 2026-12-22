// Plain logic behind the design-system components, kept out of the .svelte files so node --test covers it.

// A popup may close only when its guard says so. A guard that fails keeps the popup open: losing work is worse than
// one more click (F72).
export async function mayClose(guard) {
  if (!guard) return true;
  try { return (await guard()) !== false; } catch (e) { return false; }
}

// Arrow keys inside a tab list, segmented control or radio group: wrap around, Home and End jump to the ends.
export function nextIndex(key, i, n, vertical = false) {
  if (n <= 0) return -1;
  const fwd = vertical ? "ArrowDown" : "ArrowRight", back = vertical ? "ArrowUp" : "ArrowLeft";
  if (key === fwd) return (i + 1) % n;
  if (key === back) return (i - 1 + n) % n;
  if (key === "Home") return 0;
  if (key === "End") return n - 1;
  return i;
}

// The element a popup focuses when it opens: the first marked field, else the first field, else the first button
// that is not the close button. Works on any object with querySelector (the dialog element).
export const FOCUS_ORDER = ["[data-focus]", "[autofocus]", "input:not([type=hidden]):not([hidden], [hidden] *):not([disabled])", "select:not([disabled])", "textarea:not([disabled])",
  "[role=tab][aria-selected=true]", "button:not([disabled]):not([data-ds-close]):not([hidden], [hidden] *)", "[tabindex]:not([tabindex='-1'])"];
export function firstFocus(root) {
  for (const sel of FOCUS_ORDER) { const el = root?.querySelector?.(sel); if (el) return el; }
  return null;
}

export const DIALOG_WIDTH = { xs: 360, s: 480, m: 720, l: 980, xl: 1600 };

// A meter (WCAG, ARIA meter pattern): a known value is a meter with its number; no value yet is said in words, never a
// meter without aria-valuenow. -> { attrs, value (0..100 or null), text }
export function meterOf(label, v) {
  const n = typeof v === "number" && Number.isFinite(v) ? Math.max(0, Math.min(100, v)) : null;
  if (n == null) return { value: null, text: "–", attrs: { role: "group", "aria-label": `${label}: unknown` } };
  const r = Math.round(n);
  return { value: n, text: `${r} %`, attrs: { role: "meter", "aria-label": label, "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": r, "aria-valuetext": `${r} %` } };
}

// Where the focus goes back when a popup closes (F46, review 2): what had it, or, when that is gone (a menu row that
// closed with its menu), the button that opened that menu: the nearest ancestor's own [aria-haspopup] child.
export function focusBackTo(opener) {
  for (let e = opener; e && e.parentElement; e = e.parentElement) {
    const t = e.parentElement.querySelector?.(":scope > [aria-haspopup]");
    if (t && t !== opener) return t;
  }
  return null;
}

// A popup opened by a click ignores a backdrop press for its first moments (review 3, item 5): the second press of the
// double-click that opened it lands on its backdrop and closed it at once. A press on the backdrop after that closes it.
export const OPEN_GRACE_MS = 400;
export const backdropCloses = (target, dialog, openedAt, now) => target === dialog && now - openedAt >= OPEN_GRACE_MS;
