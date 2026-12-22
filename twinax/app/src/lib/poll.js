// A state poll whose answers are ordered, not serialised (Fable round 2, 12-02): every call asks at once; an answer is
// shown only if it was asked for no earlier than the one on screen, so a late answer never replaces a newer one, and a
// hung request (a laptop waking, Wi-Fi roaming) blocks nothing: the next call goes out anyway and the hung one gives up
// after `timeout` ms. get(path, { signal }) -> Promise; apply(value, askedAt).
export function ordered(get, apply, { timeout = 8000, now = () => Date.now() } = {}) {
  let shown = -Infinity;
  return (path) => {
    const t = now(), signal = typeof AbortSignal !== "undefined" && AbortSignal.timeout ? AbortSignal.timeout(timeout) : undefined;
    return get(path, { signal }).then((v) => { if (t >= shown) { shown = t; apply(v, t); return true; } return false; }, () => false);
  };
}

// say(true) when the server answered, say(false) when nothing did (a dead line, a server restarting): a refusal is an answer,
// and a late failure of an older question says nothing once a newer one was answered.
export function reached(get, say, now = () => Date.now()) {
  let answered = -Infinity;
  return (path, opts) => {
    const at = now(), there = () => { answered = now(); say(true); };
    return get(path, opts).then((v) => { there(); return v; },
      (e) => { if (e?.code && e.code < 502) there(); else if (answered < at) say(false); throw e; });
  };
}
