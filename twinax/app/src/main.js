import { mount } from "svelte";
import "./ds/tokens.css";
import "./ds/ds.css";
import "./theme.css";
import App from "./App.svelte";
import ConsolePage from "./ConsolePage.svelte";
import Login from "./Login.svelte";
import WinButtons from "./WinButtons.svelte";
import { ownWindow } from "./lib/desktop.js";
import { adoptOld } from "./lib/homedata.js";

try { adoptOld(localStorage); } catch (e) { /* storage closed or full: this browser starts its lists again */ }

if (ownWindow()) mount(WinButtons, { target: document.body });

const path = location.pathname.replace(/\/+$/, "");
// Firefox is not supported yet (owner 12-04: a drag lags there; it comes back once confirmed good). Our own tests and a
// lead re-testing the fix open it anyway: the test proxy's mark, or localStorage "twinax.firefox" = "test".
const firefox = /\bFirefox\/\d/.test(navigator.userAgent) && window.__twinaxTest !== 1 && localStorage.getItem("twinax.firefox") !== "test";
if (firefox) import("./Unsupported.svelte").then((m) => mount(m.default, { target: document.getElementById("app") }));
else if (path.endsWith("/ds")) import("./ds/Gallery.svelte").then((m) => mount(m.default, { target: document.getElementById("app") }));   // design-system page
else mount(path.endsWith("/console") ? ConsolePage : path.endsWith("/login") ? Login : App, { target: document.getElementById("app") });
