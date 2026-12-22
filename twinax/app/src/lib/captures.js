// A capture's name for a person: what it was labelled, or the device and port it records. Never its id (row 13).
export function captureName(cap, lab) {
  const id = String(cap?.id ?? ""), raw = String(cap?.label || "");
  if (raw && raw !== id && !/^(l\d+-\d+ end [ab]|node \d+ port \d+)$/.test(raw)) return raw;
  const [, n, i] = id.split("-"), node = cap?.lab && lab?.id && cap.lab !== lab.id ? null : lab?.nodes?.[n];
  return node ? `${node.name} ${node.interfaces?.[i]?.name || ""}`.trim() : "A cable not in this lab";
}
