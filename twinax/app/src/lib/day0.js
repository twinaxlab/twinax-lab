// A device's day-0 files in its popup (engine step 7): one tile per file, each saying where its text comes from.
export const day0Path = (labId, node, name = "") => `/v1/labs/${labId}/nodes/${node}/day0${name ? `/${encodeURIComponent(name)}` : ""}`;

const FROM = { yours: "Changed by you", lab: "Saved in the lab", generator: "From the day-0 generator", type: "From its type", none: "None saved in the lab" };
export const day0Badge = (f) => FROM[f.source] || "";

const HOW = { disk: "on its config disk", file: "as a file", env: "as environment lines", console: "typed into its console" };
export const day0How = (f) => (f.how ? `Given ${HOW[f.how]}${f.path && f.how === "file" ? ` (${f.path})` : ""} at its first boot` : "Its type no longer takes this file: kept as you wrote it");

// Back to the type's: offered only where the server says there is a text to go back to (never for a lab's saved startup
// config whose type has none), and the prompt says what happens to the text replaced.
export const canReset = (f) => !!f.reset;
// (two sentences, each short: the question, then what becomes of the replaced text)
export const resetWords = (f) => (f.lab_config
  ? `Replace the lab's startup config with its type's text? ` + "It is used from the next wipe; twinax lab keeps a copy."
  : `Give ${f.name} back to ${f.planned ? "the planned text" : "its type's text"}? ` + "Your text is replaced; twinax lab keeps a copy.");

export function bytes(text) {
  return new TextEncoder().encode(text || "").length;
}

// The size against the limit of the way the file reaches the device, named: a text over it is refused at save (the server
// refuses it too), never cut.
export const overLimit = (text, f) => !!f?.max_bytes && bytes(text) > f.max_bytes;
const n = (x) => x.toLocaleString("en-US").replace(/,/g, " ");
export const limitWords = (text, f) => (f?.max_bytes
  ? `${n(bytes(text))} of ${n(f.max_bytes)} bytes${overLimit(text, f) ? `: over the limit of ${f.how === "console" ? "typing into its console" : f.how === "disk" ? "its config disk" : "this file"}, shorten it to save` : ""}`
  : `${n(bytes(text))} bytes`);

// A netlab topology's text, not a lab of twinax's own (a YAML file either way): its addresses are planned when it comes in.
export const isNetlab = (text) => /^nodes:/m.test(text) && !/^(lab|topology|kind|format):/m.test(text);
// another tool's lab file the server reads as such (labfile.netlab): netlab, Cisco Modeling Labs YAML, VIRL, Kathará lab.conf
export const fromOtherTool = (text) => isNetlab(text) || (/^lab:/m.test(text) && /^nodes:/m.test(text) && !/^(version|format|topology):/m.test(text))
  || (/<topology\b/.test(text.slice(0, 4096)) && text.slice(0, 4096).includes("cisco.com/VIRL"))
  || (!/^\s*[<{]/.test(text) && !/^(version|format|topology|lab|nodes|kind|name):/m.test(text) && /^\s*[A-Za-z0-9_.-]+\[[0-9]+\]\s*=\s*"?[A-Za-z0-9_./-]+"?\s*(#.*)?$/m.test(text));
// the name a lab made from such a file is given: its own (Kathará's LAB_NAME), else the file's
export const otherToolName = (text, file) => (text.match(/^LAB_NAME\s*=\s*"?([^"\n]+)/m)?.[1] || file.replace(/(\.netlab)?\.(ya?ml|virl|conf)$/i, ""))
  .replace(/[^A-Za-z0-9_ .+-]+/g, "_").trim().slice(0, 60) || "lab";

// What an export, an import or a clone did with the devices' day-0 texts, said in one sentence (review 2, item 4):
// never a success that hides a text left behind. "" when there was nothing to say.
export function day0Said(r) {
  if (!r) return "";
  if (r.day0_error) return ` ${r.day0_error}.`;
  if (typeof r.day0_files === "number") return r.day0_files ? ` It carries ${r.day0_files} day-0 file${r.day0_files > 1 ? "s" : ""}.` : "";
  const d = r.day0;
  if (!d) return "";
  if (d.error) return ` ${d.error}.`;
  const n = d.restored ?? d.copied ?? 0;
  const refused = (d.refused || []).map((x) => `${x.file} of ${x.node} (${x.why})`);
  return (n ? ` ${n} day-0 file${n > 1 ? "s" : ""} came with it.` : "") + (refused.length ? ` Not taken: ${refused.join("; ")}.` : "");
}
