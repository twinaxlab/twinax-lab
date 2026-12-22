// The app's own messages, kept as a list (row 14). Plain logic, so the timing is tested without a page: a fault stays until
// it is closed, the rest goes after LIFE ms of not being looked at; the same words twice are one message.
export const LIFE = 6000, MOST = 4;
export function toasts(now = () => Date.now()) {
  let list = [], id = 0, held = 0;                    // held: since when someone is reading (0 = nobody)
  return {
    get list() { return list; },
    add(text, { bad = false, details = "", action = null } = {}) {
      const t = { id: ++id, text: String(text), bad, details, action, at: now() };
      list = [...list.filter((x) => x.text !== t.text), t];
      // too many: the oldest passing one goes first, a fault only when nothing else is left
      while (list.length > MOST) { const i = list.findIndex((x) => !x.bad); list = list.filter((_, j) => j !== (i < 0 ? 0 : i)); }
      return t.id;
    },
    close(which) { list = list.filter((x) => x.id !== which); },
    hold(on) {
      if (on) { held ||= now(); return; }
      if (held) { const d = now() - held; held = 0; list = list.map((x) => ({ ...x, at: x.at + d })); }
    },
    sweep() { if (!held) list = list.filter((x) => x.bad || now() - x.at < LIFE); return list; },
  };
}
