// xterm.js is served by the server (/static/vendor), never from a CDN; loaded once, on first use.
let loading = null;

function script(src) {
  return new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = src; s.onload = ok; s.onerror = () => fail(new Error(`could not load ${src}`));
    document.head.appendChild(s);
  });
}

export function loadXterm() {
  if (!loading) {
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = "/static/vendor/xterm.css";
    document.head.appendChild(css);
    loading = script("/static/vendor/xterm.js").then(() => script("/static/vendor/addon-fit.js"))
      .then(() => ({ Terminal: window.Terminal, FitAddon: window.FitAddon.FitAddon }))
      .catch((e) => { loading = null; css.remove(); throw e; });      // asked again by the next console (the server was restarting)
  }
  return loading;
}
