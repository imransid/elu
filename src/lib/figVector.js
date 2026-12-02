/**
 * figVector.js — pure helpers for turning Figma .fig node data into SVG.
 * No dependencies. Safe to import anywhere (Node or browser).
 *
 * Verified against a real .fig (commandsBlob opcodes 0x01/0x02/0x04/0x03/0x00,
 * little-endian f32). Every decoder fails safe: bad bytes -> empty/partial, never throws.
 */

const r3 = n => Math.round(n * 100) / 100;

/* ---------------- geometry ---------------- */

/** Figma flattened path blob -> SVG path "d". Opcodes: 01 M, 02 L, 04 C, 03 Z, 00 subpath-sep. */
export function decodeCommandsBlob(bytes) {
  if (!bytes || !bytes.byteLength) return '';
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let o = 0, d = '';
  const f = () => { const v = dv.getFloat32(o, true); o += 4; return r3(v); };
  while (o < bytes.byteLength) {
    const op = dv.getUint8(o++);
    if (op === 0x01) d += `M${f()} ${f()} `;
    else if (op === 0x02) d += `L${f()} ${f()} `;
    else if (op === 0x04) d += `C${f()} ${f()} ${f()} ${f()} ${f()} ${f()} `;
    else if (op === 0x03) d += 'Z ';
    else if (op === 0x00) { /* subpath boundary */ }
    else break; // unknown -> stop, never run away
  }
  return d.trim();
}

/** Fallback when a node only has a vector network blob (no flattened fillGeometry). */
export function decodeVectorNetworkBlob(bytes) {
  if (!bytes || bytes.byteLength < 12) return '';
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let o = 0;
  const u32 = () => { const v = dv.getUint32(o, true); o += 4; return v; };
  const f32 = () => { const v = dv.getFloat32(o, true); o += 4; return v; };
  const vCount = u32(), sCount = u32(); u32();
  const verts = [];
  for (let i = 0; i < vCount; i++) { u32(); verts.push({ x: f32(), y: f32() }); }
  let d = '';
  for (let i = 0; i < sCount; i++) {
    u32(); const a = u32(); const t1x = f32(), t1y = f32(); const b = u32(); const t2x = f32(), t2y = f32();
    const p0 = verts[a], p1 = verts[b]; if (!p0 || !p1) continue;
    d += `M${r3(p0.x)} ${r3(p0.y)} `;
    if (t1x || t1y || t2x || t2y)
      d += `C${r3(p0.x + t1x)} ${r3(p0.y + t1y)} ${r3(p1.x + t2x)} ${r3(p1.y + t2y)} ${r3(p1.x)} ${r3(p1.y)} `;
    else d += `L${r3(p1.x)} ${r3(p1.y)} `;
  }
  return d.trim();
}

/** Synthesize a path for shapes that have no commandsBlob (robustness only). */
export function synthesizeShape(node) {
  const w = node.size?.x ?? 0, h = node.size?.y ?? 0, K = 0.5522847498;
  if (node.type === 'ELLIPSE') {
    const rx = w / 2, ry = h / 2, cx = rx, cy = ry, ox = rx * K, oy = ry * K;
    return `M${r3(cx)} 0 C${r3(cx + ox)} 0 ${r3(w)} ${r3(cy - oy)} ${r3(w)} ${r3(cy)} `
      + `C${r3(w)} ${r3(cy + oy)} ${r3(cx + ox)} ${r3(h)} ${r3(cx)} ${r3(h)} `
      + `C${r3(cx - ox)} ${r3(h)} 0 ${r3(cy + oy)} 0 ${r3(cy)} C0 ${r3(cy - oy)} ${r3(cx - ox)} 0 ${r3(cx)} 0 Z`;
  }
  if (node.type === 'LINE') return `M0 0 L${r3(w)} 0`;
  if (node.type === 'STAR' || node.type === 'REGULAR_POLYGON') {
    const n = Math.max(3, node.count ?? 3), inner = node.type === 'STAR' ? (node.starInnerScale ?? 0.5) : 1;
    const cx = w / 2, cy = h / 2, total = node.type === 'STAR' ? n * 2 : n, pts = [];
    for (let i = 0; i < total; i++) {
      const rad = node.type === 'STAR' && i % 2 ? inner : 1, a = -Math.PI / 2 + (i * 2 * Math.PI) / total;
      pts.push(`${i ? 'L' : 'M'}${r3(cx + Math.cos(a) * cx * rad)} ${r3(cy + Math.sin(a) * cy * rad)}`);
    }
    return pts.join(' ') + ' Z';
  }
  const rad = node.rectangleCornerRadii || [node.cornerRadius || 0, node.cornerRadius || 0, node.cornerRadius || 0, node.cornerRadius || 0];
  const [tl, tr, br, bl] = rad, c = v => v * (1 - K);
  if (!tl && !tr && !br && !bl) return `M0 0 L${r3(w)} 0 L${r3(w)} ${r3(h)} L0 ${r3(h)} Z`;
  return `M${r3(tl)} 0 L${r3(w - tr)} 0 C${r3(w - c(tr))} 0 ${r3(w)} ${r3(c(tr))} ${r3(w)} ${r3(tr)} `
    + `L${r3(w)} ${r3(h - br)} C${r3(w)} ${r3(h - c(br))} ${r3(w - c(br))} ${r3(h)} ${r3(w - br)} ${r3(h)} `
    + `L${r3(bl)} ${r3(h)} C${r3(c(bl))} ${r3(h)} 0 ${r3(h - c(bl))} 0 ${r3(h - bl)} `
    + `L0 ${r3(tl)} C0 ${r3(c(tl))} ${r3(c(tl))} 0 ${r3(tl)} 0 Z`;
}

/* ---------------- matrix + color ---------------- */

export function invertMatrix(t) {
  const det = t.m00 * t.m11 - t.m01 * t.m10 || 1e-6;
  const i00 = t.m11 / det, i01 = -t.m01 / det, i10 = -t.m10 / det, i11 = t.m00 / det;
  return { m00: i00, m01: i01, m02: -(i00 * t.m02 + i01 * t.m12), m10: i10, m11: i11, m12: -(i10 * t.m02 + i11 * t.m12) };
}
export const applyMatrix = (t, x, y) => [t.m00 * x + t.m01 * y + t.m02, t.m10 * x + t.m11 * y + t.m12];
/** Figma {m00..m12} -> SVG matrix(a b c d e f). */
export const figToSvgMatrix = t =>
  `matrix(${r3(t.m00)},${r3(t.m10)},${r3(t.m01)},${r3(t.m11)},${r3(t.m02)},${r3(t.m12)})`;

export const colorToCss = c => `rgb(${Math.round(c.r * 255)},${Math.round(c.g * 255)},${Math.round(c.b * 255)})`;

/**
 * Resolve a Figma paint to an SVG fill.
 * @param paint  a fillPaints[] / strokePaints[] entry (NOT type IMAGE — handle images in the renderer)
 * @param pushDef  fn(svgDefString, id) -> call to register a <linearGradient>/<radialGradient>
 * @returns { fill, opacity }
 */
let _gid = 0;
export function paintToFill(paint, pushDef) {
  if (!paint || paint.visible === false) return { fill: 'none', opacity: 0 };
  const o = paint.opacity == null ? 1 : paint.opacity;
  if (paint.type === 'SOLID')
    return { fill: colorToCss(paint.color), opacity: (paint.color.a == null ? 1 : paint.color.a) * o };
  if (paint.type === 'GRADIENT_LINEAR' || paint.type === 'GRADIENT_RADIAL') {
    const id = 'grad' + (_gid++), it = invertMatrix(paint.transform);
    const stops = (paint.stops || []).map(s =>
      `<stop offset="${r3(Math.max(0, Math.min(1, s.position)))}" stop-color="${colorToCss(s.color)}" stop-opacity="${s.color.a == null ? 1 : s.color.a}"/>`).join('');
    if (paint.type === 'GRADIENT_LINEAR') {
      const [x1, y1] = applyMatrix(it, 0, 0), [x2, y2] = applyMatrix(it, 1, 0);
      pushDef(`<linearGradient id="${id}" gradientUnits="objectBoundingBox" x1="${r3(x1)}" y1="${r3(y1)}" x2="${r3(x2)}" y2="${r3(y2)}">${stops}</linearGradient>`, id);
    } else {
      const [cx, cy] = applyMatrix(it, 0.5, 0.5), [ex, ey] = applyMatrix(it, 1, 0.5);
      const rr = Math.hypot(ex - cx, ey - cy) || 0.5;
      pushDef(`<radialGradient id="${id}" gradientUnits="objectBoundingBox" cx="${r3(cx)}" cy="${r3(cy)}" r="${r3(rr)}">${stops}</radialGradient>`, id);
    }
    return { fill: `url(#${id})`, opacity: o };
  }
  // angular/diamond etc -> approximate with first stop
  const s = paint.stops?.[0]?.color || paint.color || { r: 0.5, g: 0.5, b: 0.5, a: 1 };
  return { fill: colorToCss(s), opacity: (s.a == null ? 1 : s.a) * o };
}

/** Should this node be drawn as SVG geometry (vs a plain solid <View>/<div>)? */
export function isVectorLike(node) {
  if (node.fillGeometry?.length || node.strokeGeometry?.length) return true;
  if (node.vectorData?.vectorNetworkBlob != null) return true;
  if (['VECTOR', 'BOOLEAN_OPERATION', 'STAR', 'LINE', 'REGULAR_POLYGON', 'ELLIPSE'].includes(node.type)) return true;
  return (node.fillPaints || []).some(p => p.type?.startsWith('GRADIENT'));
}

export const round2 = r3;
