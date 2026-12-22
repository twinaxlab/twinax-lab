// How big things are drawn, in the drawing's own units: one place for the canvas and the exported picture.
// A device is stored by its left and top, a network too; the cables end in the middle of NODE_W x ICON and of NET x NET. Those never
// change (every lab's layout rests on them). What is drawn around that middle is bigger (owner, 12-20: "everything looks kind small").
export const NODE_W = 96, ICON = 64, NET = 56;
export const TILE = 66, ART = 72, NET_ART = 68, PANEL = 1.15;      // a line symbol, a picture, a network's, a front panel's scale
export const NAME_PX = 18, SMALL_PX = 15, LINE = 20;               // a name, a port name and the words under a name; from the name down to them
export const CABLE = 3;
const around = (s) => ({ x0: (NODE_W - s) / 2, x1: (NODE_W + s) / 2, y0: (ICON - s) / 2, y1: (ICON + s) / 2 });
export const TILE_EDGES = around(TILE), ART_EDGES = around(ART);
// a front panel's edges, grown from the device's middle
export const grown = (e, s = PANEL) => ({ ...Object.fromEntries(Object.entries(e).map(([k, v]) => [k, /^y/.test(k) ? ICON / 2 + (v - ICON / 2) * s : NODE_W / 2 + (v - NODE_W / 2) * s])) });
