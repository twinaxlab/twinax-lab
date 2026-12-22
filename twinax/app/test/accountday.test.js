// App audit fault 17: "Account ends" is stored at local midnight and must be shown as the same local day, east or west of UTC;
// saving a card must not move the date back one day each time.
import { test } from "node:test";
import assert from "node:assert/strict";
import { dayOf, epochOf } from "../src/lib/format.js";

for (const tz of ["Europe/Paris", "UTC", "America/New_York", "Pacific/Auckland"]) {
  test(`the day typed comes back as the same day after any number of saves (${tz})`, () => {
    const was = process.env.TZ;
    process.env.TZ = tz;
    try {
      let d = "2026-01-10";
      for (let i = 0; i < 3; i++) d = dayOf(epochOf(d));
      assert.equal(d, "2026-01-10");
      assert.equal(dayOf(""), "");
      assert.equal(epochOf(""), "");
    } finally {
      if (was === undefined) delete process.env.TZ; else process.env.TZ = was;
    }
  });
}
