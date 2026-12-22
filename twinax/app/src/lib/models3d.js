// Real 3D device symbols: each kind of device is a small three.js model (metal, glass, glowing LEDs, studio
// lighting with reflections, a soft contact shadow), rendered once into a transparent PNG that the canvas draws.
// Loaded only when the "Real 3D" symbol style is chosen.
import * as THREE from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";

const VERSION = "twinax3d-v3";
// F59: closer to real equipment: rack units with port blocks, SFP cages, module slots and status LEDs, plus an access
// point and a laptop. Generic devices, no vendor marks. The canvas picks the model by the device's kind (lib/devicons.js).
export const KINDS = ["router", "switch", "firewall", "server", "storage", "host", "cloud", "hub", "ap", "laptop"];

const metal = (color, rough = 0.32) => new THREE.MeshPhysicalMaterial({ color, metalness: 0.55, roughness: rough, clearcoat: 0.8, clearcoatRoughness: 0.18 });
const matte = (color) => new THREE.MeshStandardMaterial({ color, metalness: 0.1, roughness: 0.6 });
const glow = (color, i = 2.4) => new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: i, roughness: 0.3 });
const box = (w, h, d, r, m) => new THREE.Mesh(new RoundedBoxGeometry(w, h, d, 4, r), m);

function arrow(len = 0.62, w = 0.16) {
  const s = new THREE.Shape();
  s.moveTo(-len / 2, -w / 2); s.lineTo(len / 2 - 0.2, -w / 2); s.lineTo(len / 2 - 0.2, -w); s.lineTo(len / 2, 0);
  s.lineTo(len / 2 - 0.2, w); s.lineTo(len / 2 - 0.2, w / 2); s.lineTo(-len / 2, w / 2); s.closePath();
  const g = new THREE.ExtrudeGeometry(s, { depth: 0.05, bevelEnabled: true, bevelThickness: 0.015, bevelSize: 0.015, bevelSegments: 2 });
  g.rotateX(-Math.PI / 2);
  return new THREE.Mesh(g, new THREE.MeshPhysicalMaterial({ color: 0xffffff, roughness: 0.25, clearcoat: 1 }));
}

const PORT = new THREE.MeshStandardMaterial({ color: 0x0b1220, roughness: 0.85 });
const CAGE = new THREE.MeshStandardMaterial({ color: 0x9aa7b4, metalness: 0.8, roughness: 0.35 });
function rackUnit(w, h, d, body, plate) {
  const g = new THREE.Group();
  g.add(box(w, h, d, 0.03, body));
  const front = box(w + 0.02, h + 0.02, 0.05, 0.02, plate); front.position.z = d / 2; g.add(front);
  for (const x of [-1, 1]) { const ear = box(0.12, h, 0.04, 0.01, plate); ear.position.set(x * (w / 2 + 0.07), 0, d / 2); g.add(ear); }
  return g;
}
function ports(g, cols, rows, x0, y0, z, dx = 0.115, dy = 0.13) {
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) {
    const p = box(0.09, 0.09, 0.03, 0.01, PORT); p.position.set(x0 + c * dx + Math.floor(c / 6) * 0.04, y0 - r * dy, z); g.add(p);
  }
}
function leds(g, list, z) {
  for (const [x, y, color] of list) { const l = new THREE.Mesh(new THREE.SphereGeometry(0.022, 10, 10), glow(color)); l.position.set(x, y, z); g.add(l); }
}

function screenTexture() {
  const c = document.createElement("canvas"); c.width = 256; c.height = 160;
  const g = c.getContext("2d");
  const grd = g.createLinearGradient(0, 0, 256, 160); grd.addColorStop(0, "#0ea5e9"); grd.addColorStop(1, "#1e3a8a");
  g.fillStyle = grd; g.fillRect(0, 0, 256, 160);
  g.fillStyle = "rgba(255,255,255,.85)"; g.fillRect(18, 18, 90, 10); g.fillStyle = "rgba(255,255,255,.45)";
  for (let i = 0; i < 5; i++) g.fillRect(18, 40 + i * 16, 60 + ((i * 37) % 90), 7);
  g.fillStyle = "rgba(163,230,53,.9)"; g.fillRect(170, 40, 60, 60);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

const BUILD = {
  // 1U branch router: four ports, two module slots, console, power and system LEDs
  router() {
    const g = rackUnit(2.4, 0.3, 1.5, metal(0x2c3e50, 0.4), metal(0x1d6fa5, 0.35)), z = 0.78;
    ports(g, 4, 1, -1.0, 0, z);
    for (const x of [0.0, 0.62]) { const slot = box(0.5, 0.16, 0.03, 0.01, matte(0x13202d)); slot.position.set(x, 0, z); g.add(slot); }
    const con = box(0.08, 0.07, 0.03, 0.01, matte(0x60a5fa)); con.position.set(-0.45, 0, z); g.add(con);
    leds(g, [[1.0, 0.06, 0x4ade80], [1.0, -0.06, 0x4ade80], [1.08, 0.06, 0xfbbf24]], z + 0.02);
    return g;
  },
  // 24-port access switch with four SFP cages and a link LED per port
  switch() {
    const g = rackUnit(2.6, 0.3, 1.5, metal(0x2c3e50, 0.4), metal(0x0e7490, 0.35)), z = 0.78;
    ports(g, 12, 2, -1.15, 0.065, z, 0.135, 0.13);
    for (let i = 0; i < 4; i++) { const c = box(0.1, 0.07, 0.03, 0.01, CAGE); c.position.set(0.68 + (i % 2) * 0.13, 0.065 - Math.floor(i / 2) * 0.13, z); g.add(c); }
    leds(g, Array.from({ length: 12 }, (_, i) => [-1.15 + i * 0.135 + Math.floor(i / 6) * 0.04, 0.135, i % 4 === 3 ? 0xfbbf24 : 0x4ade80]), z + 0.02);
    leds(g, [[1.12, 0.06, 0x4ade80], [1.12, -0.06, 0x22d3ee]], z + 0.02);
    return g;
  },
  // 1U firewall appliance: a darker bezel with a red band, eight ports, a management port
  firewall() {
    const g = rackUnit(2.4, 0.3, 1.5, metal(0x1f2933, 0.4), metal(0x3a1414, 0.45)), z = 0.78;
    const band = box(2.4, 0.04, 0.02, 0.01, glow(0xdc2626, 1.4)); band.position.set(0, 0.13, z + 0.01); g.add(band);
    ports(g, 8, 1, -0.95, -0.02, z);
    const mgmt = box(0.09, 0.09, 0.03, 0.01, matte(0x60a5fa)); mgmt.position.set(-1.1, -0.02, z); g.add(mgmt);
    leds(g, [[0.95, 0.03, 0x4ade80], [1.05, 0.03, 0xfb923c]], z + 0.02);
    return g;
  },
  // ceiling or wall access point: a flat disc with a status ring
  ap() {
    const g = new THREE.Group();
    const disc = new THREE.Mesh(new THREE.CylinderGeometry(1.0, 1.06, 0.22, 64), matte(0xf1f5f9)); g.add(disc);
    const top = new THREE.Mesh(new THREE.CylinderGeometry(0.85, 0.85, 0.02, 64), metal(0xe2e8f0, 0.25)); top.position.y = 0.12; g.add(top);
    const ring = new THREE.Mesh(new THREE.TorusGeometry(0.42, 0.025, 12, 64), glow(0x22d3ee, 2.6)); ring.rotation.x = Math.PI / 2; ring.position.y = 0.135; g.add(ring);
    return g;
  },
  laptop() {
    const g = new THREE.Group();
    const base = box(1.8, 0.08, 1.2, 0.04, metal(0x94a3b8, 0.3)); g.add(base);
    const keys = box(1.5, 0.01, 0.6, 0.005, matte(0x1e293b)); keys.position.set(0, 0.045, -0.15); g.add(keys);
    const lid = new THREE.Group(); lid.position.set(0, 0.04, -0.6); lid.rotation.x = -0.32;
    const shell = box(1.8, 1.1, 0.06, 0.04, metal(0x94a3b8, 0.3)); shell.position.y = 0.55; lid.add(shell);
    const scr = new THREE.Mesh(new THREE.PlaneGeometry(1.64, 0.96), new THREE.MeshStandardMaterial({ map: screenTexture(), emissive: 0xffffff, emissiveMap: screenTexture(), emissiveIntensity: 0.9 }));
    scr.position.set(0, 0.55, 0.035); lid.add(scr); g.add(lid);
    return g;
  },
  server() {
    const g = rackUnit(2.4, 0.6, 1.6, metal(0x2c3e50, 0.4), metal(0x334155, 0.35)), z = 0.83;
    const bay = new THREE.MeshStandardMaterial({ color: 0x0f172a, roughness: 0.7 });
    for (let r = 0; r < 3; r++) for (let c = 0; c < 4; c++) {
      const b = box(0.42, 0.14, 0.03, 0.01, bay); b.position.set(-0.75 + c * 0.47, 0.17 - r * 0.17, z); g.add(b);
    }
    leds(g, Array.from({ length: 12 }, (_, i) => [-0.57 + (i % 4) * 0.47, 0.17 - Math.floor(i / 4) * 0.17, i === 5 ? 0xfbbf24 : 0x4ade80]), z + 0.02);
    leds(g, [[1.05, 0.18, 0x22d3ee]], z + 0.02);
    return g;
  },
  // a storage or tower server: the upright box with drive bays
  storage() {
    const g = new THREE.Group();
    g.add(box(0.95, 1.8, 1.05, 0.08, metal(0x334155, 0.35)));
    const bay = new THREE.MeshStandardMaterial({ color: 0x0f172a, roughness: 0.7 });
    for (let i = 0; i < 5; i++) {
      const b = box(0.72, 0.18, 0.04, 0.02, bay); b.position.set(0, 0.62 - i * 0.28, 0.53); g.add(b);
      const led = new THREE.Mesh(new THREE.SphereGeometry(0.028, 12, 12), glow(i === 0 ? 0x22d3ee : 0x4ade80)); led.position.set(0.28, 0.62 - i * 0.28, 0.56); g.add(led);
    }
    return g;
  },
  host() {
    const g = new THREE.Group();
    const bezel = box(1.8, 1.15, 0.12, 0.06, metal(0x1e293b, 0.3)); bezel.position.y = 0.45; g.add(bezel);
    const scr = new THREE.Mesh(new THREE.PlaneGeometry(1.62, 0.98), new THREE.MeshStandardMaterial({ map: screenTexture(), emissive: 0xffffff, emissiveMap: screenTexture(), emissiveIntensity: 0.9 }));
    scr.position.set(0, 0.45, 0.065); g.add(scr);
    const neck = new THREE.Mesh(new THREE.CylinderGeometry(0.06, 0.08, 0.45, 16), metal(0x94a3b8)); neck.position.y = -0.32; g.add(neck);
    const base = box(0.7, 0.06, 0.45, 0.03, metal(0x94a3b8)); base.position.y = -0.55; g.add(base);
    const kb = box(1.4, 0.06, 0.45, 0.03, matte(0xe2e8f0)); kb.position.set(0, -0.55, 0.65); g.add(kb);
    return g;
  },
  cloud() {
    const g = new THREE.Group();
    const m = new THREE.MeshPhysicalMaterial({ color: 0xe0f2fe, roughness: 0.35, clearcoat: 0.6, sheen: 1, sheenColor: new THREE.Color(0x7dd3fc) });
    for (const [x, y, r] of [[-0.6, 0, 0.45], [0, 0.18, 0.62], [0.62, 0, 0.45], [0.3, -0.12, 0.42], [-0.28, -0.14, 0.42]]) {
      const s = new THREE.Mesh(new THREE.SphereGeometry(r, 40, 40), m); s.position.set(x, y, 0); g.add(s);
    }
    return g;
  },
  hub() {
    const g = new THREE.Group();
    g.add(box(1.9, 0.38, 1.1, 0.1, metal(0x0369a1)));
    for (let i = 0; i < 6; i++) { const led = new THREE.Mesh(new THREE.SphereGeometry(0.035, 12, 12), glow(0x4ade80)); led.position.set(-0.6 + i * 0.24, 0.0, 0.56); g.add(led); }
    const a = arrow(0.9); a.position.y = 0.2; g.add(a);
    return g;
  },
};

const RACK = new Set(["router", "switch", "firewall", "server"]);
let renderer = null, scene = null, camera = null, root = null;
function setup(size) {
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(2); renderer.setSize(size, size);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.15;
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  scene = new THREE.Scene();
  scene.environment = new THREE.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
  const key = new THREE.DirectionalLight(0xffffff, 2.2); key.position.set(3, 6, 4); key.castShadow = true;
  key.shadow.mapSize.set(1024, 1024); key.shadow.radius = 6; Object.assign(key.shadow.camera, { left: -3, right: 3, top: 3, bottom: -3 });
  scene.add(key, new THREE.HemisphereLight(0xdff6ff, 0x1e293b, 0.6));
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(10, 10), new THREE.ShadowMaterial({ opacity: 0.28 }));
  floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true; floor.name = "floor"; scene.add(floor);
  camera = new THREE.OrthographicCamera(-1.6, 1.6, 1.6, -1.6, 0.1, 50);
  camera.position.set(4.2, 3.6, 5.2); camera.lookAt(0, 0, 0);
}

function render(kind, size) {
  if (!renderer) setup(size);
  if (root) scene.remove(root);
  root = BUILD[kind]();
  root.traverse((o) => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
  const bb = new THREE.Box3().setFromObject(root), c = bb.getCenter(new THREE.Vector3()), s = bb.getSize(new THREE.Vector3());
  root.position.sub(c); root.position.y += s.y / 2 - s.y / 2;
  scene.getObjectByName("floor").position.y = -s.y / 2 - 0.001;
  const span = Math.max(s.x, s.y, s.z) * (RACK.has(kind) ? 0.6 : 0.78);      // a flat rack unit is framed closer
  Object.assign(camera, { left: -span, right: span, top: span, bottom: -span }); camera.updateProjectionMatrix();
  scene.add(root);
  renderer.render(scene, camera);
  return renderer.domElement.toDataURL("image/png");
}

export function renderAll(size = 160) {
  try {
    const cached = JSON.parse(localStorage.getItem(VERSION) || "null");
    if (cached && KINDS.every((k) => cached[k])) return cached;
  } catch (e) { /* render below */ }
  const out = {};
  for (const k of KINDS) out[k] = render(k, size);
  try { localStorage.setItem(VERSION, JSON.stringify(out)); } catch (e) { /* too big or blocked: keep in memory */ }
  renderer?.dispose(); renderer = null; root = null;
  return out;
}
