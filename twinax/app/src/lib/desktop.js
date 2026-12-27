// The desktop app's window (twinax/desktop, main.rs `asked`): it has no title bar of the system, this page draws the buttons. A page
// asks by going to an address of its own kind, which the app takes and never loads, so no page can call into the app.
export const inDesktop = (w = globalThis) => !!w.__TWINAX_DESKTOP__;
// is this the window that has no system bar? Not a console's own window, and no window of an app before 0.5.8, which keep
// their bar. (opener: WebKit gives the windows a page opens the page's own start script, so the mark alone is in them too)
export const ownWindow = (w = globalThis) => !!w.__TWINAX_WINDOW__ && !w.opener;
let going = false;                                          // that address leaves nothing: a page with unsaved work must not ask "Leave?"
export const asking = () => going;
export const ask = (what, w = globalThis) => { going = true; w.location.href = `twinax-window:${what}`; setTimeout(() => (going = false), 300); };
// a press on the page's top is the window's: held and moved it moves the window, a double click makes it large or small again. The
// move is asked for only once the pointer moves: from then on the system has the pointer, and a second click would not be seen.
const HEAD = "header.top, .phead, .rail, .winhead", CONTROL = "button, a, input, select, textarea, label, [role=button], [role=menu], [role=listbox], [data-menu], .drop";
export const onHead = (e) => e.button === 0 && !!e.target?.closest?.(HEAD) && !e.target.closest(CONTROL);
export function mover(say = ask) {
  let from = null;
  return { down(e) { from = onHead(e) ? [e.clientX, e.clientY] : null; }, up() { from = null; },
    move(e) { if (from && (e.buttons & 1) && Math.hypot(e.clientX - from[0], e.clientY - from[1]) > 3) { from = null; say("drag"); } },
    double(e) { from = null; if (onHead(e)) say("max"); } };
}
