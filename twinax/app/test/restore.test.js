// The sign-in popup's restore, every end of it (recheck 5, F2 and F3).
import test from "node:test";
import assert from "node:assert/strict";
import { followRestore, restoreOffer } from "../src/lib/restore.js";

const err = (code) => Object.assign(new Error("code " + code), { code });
function play(...answers) {
  let t = 0, asked = 0;
  const get = async () => { const a = answers[Math.min(asked++, answers.length - 1)]; if (a instanceof Error) throw a; return a; };
  return { run: followRestore(get, { sleep: async (ms) => { t += ms; }, now: () => t }), asked: () => asked };
}
const running = { job: "restore", ok: null }, ok = { job: null, ok: true, message: "restore: restored b" };

test("a restart during the poll is part of a restore that worked", async () => {
  for (const code of [0, 502, 503, 504]) { const p = play(running, err(code), err(code), ok); await p.run; assert.equal(p.asked(), 4); }
});
test("finished before the restart: asked again after it, never reloaded into it", async () => {
  const p = play(running, ok, err(0), ok); await p.run; assert.equal(p.asked(), 4);
});
test("the session ended with the old account", async () => { await play(running, err(401)).run; });
test("a failed restore, a cut one and a server that stays away are said", async () => {
  await assert.rejects(play(running, { job: null, ok: false, message: "restore failed: x" }).run, /restore failed: x/);
  await assert.rejects(play(running, err(0), { job: null, ok: null, message: "" }).run, /before the restore finished/);
  await assert.rejects(play(running, err(0)).run, /code 0/);
  await assert.rejects(play(running, err(500)).run, /code 500/);
  await assert.rejects(play(running, err(0), { job: null, ok: false, message: "restore: the restore of b was cut" }).run, /was cut/);
});
test("a backup just restored is said, not offered again", () => {
  const backups = [{ name: "old.tar.gz", created: 1 }, { name: "b.tar.gz", created: 2 }, { name: "s.tar.gz", created: 3, reason: "before-restore" }];
  assert.equal(restoreOffer({ backups, ok: null, message: "" }).backup.name, "b.tar.gz");
  const after = restoreOffer({ backups, ok: true, message: "restore: restored b.tar.gz; the state before was saved as s.tar.gz" });
  assert.deepEqual(after, { backup: null, said: "Restored b.tar.gz; the state before was saved as s.tar.gz" });
  assert.equal(restoreOffer({ backups: [], ok: null }).backup, null);
});
test("a restore that was cut or failed is said, and offered again (recheck 6)", () => {
  const backups = [{ name: "b.tar.gz", created: 2 }];
  for (const [message, said] of [["restore: the restore of b.tar.gz was cut", "The restore of b.tar.gz was cut"], ["restore failed: no room", "Restore failed: no room"]]) {
    const o = restoreOffer({ backups, ok: false, message });
    assert.deepEqual([o.backup.name, o.said], ["b.tar.gz", said]);
  }
  assert.equal(restoreOffer({ backups, ok: false, message: "backup failed: x" }).said, "");
});
