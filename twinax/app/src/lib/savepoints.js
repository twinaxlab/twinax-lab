// What deleting devices does to the save points that hold them (final review 12-09, Opus 1): a deleted device's disks and
// snapshot records go with it, so those save points can no longer bring it back. Said in the delete confirmation, never
// found out at the restore. `points` = GET /snap/points, `ids` = the node numbers deleted. -> the sentence, or "".
export function pointsLose(points, ids) {
  const want = new Set([...ids].map(Number));
  const n = (points || []).filter((p) => Object.keys(p?.nodes || {}).some((k) => want.has(Number(k)))).length;
  if (!n) return "";
  const it = want.size > 1 ? "these devices" : "this device";
  return `${n} save point${n > 1 ? "s" : ""} hold${n > 1 ? "" : "s"} ${it}: ${n > 1 ? "they" : "it"} will not bring ${want.size > 1 ? "them" : "it"} back.`;
}
