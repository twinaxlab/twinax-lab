// What the About dialog says besides the product line: where the bundled packages' licences are, and that vendor names
// belong to their owners (audit CB-06, LG-07, R-8). The licence file is written by the build (scripts/licenses.mjs) into
// www/app/, which the server serves under /static/app/.
export const LICENCES_URL = "/static/app/THIRD-PARTY-LICENSES.txt";
// two short sentences (the F56 ratchet: no shown sentence over 90 characters)
export const VENDOR_NOTE = ["Vendor and product names are trademarks of their owners.", "twinax lab is not affiliated with or endorsed by them."];
