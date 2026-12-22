// What the lab reset's answer says, in one line: every step done, or the starts still queued (the ordered start). A step
// that failed is an error from the server (its sentence), shown as one by the caller.
export function resetSaid(r) {
  const queued = Object.entries(r || {}).filter(([, v]) => typeof v === "string" && v.startsWith("queued")).map(([k, v]) => `${k} ${v}`);
  return queued.length ? `Lab reset; ${queued.join("; ")}` : "Lab reset";
}
