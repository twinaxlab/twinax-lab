// Example labs (decision D8): what each lab needs, in plain states, and the order of the cards. The image check comes
// from /catalogue/images; while it loads a row says nothing, and when it failed a row says "Status unknown",
// never "Not installed" (the same fault as F75). No provider name is shown (F31).
export const STATE_WORD = { installed: "Installed", available: "In the image store", missing: "Not installed", unknown: "Status unknown" };
const TONE = { installed: "ok", available: "info", missing: "warn" };

const short = (image) => (/^(i86bi|l[23]-).*\.bin$/i.test(image) ? "Cisco IOL" : image.split(/[-_.:]/)[0]);

export function readiness(lab, images, failed = false) {
  const fallback = images ? "unknown" : failed ? "unknown" : "checking";
  const rows = (lab.images || []).flatMap((image) => {
    const kinds = lab.image_types?.[image] || [];
    if (!kinds.length) return [{ key: image, image, name: short(image), status: images || failed ? "unknown" : "checking" }];
    return kinds.map((kind) => {
      const hit = images?.[kind]?.[image];
      return { key: `${kind}:${image}`, image, name: hit?.name || short(image), status: hit?.status || fallback };
    });
  }).map((r) => ({ ...r, tone: TONE[r.status] || "" }));
  return { rows, all: rows.every((r) => r.status === "installed") };
}

// Labs this server can run now come first, then labs on free images, then labs whose devices need images the user brings
// (audit LG-17); otherwise the catalogue's own order is kept (computed, never a hand list).
export function order(labs, ready) {
  const rank = (l) => (ready[l.id]?.all ? 0 : l.own_image ? 2 : 1);
  return labs.map((l, i) => [l, i]).sort(([a, i], [b, j]) => rank(a) - rank(b) || i - j).map(([l]) => l);
}

// a lab on vendor images (catalogue own_image): twinax ships, links and downloads no vendor image
export const OWN_IMAGE = "Needs your own image";
