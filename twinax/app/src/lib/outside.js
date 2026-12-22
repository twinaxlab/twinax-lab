// use:outside={close} — closes a popup when the user presses anywhere outside it (the app-wide rule for popups).
// Listens in the capture phase, so it still fires when what was clicked stops the event; starts after the opening click.
export function outside(node, fn) {
  let close = fn;
  const h = (e) => { if (!node.contains(e.target)) close(); };
  const t = setTimeout(() => document.addEventListener("pointerdown", h, true));
  return { update(f) { close = f; }, destroy() { clearTimeout(t); document.removeEventListener("pointerdown", h, true); } };
}
