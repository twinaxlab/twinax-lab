// A capture's name for a person: what it was labelled, or the device and port it records. Never its id (row 13).
export function captureName(cap, lab) {
  const id = String(cap?.id ?? ""), raw = String(cap?.label || "");
  if (raw && raw !== id && !/^(l\d+-\d+ end [ab]|node \d+ port \d+)$/.test(raw)) return raw;
  const [, n, i] = id.split("-"), node = cap?.lab && lab?.id && cap.lab !== lab.id ? null : lab?.nodes?.[n];
  return node ? `${node.name} ${node.interfaces?.[i]?.name || ""}`.trim() : "A cable not in this lab";
}

// "Only this device": its MAC addresses, then its IP addresses, whole ones only, while they fit the server's 200 characters.
// `here`: the port the capture is on, first: the seventh port of a big switch did not fit, and its packets carry its own (V-44)
export function deviceFilter(ports, here = null, max = 200) {
  if (here) ports = [here, ...ports.filter((p) => p !== here)];
  const all = [...ports.map((p) => p.mac && `eth.addr == ${p.mac}`), ...ports.flatMap((p) => (p.ipv4 || []).map((ip) => `ip.addr == ${ip}`)),
    ...ports.flatMap((p) => (p.ipv6 || []).map((ip) => `ipv6.addr == ${ip}`))].filter(Boolean);
  let out = "";
  for (const part of all) if (out.length + 4 + part.length <= max) out += (out && " || ") + part;
  return out;
}
