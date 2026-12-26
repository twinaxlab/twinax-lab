// The connect page: an address, or one of the servers used before. The rest of the app is the server's own web app.
const { invoke } = window.__TAURI__.core, $ = (id) => document.getElementById(id);
const say = (t, bad) => { $("m").textContent = t; $("m").className = bad ? "bad" : ""; };
let busy = false;

async function connect(address) {
  if (busy) return;                       // two clicks: one connection
  busy = $("go").disabled = true;
  say("Connecting");
  try { await invoke("connect", { address }); }
  catch (e) { say(String(e), true); $("a").focus(); }
  finally { busy = $("go").disabled = false; }
}

async function list() {
  const all = await invoke("servers");
  $("known").hidden = !all.length;
  $("l").replaceChildren(...all.map((s) => {
    const li = document.createElement("li"), name = s.replace(/^http:\/\//, "");
    const b = (cls, text, fn) => { const x = document.createElement("button"); x.type = "button"; x.className = cls; x.textContent = text; x.onclick = fn; return x; };
    const drop = b("drop", "Remove", async () => { await invoke("forget", { origin: s }); list(); });
    drop.setAttribute("aria-label", `Remove ${name}`);
    li.append(b("open", name, () => { $("a").value = name; connect(s); }), drop);
    return li;
  }));
}

$("f").onsubmit = (e) => { e.preventDefault(); connect($("a").value); };
$("a").focus();
list();

// the window's own buttons, as on every page of the server's app (app/src/lib/desktop.js)
const ask = (what) => { location.href = `twinax-window:${what}`; };
for (const b of document.querySelectorAll("[data-win]")) b.onclick = () => ask(b.dataset.win);
let from = null;                          // moved only once the pointer moves: a double click stays one
$("top").onmousedown = (e) => { from = e.button === 0 ? [e.clientX, e.clientY] : null; };
$("top").onmousemove = (e) => { if (from && (e.buttons & 1) && Math.hypot(e.clientX - from[0], e.clientY - from[1]) > 3) { from = null; ask("drag"); } };
$("top").onmouseup = () => { from = null; };
$("top").ondblclick = () => ask("max");
ask("own");
