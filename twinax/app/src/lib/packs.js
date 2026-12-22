// Icon packs are sent in batches: one request for a big pack hit the server's 16 MB body cap (user 12-01).
export const BATCH_BYTES = 8 * 1024 * 1024, BATCH_FILES = 40, ICON_MAX = 512 * 1024;

// files (anything with .size) -> [[...], ...]: each batch under BATCH_BYTES of base64 and BATCH_FILES files
export function batches(files, maxBytes = BATCH_BYTES, maxFiles = BATCH_FILES) {
  const out = [[]]; let size = 0;
  for (const f of files) {
    const b = Math.ceil(f.size / 3) * 4;
    if (out.at(-1).length && (size + b > maxBytes || out.at(-1).length >= maxFiles)) { out.push([]); size = 0; }
    out.at(-1).push(f); size += b;
  }
  return out.filter((x) => x.length);
}
