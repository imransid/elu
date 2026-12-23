/**
 * EluInstnt — Lead globe (three.js)
 * ==================================
 * The animated scene behind the Home and Login pages: a dotted planet with a
 * fresnel rim and halo, city markers, two dashed orbits, a star field, and
 * "lead" arcs that fly between cities. When an arc lands on a city facing the
 * viewer, `onArrive({ city, from })` fires so the page can show a toast.
 *
 * createGlobe(host, options) mounts a <canvas> inside `host` and returns
 * { setTheme(theme), dispose() }. React code uses components/GlobeScene.jsx.
 *
 * - Colours come from PALETTES (mirrors the brand tokens in globals.css).
 * - Drag to spin (with inertia), parallax tilt on hover, slow auto-rotation.
 * - Renders only while on screen and the window is visible; with
 *   prefers-reduced-motion it draws a single still frame.
 * - dispose() frees every geometry/material and the WebGL context.
 */

import {
  BufferAttribute,
  BufferGeometry,
  CubicBezierCurve3,
  DoubleSide,
  BackSide,
  Color,
  Group,
  Line,
  LineDashedMaterial,
  LineLoop,
  Mesh,
  MeshBasicMaterial,
  PerspectiveCamera,
  Points,
  RingGeometry,
  Scene,
  ShaderMaterial,
  SphereGeometry,
  Vector3,
  WebGLRenderer,
} from "three";

// ---------------------------------------------------------------------------
// Data
// ---------------------------------------------------------------------------

export const CITIES = [
  { name: "New York", lat: 40.71, lon: -74.0 },
  { name: "San Francisco", lat: 37.77, lon: -122.42 },
  { name: "Austin", lat: 30.27, lon: -97.74 },
  { name: "Toronto", lat: 43.65, lon: -79.38 },
  { name: "Mexico City", lat: 19.43, lon: -99.13 },
  { name: "São Paulo", lat: -23.55, lon: -46.63 },
  { name: "London", lat: 51.51, lon: -0.13 },
  { name: "Paris", lat: 48.86, lon: 2.35 },
  { name: "Berlin", lat: 52.52, lon: 13.4 },
  { name: "Lagos", lat: 6.52, lon: 3.38 },
  { name: "Cape Town", lat: -33.92, lon: 18.42 },
  { name: "Dubai", lat: 25.2, lon: 55.27 },
  { name: "Mumbai", lat: 19.08, lon: 72.88 },
  { name: "Dhaka", lat: 23.81, lon: 90.41 },
  { name: "Singapore", lat: 1.35, lon: 103.82 },
  { name: "Tokyo", lat: 35.68, lon: 139.69 },
  { name: "Sydney", lat: -33.87, lon: 151.21 },
];

const PALETTES = {
  dark: {
    dot: "#8f5cff",
    dotHot: "#e2d4ff",
    core: "#0c0a1c",
    rim: "#7c3aed",
    halo: "#7c3aed",
    haloStrength: 0.9,
    arc: "#c4a6ff",
    head: "#ffffff",
    marker: "#22d3ee",
    orbit: "#8b6cd6",
    orbitOpacity: 0.32,
    star: "#b7b0d8",
    starOpacity: 0.75,
  },
  light: {
    dot: "#7c3aed",
    dotHot: "#3b1580",
    core: "#f6f2ff",
    rim: "#a78bfa",
    halo: "#8b5cf6",
    haloStrength: 0.55,
    arc: "#6d28d9",
    head: "#4c1d95",
    marker: "#0891b2",
    orbit: "#8b5cf6",
    orbitOpacity: 0.4,
    star: "#8b5cf6",
    starOpacity: 0.35,
  },
};

const FOV = 40;
const DEG = Math.PI / 180;
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));
const ARC_SEGMENTS = 80;
const MAX_ARCS = 6;
const ARC_SPAWN_EVERY = 0.85; // seconds
const AUTO_SPIN = 0.07; // rad / s
const BASE_TILT = 0.32; // show a little more of the northern hemisphere
const START_LON = -30; // longitude facing the viewer at start (Atlantic)

// ---------------------------------------------------------------------------
// Shaders — every fragment shader ends with <colorspace_fragment> so the hex
// colours above render as written.
// ---------------------------------------------------------------------------

const DOT_VERTEX = /* glsl */ `
  attribute float aSize;
  attribute float aHeat;
  attribute float aPhase;
  uniform float uTime;
  uniform float uScale;
  varying float vHeat;
  varying float vFacing;
  varying float vTwinkle;
  void main() {
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    vFacing = normalize(normalMatrix * position).z;
    vHeat = aHeat;
    vTwinkle = 0.7 + 0.3 * sin(uTime * (1.2 + aHeat * 2.0) + aPhase);
    gl_PointSize = aSize * uScale / -mv.z;
    gl_Position = projectionMatrix * mv;
  }
`;

const DOT_FRAGMENT = /* glsl */ `
  uniform vec3 uColor;
  uniform vec3 uHot;
  uniform float uOpacity;
  varying float vHeat;
  varying float vFacing;
  varying float vTwinkle;
  void main() {
    float d = length(gl_PointCoord - 0.5);
    if (d > 0.5) discard;
    float disc = smoothstep(0.5, 0.2, d);
    float limb = smoothstep(-0.1, 0.6, vFacing);
    vec3 col = mix(uColor, uHot, vHeat);
    float a = disc * mix(0.25, 1.0, limb) * mix(0.55, 1.0, vHeat) * vTwinkle * uOpacity;
    gl_FragColor = vec4(col, a);
    #include <colorspace_fragment>
  }
`;

const FRESNEL_VERTEX = /* glsl */ `
  varying vec3 vNormal;
  varying vec3 vView;
  void main() {
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    vNormal = normalize(normalMatrix * normal);
    vView = normalize(-mv.xyz);
    gl_Position = projectionMatrix * mv;
  }
`;

const CORE_FRAGMENT = /* glsl */ `
  uniform vec3 uCore;
  uniform vec3 uRim;
  varying vec3 vNormal;
  varying vec3 vView;
  void main() {
    float f = pow(1.0 - max(dot(vNormal, vView), 0.0), 2.6);
    gl_FragColor = vec4(mix(uCore, uRim, f * 0.85), 1.0);
    #include <colorspace_fragment>
  }
`;

const HALO_FRAGMENT = /* glsl */ `
  uniform vec3 uColor;
  uniform float uStrength;
  varying vec3 vNormal;
  varying vec3 vView;
  void main() {
    float rim = clamp(-dot(vNormal, vView), 0.0, 1.0);
    float a = pow(rim, 2.2) * uStrength;
    gl_FragColor = vec4(uColor, a);
    #include <colorspace_fragment>
  }
`;

const GLOW_VERTEX = /* glsl */ `
  attribute float aSize;
  attribute float aAlpha;
  uniform float uScale;
  varying float vAlpha;
  void main() {
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    vAlpha = aAlpha;
    gl_PointSize = aSize * uScale / -mv.z;
    gl_Position = projectionMatrix * mv;
  }
`;

const GLOW_FRAGMENT = /* glsl */ `
  uniform vec3 uColor;
  uniform float uOpacity;
  varying float vAlpha;
  void main() {
    float d = length(gl_PointCoord - 0.5);
    if (d > 0.5) discard;
    float core = smoothstep(0.5, 0.0, d);
    gl_FragColor = vec4(uColor, pow(core, 1.6) * vAlpha * uOpacity);
    #include <colorspace_fragment>
  }
`;

const ARC_VERTEX = /* glsl */ `
  attribute float aT;
  varying float vT;
  void main() {
    vT = aT;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const ARC_FRAGMENT = /* glsl */ `
  uniform vec3 uColor;
  uniform float uHead;
  uniform float uTrail;
  uniform float uGhost;
  uniform float uOpacity;
  varying float vT;
  void main() {
    float comet = vT <= uHead ? smoothstep(uHead - uTrail, uHead, vT) : 0.0;
    float a = max(comet, uGhost) * uOpacity;
    if (a < 0.003) discard;
    gl_FragColor = vec4(uColor, a);
    #include <colorspace_fragment>
  }
`;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function latLonToVec3(lat, lon, radius = 1) {
  const phi = (90 - lat) * DEG;
  const theta = (lon + 180) * DEG;
  return new Vector3(
    -radius * Math.sin(phi) * Math.cos(theta),
    radius * Math.cos(phi),
    radius * Math.sin(phi) * Math.sin(theta),
  );
}

const easeOutCubic = (t) => 1 - Math.pow(1 - t, 3);
const easeInOut = (t) => (t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2);
const color = (hex) => new Color(hex);

function prefersReducedMotion() {
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function buildDots(count) {
  const positions = new Float32Array(count * 3);
  const sizes = new Float32Array(count);
  const heats = new Float32Array(count);
  const phases = new Float32Array(count);
  const cityVecs = CITIES.map((c) => latLonToVec3(c.lat, c.lon));
  const spacing = Math.sqrt((4 * Math.PI) / count);
  const hotCos = Math.cos(20 * DEG);
  const p = new Vector3();

  for (let i = 0; i < count; i++) {
    const y = 1 - (i / (count - 1)) * 2;
    const r = Math.sqrt(1 - y * y);
    const theta = GOLDEN_ANGLE * i;
    p.set(Math.cos(theta) * r, y, Math.sin(theta) * r);
    positions.set([p.x, p.y, p.z], i * 3);

    // "Heat": dots near a city glow brighter — where the leads are.
    let best = -1;
    for (const c of cityVecs) best = Math.max(best, p.dot(c));
    const heat = best > hotCos ? Math.pow((best - hotCos) / (1 - hotCos), 1.4) : 0;
    heats[i] = heat;
    sizes[i] = spacing * (0.26 + heat * 0.22 + Math.random() * 0.06);
    phases[i] = Math.random() * Math.PI * 2;
  }

  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new BufferAttribute(positions, 3));
  geometry.setAttribute("aSize", new BufferAttribute(sizes, 1));
  geometry.setAttribute("aHeat", new BufferAttribute(heats, 1));
  geometry.setAttribute("aPhase", new BufferAttribute(phases, 1));
  return geometry;
}

function glowMaterial(hex, opacity = 1) {
  return new ShaderMaterial({
    vertexShader: GLOW_VERTEX,
    fragmentShader: GLOW_FRAGMENT,
    uniforms: {
      uColor: { value: color(hex) },
      uOpacity: { value: opacity },
      uScale: { value: 1 },
    },
    transparent: true,
    depthWrite: false,
  });
}

function glowGeometry(count, size, alpha = 1) {
  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new BufferAttribute(new Float32Array(count * 3), 3));
  geometry.setAttribute("aSize", new BufferAttribute(new Float32Array(count).fill(size), 1));
  geometry.setAttribute("aAlpha", new BufferAttribute(new Float32Array(count).fill(alpha), 1));
  return geometry;
}

// ---------------------------------------------------------------------------
// Scene
// ---------------------------------------------------------------------------

export function createGlobe(host, options = {}) {
  const {
    theme: initialTheme = "dark",
    density = 4200,
    fit = 0.64, // globe radius as a share of half the canvas' shorter side
    interactive = true,
    onArrive,
  } = options;

  const reduced = prefersReducedMotion();
  let palette = PALETTES[initialTheme] || PALETTES.dark;

  // --- Renderer / camera ---
  const renderer = new WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
  const canvas = renderer.domElement;
  canvas.className = "globe-canvas";
  host.appendChild(canvas);

  const scene = new Scene();
  const camera = new PerspectiveCamera(FOV, 1, 0.1, 100);

  const tilt = new Group(); // parallax + vertical drag + base tilt
  const spin = new Group(); // auto-rotation + horizontal drag
  tilt.add(spin);
  scene.add(tilt);
  tilt.rotation.x = BASE_TILT;
  spin.rotation.y = -(START_LON + 90) * DEG;

  // Uniforms that depend on viewport height (point sizes in world units).
  const scaled = [];

  // --- Core sphere (occludes the far side) ---
  const coreMat = new ShaderMaterial({
    vertexShader: FRESNEL_VERTEX,
    fragmentShader: CORE_FRAGMENT,
    uniforms: { uCore: { value: color(palette.core) }, uRim: { value: color(palette.rim) } },
  });
  const core = new Mesh(new SphereGeometry(0.985, 64, 64), coreMat);
  spin.add(core);

  // --- Halo ---
  const haloMat = new ShaderMaterial({
    vertexShader: FRESNEL_VERTEX,
    fragmentShader: HALO_FRAGMENT,
    uniforms: { uColor: { value: color(palette.halo) }, uStrength: { value: palette.haloStrength } },
    side: BackSide,
    transparent: true,
    depthWrite: false,
  });
  const halo = new Mesh(new SphereGeometry(1.22, 64, 64), haloMat);
  tilt.add(halo);

  // --- Dots ---
  const dotMat = new ShaderMaterial({
    vertexShader: DOT_VERTEX,
    fragmentShader: DOT_FRAGMENT,
    uniforms: {
      uColor: { value: color(palette.dot) },
      uHot: { value: color(palette.dotHot) },
      uOpacity: { value: reduced ? 1 : 0 },
      uTime: { value: 0 },
      uScale: { value: 1 },
    },
    transparent: true,
    depthWrite: false,
  });
  scaled.push(dotMat);
  spin.add(new Points(buildDots(density), dotMat));

  // --- City markers: glowing core + pulsing ring ---
  const cityVecs = CITIES.map((c) => latLonToVec3(c.lat, c.lon, 1.003));
  const markerGeo = glowGeometry(CITIES.length, 0.06);
  cityVecs.forEach((v, i) => markerGeo.attributes.position.setXYZ(i, v.x, v.y, v.z));
  const markerMat = glowMaterial(palette.marker);
  scaled.push(markerMat);
  spin.add(new Points(markerGeo, markerMat));

  const ringGeo = new RingGeometry(0.016, 0.022, 48);
  const zAxis = new Vector3(0, 0, 1);
  const rings = cityVecs.map((v, i) => {
    const mat = new MeshBasicMaterial({
      color: palette.marker,
      transparent: true,
      depthWrite: false,
      side: DoubleSide,
    });
    const mesh = new Mesh(ringGeo, mat);
    mesh.position.copy(v);
    mesh.quaternion.setFromUnitVectors(zAxis, v.clone().normalize());
    spin.add(mesh);
    return { mesh, phase: (i / CITIES.length) * 3, burst: 0 };
  });

  // --- Orbits with a satellite each ---
  const orbits = [
    { radius: 1.34, tiltX: 1.15, tiltZ: 0.35, speed: 0.32, offset: 0 },
    { radius: 1.52, tiltX: 1.35, tiltZ: -0.5, speed: -0.22, offset: 2.1 },
  ].map((o) => {
    const pts = [];
    for (let i = 0; i < 160; i++) {
      const a = (i / 160) * Math.PI * 2;
      pts.push(new Vector3(Math.cos(a) * o.radius, Math.sin(a) * o.radius, 0));
    }
    const geo = new BufferGeometry().setFromPoints(pts);
    const mat = new LineDashedMaterial({
      color: palette.orbit,
      dashSize: 0.035,
      gapSize: 0.045,
      transparent: true,
      opacity: palette.orbitOpacity,
      depthWrite: false,
    });
    const line = new LineLoop(geo, mat);
    line.computeLineDistances();
    const group = new Group();
    group.rotation.set(o.tiltX, 0, o.tiltZ);
    group.add(line);
    const satGeo = glowGeometry(1, 0.11);
    const satMat = glowMaterial(palette.marker);
    scaled.push(satMat);
    const sat = new Points(satGeo, satMat);
    group.add(sat);
    tilt.add(group);
    return { ...o, group, line, mat, sat };
  });

  // --- Stars ---
  const STAR_COUNT = 650;
  const starGeo = glowGeometry(STAR_COUNT, 0.05);
  for (let i = 0; i < STAR_COUNT; i++) {
    const v = new Vector3().randomDirection().multiplyScalar(7 + Math.random() * 9);
    starGeo.attributes.position.setXYZ(i, v.x, v.y, v.z);
    starGeo.attributes.aSize.setX(i, 0.03 + Math.random() * 0.07);
    starGeo.attributes.aAlpha.setX(i, 0.25 + Math.random() * 0.75);
  }
  const starMat = glowMaterial(palette.star, palette.starOpacity);
  scaled.push(starMat);
  const stars = new Points(starGeo, starMat);
  scene.add(stars);

  // --- Lead arcs ---
  const arcs = [];
  const worldPos = new Vector3();

  function facing(index) {
    worldPos.copy(cityVecs[index]).applyMatrix4(spin.matrixWorld);
    return worldPos.z; // camera looks down -z from +z
  }

  function pickPair() {
    scene.updateMatrixWorld();
    const visible = CITIES.map((_, i) => i).filter((i) => facing(i) > 0.15);
    const pool = visible.length >= 3 ? visible : CITIES.map((_, i) => i);
    for (let tries = 0; tries < 20; tries++) {
      const a = pool[Math.floor(Math.random() * pool.length)];
      const b = pool[Math.floor(Math.random() * pool.length)];
      if (a === b) continue;
      const angle = cityVecs[a].angleTo(cityVecs[b]);
      if (angle > 18 * DEG && angle < 120 * DEG) return [a, b];
    }
    return null;
  }

  function spawnArc(progress = 0) {
    const pair = pickPair();
    if (!pair) return;
    const [from, to] = pair;
    const start = latLonToVec3(CITIES[from].lat, CITIES[from].lon, 1.0);
    const end = latLonToVec3(CITIES[to].lat, CITIES[to].lon, 1.0);
    const angle = start.angleTo(end);
    const lift = 1 + 0.18 + angle * 0.28;
    const c1 = start.clone().lerp(end, 0.25).normalize().multiplyScalar(lift);
    const c2 = start.clone().lerp(end, 0.75).normalize().multiplyScalar(lift);
    const curve = new CubicBezierCurve3(start, c1, c2, end);
    const points = curve.getPoints(ARC_SEGMENTS);

    const geo = new BufferGeometry().setFromPoints(points);
    const t = new Float32Array(points.length);
    for (let i = 0; i < points.length; i++) t[i] = i / (points.length - 1);
    geo.setAttribute("aT", new BufferAttribute(t, 1));

    const mat = new ShaderMaterial({
      vertexShader: ARC_VERTEX,
      fragmentShader: ARC_FRAGMENT,
      uniforms: {
        uColor: { value: color(palette.arc) },
        uHead: { value: 0 },
        uTrail: { value: 0.42 },
        uGhost: { value: 0 },
        uOpacity: { value: 1 },
      },
      transparent: true,
      depthWrite: false,
    });
    const line = new Line(geo, mat);
    spin.add(line);

    const headMat = glowMaterial(palette.head);
    headMat.uniforms.uScale.value = dotMat.uniforms.uScale.value;
    scaled.push(headMat);
    const head = new Points(glowGeometry(1, 0.075), headMat);
    spin.add(head);

    arcs.push({
      from,
      to,
      curve,
      line,
      head,
      life: progress,
      duration: 2.4 + angle * 1.1,
      arrived: false,
    });
  }

  function removeArc(arc) {
    spin.remove(arc.line, arc.head);
    arc.line.geometry.dispose();
    arc.line.material.dispose();
    arc.head.geometry.dispose();
    arc.head.material.dispose();
    scaled.splice(scaled.indexOf(arc.head.material), 1);
  }

  // --- Interaction ---
  const pointer = { x: 0, y: 0, tx: 0, ty: 0 };
  const drag = { active: false, lastX: 0, lastY: 0, velocity: 0, tiltOffset: 0 };

  const onPointerMove = (e) => {
    const rect = host.getBoundingClientRect();
    pointer.tx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
    pointer.ty = ((e.clientY - rect.top) / rect.height) * 2 - 1;
    if (drag.active) {
      const dx = e.clientX - drag.lastX;
      const dy = e.clientY - drag.lastY;
      drag.lastX = e.clientX;
      drag.lastY = e.clientY;
      spin.rotation.y += dx * 0.006;
      drag.velocity = dx * 0.006 * 60;
      drag.tiltOffset = Math.max(-0.5, Math.min(0.5, drag.tiltOffset + dy * 0.004));
      if (!running) render();
    }
  };
  const onPointerDown = (e) => {
    drag.active = true;
    drag.lastX = e.clientX;
    drag.lastY = e.clientY;
    drag.velocity = 0;
    host.classList.add("is-dragging");
    try {
      host.setPointerCapture(e.pointerId);
    } catch {
      /* pointer already released */
    }
  };
  const onPointerUp = (e) => {
    drag.active = false;
    host.classList.remove("is-dragging");
    try {
      host.releasePointerCapture(e.pointerId);
    } catch {
      /* not captured */
    }
  };
  const onPointerLeave = () => {
    pointer.tx = 0;
    pointer.ty = 0;
  };

  if (interactive) {
    host.addEventListener("pointermove", onPointerMove);
    host.addEventListener("pointerdown", onPointerDown);
    host.addEventListener("pointerup", onPointerUp);
    host.addEventListener("pointercancel", onPointerUp);
    host.addEventListener("pointerleave", onPointerLeave);
  }

  // --- Sizing ---
  function resize() {
    const width = Math.max(1, host.clientWidth);
    const height = Math.max(1, host.clientHeight);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    const tan = Math.tan((FOV / 2) * DEG);
    camera.position.z = camera.aspect >= 1 ? 1 / (fit * tan) : 1 / (fit * tan * camera.aspect);
    camera.updateProjectionMatrix();
    const scale = (height * renderer.getPixelRatio()) / (2 * tan);
    for (const mat of scaled) mat.uniforms.uScale.value = scale;
    if (!running) render();
  }

  // --- Animation ---
  let elapsed = 0;
  let spawnTimer = 0;
  let running = false;
  let raf = 0;
  let last = 0;
  let onScreen = true;
  let disposed = false;

  function update(dt) {
    elapsed += dt;
    const intro = reduced ? 1 : easeOutCubic(Math.min(elapsed / 1.6, 1));

    // Intro: the planet grows in and dots fade up while it eases into its spin.
    dotMat.uniforms.uOpacity.value = intro;
    dotMat.uniforms.uTime.value = elapsed;
    spin.scale.setScalar(0.86 + 0.14 * intro);
    halo.scale.setScalar(0.86 + 0.14 * intro);
    haloMat.uniforms.uStrength.value = palette.haloStrength * intro;

    // Spin: auto-rotation, plus inertia left over from a drag.
    if (!drag.active) {
      drag.velocity *= Math.pow(0.04, dt);
      spin.rotation.y -= (AUTO_SPIN + (1 - intro) * 0.9) * dt;
      spin.rotation.y += drag.velocity * dt;
      drag.tiltOffset *= Math.pow(0.25, dt);
    }

    // Parallax tilt toward the pointer.
    pointer.x += (pointer.tx - pointer.x) * Math.min(1, dt * 3);
    pointer.y += (pointer.ty - pointer.y) * Math.min(1, dt * 3);
    tilt.rotation.x = BASE_TILT + pointer.y * 0.12 + drag.tiltOffset;
    tilt.rotation.y = pointer.x * 0.18;

    stars.rotation.y += dt * 0.008;
    stars.rotation.x += dt * 0.003;

    for (const o of orbits) {
      const a = elapsed * o.speed + o.offset;
      o.sat.position.set(Math.cos(a) * o.radius, Math.sin(a) * o.radius, 0);
      o.group.rotation.z += dt * o.speed * 0.15;
    }

    // Rings: a slow idle pulse; a bigger burst when a lead lands.
    for (const ring of rings) {
      const cycle = ((elapsed + ring.phase) % 3) / 3;
      ring.burst = Math.max(0, ring.burst - dt * 0.7);
      const idle = 1 + cycle * 1.6;
      const burst = ring.burst > 0 ? 1 + (1 - ring.burst) * 4.5 : 0;
      const scale = Math.max(idle, burst);
      ring.mesh.scale.setScalar(scale * intro);
      ring.mesh.material.opacity = Math.max((1 - cycle) * 0.55, ring.burst * 0.95) * intro;
    }

    // Arcs: spawn, advance, land, retire.
    spawnTimer += dt;
    if (intro > 0.6 && spawnTimer > ARC_SPAWN_EVERY && arcs.length < MAX_ARCS) {
      spawnTimer = 0;
      spawnArc();
    }
    for (let i = arcs.length - 1; i >= 0; i--) {
      const arc = arcs[i];
      arc.life += dt / arc.duration;
      const trail = arc.line.material.uniforms.uTrail.value;
      const head = easeInOut(Math.min(arc.life, 1)) * (1 + trail);
      arc.line.material.uniforms.uHead.value = head;
      arc.line.material.uniforms.uGhost.value = 0.16 * Math.sin(Math.PI * Math.min(arc.life, 1));

      const tip = Math.min(head, 1);
      arc.head.position.copy(arc.curve.getPoint(tip));
      arc.head.material.uniforms.uOpacity.value = head <= 1 ? 1 : 0;

      if (!arc.arrived && head >= 1) {
        arc.arrived = true;
        rings[arc.to].burst = 1;
        if (onArrive && facing(arc.to) > 0) {
          onArrive({ city: CITIES[arc.to].name, from: CITIES[arc.from].name });
        }
      }
      if (arc.life >= 1) {
        removeArc(arc);
        arcs.splice(i, 1);
      }
    }
  }

  function render() {
    if (disposed) return;
    renderer.render(scene, camera);
  }

  function frame(now) {
    const dt = Math.min((now - last) / 1000, 0.05);
    last = now;
    update(dt);
    render();
    raf = requestAnimationFrame(frame);
  }

  function start() {
    if (running || reduced || disposed || !onScreen || document.hidden) return;
    running = true;
    last = performance.now();
    raf = requestAnimationFrame(frame);
  }

  function stop() {
    running = false;
    cancelAnimationFrame(raf);
  }

  // Reduced motion: lay out a few arcs mid-flight and draw one still frame.
  if (reduced) {
    scene.updateMatrixWorld();
    for (let i = 0; i < 4; i++) spawnArc(0.35 + i * 0.12);
    update(0);
  }

  const resizeObserver = new ResizeObserver(resize);
  resizeObserver.observe(host);
  const intersection = new IntersectionObserver(([entry]) => {
    onScreen = entry.isIntersecting;
    if (onScreen) start();
    else stop();
  });
  intersection.observe(host);
  const onVisibility = () => (document.hidden ? stop() : start());
  document.addEventListener("visibilitychange", onVisibility);

  resize();
  start();

  return {
    setTheme(theme) {
      palette = PALETTES[theme] || PALETTES.dark;
      coreMat.uniforms.uCore.value.set(palette.core);
      coreMat.uniforms.uRim.value.set(palette.rim);
      haloMat.uniforms.uColor.value.set(palette.halo);
      haloMat.uniforms.uStrength.value = palette.haloStrength;
      dotMat.uniforms.uColor.value.set(palette.dot);
      dotMat.uniforms.uHot.value.set(palette.dotHot);
      markerMat.uniforms.uColor.value.set(palette.marker);
      for (const ring of rings) ring.mesh.material.color.set(palette.marker);
      for (const o of orbits) {
        o.mat.color.set(palette.orbit);
        o.mat.opacity = palette.orbitOpacity;
        o.sat.material.uniforms.uColor.value.set(palette.marker);
      }
      starMat.uniforms.uColor.value.set(palette.star);
      starMat.uniforms.uOpacity.value = palette.starOpacity;
      for (const arc of arcs) {
        arc.line.material.uniforms.uColor.value.set(palette.arc);
        arc.head.material.uniforms.uColor.value.set(palette.head);
      }
      if (!running) render();
    },

    dispose() {
      disposed = true;
      stop();
      resizeObserver.disconnect();
      intersection.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
      if (interactive) {
        host.removeEventListener("pointermove", onPointerMove);
        host.removeEventListener("pointerdown", onPointerDown);
        host.removeEventListener("pointerup", onPointerUp);
        host.removeEventListener("pointercancel", onPointerUp);
        host.removeEventListener("pointerleave", onPointerLeave);
      }
      scene.traverse((obj) => {
        obj.geometry?.dispose();
        const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
        mats.forEach((m) => m?.dispose());
      });
      renderer.dispose();
      renderer.forceContextLoss();
      canvas.remove();
    },
  };
}
