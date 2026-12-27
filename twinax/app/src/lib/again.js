// A piece of a big file is sent again when the line or the server failed it, never when the server refused it: one lost
// request threw away a 10 GB upload (final audit). The server takes a piece it already has as the same piece.
export const PAUSES = [1000, 3000, 8000, 15000, 30000];
export async function again(fn, { stop = () => false, wait = (ms) => new Promise((r) => setTimeout(r, ms)), pauses = PAUSES } = {}) {
  for (let i = 0; ; i++) {
    try { return await fn(); }
    catch (e) {
      const passing = !e.code || [429, 500, 502, 503, 504].includes(e.code);
      if (!passing || i >= pauses.length || stop()) throw e;
      await wait(pauses[i]);
      if (stop()) throw e;
    }
  }
}
