// How a device's console opens: the browser terminal for a text console, the screen pane for a graphical one (VNC,
// SPICE, RDP: L6bScreen.svelte), or the user's own terminal app through a telnet:// link when Settings asks for that.
// A screen always opens in the page (it needs no program on the user's machine); its pane has the link for an own app.
const SCREENS = { vnc: "vnc", spice: "spice", rdp: "rdp", html5_vnc: "vnc", html5_spice: "spice", html5_rdp: "rdp" };

// "vnc" | "spice" | "rdp" for a device whose console is a screen, null for a text console.
export function screenKind(node) {
  return SCREENS[String(node?.console || "").toLowerCase()] || null;
}

export function kind(node, prefs = {}) {
  if (screenKind(node)) return "screen";
  return prefs.ownTerminal ? "telnet" : "terminal";
}

export function telnetUrl(host, console) {
  const m = /:(\d+)\s*$/.exec(console || "");
  return m ? `telnet://${host}:${m[1]}` : null;
}

// A running device's address for an app on the user's machine: vnc://, spice://, rdp:// for a screen (older labs' html5_*
// names included: they gave telnet://, 12-14 LF-7 review), telnet:// for a text console; `console` = its "host:port".
export function consoleUrl(node, host, console) {
  const c = screenKind(node);
  if (!c) return telnetUrl(host, console);
  const m = /:(\d+)\s*$/.exec(console || "");
  return m ? `${c}://${host}:${m[1]}` : null;
}

// Console colour schemes offered in Settings > Consoles ("theme" follows the app's theme). Red and yellow are set per scheme:
// xterm's own (#cd3131, #e5e510) read at about 3:1 on the dark ones and 1.3:1 on Paper (row 2).
const DARK_ANSI = { red: "#ff7b72", brightRed: "#ff7b72", yellow: "#e3b341", brightYellow: "#e3b341" };
export const THEME_ANSI = DARK_ANSI;                    // the theme's console background is dark in both themes (tokens.css)
export const TERM_SCHEMES = {
  midnight: { background: "#0b1220", foreground: "#d6dde6", cursor: "#22d3ee", ...DARK_ANSI },
  green: { background: "#020a04", foreground: "#4ade80", cursor: "#4ade80", ...DARK_ANSI },
  amber: { background: "#140c02", foreground: "#fbbf24", cursor: "#fbbf24", ...DARK_ANSI },
  paper: { background: "#fbfaf6", foreground: "#1f2937", cursor: "#0891b2", red: "#b42318", brightRed: "#b42318", yellow: "#845800", brightYellow: "#845800" },
};
// What a screen says when its connection ended, and whether it asks again (20 times, 30 s in all). Ended without a word: the
// device moved to another machine, or the path blinked. "does not answer": a device started a moment ago, whose screen is not
// there yet. Anything else the server says (it is stopped, no right to it) is the last word.
export function screenEnd(said, { share = false, up = true, tries = 0 } = {}) {
  const early = /screen does not answer/i.test(said || ""), again = (!said || (early && up)) && !share && tries < 20;
  return { again, text: again ? (early ? "Connecting" : "Reconnecting") : early ? "The device's screen does not answer." : said || (share ? "Share ended" : "Disconnected") };
}
