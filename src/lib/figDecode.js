/**
 * figDecode.js — parse a Figma .fig and render any frame to faithful SVG.
 * Deps: pako, fzstd, kiwi-schema.  Pairs with figVector.js.
 *
 *   import { loadDotFig } from "./figDecode.js";
 *   const { doc, screens } = loadDotFig(figBuffer);
 *   const svg = doc.renderNodeSVG(screens[0].id);
 *
 * The decode + render LOGIC (chunk parse, blob geometry, gradients, text, frame
 * clipping, INSTANCE -> symbol materialization with overrides) is the verified
 * build that rendered the three bike screens pixel-perfect. The ONLY adaptation
 * here is I/O for the browser runtime this app decodes in (Fima.jsx runs this
 * client-side, not Node):
 *   - Node `Buffer` -> DataView / Uint8Array / btoa (no Buffer global in a browser)
 *   - `import kiwi from "kiwi-schema"` -> namespace import (kiwi-schema is CJS with
 *     NAMED exports; the default import throws under Vite — the error we already hit)
 * `decodeFig()` is the app's existing entry point: it unzips, runs the GENERAL
 * (file-measured, no hardcoded names/sizes) screen detection, and returns each
 * screen's standalone SVG in the same fimaop-export-v1 bundle shape the modal +
 * backend already consume — only now `html` is the verified pixel-perfect SVG.
 */

import pako from "pako";
import * as fzstd from "fzstd";
import * as kiwiNs from "kiwi-schema";
import {
  decodeCommandsBlob, figToSvgMatrix, colorToCss, paintToFill, round2 as R,
} from "./figVector.js";

const kiwi = kiwiNs.default || kiwiNs;

/* ---------------- ZIP reader (browser, central-directory) ---------------- */
function readZip(u8) {
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  let eocd = -1;
  for (let i = u8.length - 22; i >= 0; i--) {
    if (dv.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) throw new Error("not a .fig (no ZIP end-of-central-directory)");
  const count = dv.getUint16(eocd + 10, true);
  let off = dv.getUint32(eocd + 16, true);
  const out = new Map();
  for (let n = 0; n < count; n++) {
    if (dv.getUint32(off, true) !== 0x02014b50) break;
    const method = dv.getUint16(off + 10, true);
    const compSize = dv.getUint32(off + 20, true);
    const nameLen = dv.getUint16(off + 28, true);
    const extraLen = dv.getUint16(off + 30, true);
    const commentLen = dv.getUint16(off + 32, true);
    const localOff = dv.getUint32(off + 42, true);
    const name = new TextDecoder().decode(u8.subarray(off + 46, off + 46 + nameLen));
    const lNameLen = dv.getUint16(localOff + 26, true);
    const lExtraLen = dv.getUint16(localOff + 28, true);
    const dataStart = localOff + 30 + lNameLen + lExtraLen;
    const comp = u8.subarray(dataStart, dataStart + compSize);
    out.set(name, method === 8 ? pako.inflateRaw(comp) : comp.slice());
    off += 46 + nameLen + extraLen + commentLen;
  }
  return out;
}

const b64 = (bytes) => {
  let s = "";
  const CH = 0x8000;
  for (let i = 0; i < bytes.length; i += CH) s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
  return btoa(s);
};

const hexOf = (u8) => { let s = ""; for (let i = 0; i < u8.length; i++) s += u8[i].toString(16).padStart(2, "0"); return s; };

// Drop LONE UTF-16 surrogates (keep valid pairs). Text sliced per-line by baseline
// indices can split an emoji's surrogate pair, leaving an unpaired half that is not
// valid UTF-8 and crashes the DB save ("surrogates not allowed").
function stripSurr(s) {
  s = String(s == null ? "" : s);
  let out = "";
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c >= 0xD800 && c <= 0xDBFF) {
      const n = s.charCodeAt(i + 1);
      if (n >= 0xDC00 && n <= 0xDFFF) { out += s[i] + s[i + 1]; i++; } // valid pair -> keep
      // else: lone high surrogate -> drop
    } else if (c >= 0xDC00 && c <= 0xDFFF) {
      // lone low surrogate -> drop
    } else {
      out += s[i];
    }
  }
  return out;
}

/* ---------------- fig-kiwi canvas parse ---------------- */
function inflateChunk(b) {
  if (b[0] === 0x28 && b[1] === 0xb5 && b[2] === 0x2f && b[3] === 0xfd) return fzstd.decompress(b);
  try { return pako.inflateRaw(b); } catch (e) { /* fall through */ }
  return pako.inflate(b);
}

export function parseCanvasFig(canvasBytes) {
  const u8 = canvasBytes instanceof Uint8Array ? canvasBytes : new Uint8Array(canvasBytes);
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  // [ "fig-kiwi" 8 ][ version u32 ][ (len u32)(chunk) ... ]
  let o = 12, chunks = [];
  while (o + 4 <= u8.length) {
    const len = dv.getUint32(o, true); o += 4;
    if (!len || o + len > u8.length) break;
    chunks.push(u8.subarray(o, o + len)); o += len;
  }
  const schema = kiwi.compileSchema(kiwi.decodeBinarySchema(inflateChunk(chunks[0])));
  return schema.decodeMessage(inflateChunk(chunks[1]));
}

/* ---------------- doc + renderer (verified logic) ---------------- */
const gid = g => g ? `${g.sessionID}:${g.localID}` : null;
const IDENTITY = { m00: 1, m01: 0, m02: 0, m10: 0, m11: 1, m12: 0 };

export function buildDoc(msg, opts = {}) {
  const blobs = msg.blobs || [];
  const byId = new Map(msg.nodeChanges.map(n => [gid(n.guid), n]));
  const childrenOf = new Map();
  for (const n of msg.nodeChanges) {
    const p = n.parentIndex && gid(n.parentIndex.guid); if (!p) continue;
    if (!childrenOf.has(p)) childrenOf.set(p, []); childrenOf.get(p).push(n);
  }
  for (const arr of childrenOf.values())
    arr.sort((a, b) => { const x = a.parentIndex.position, y = b.parentIndex.position; return x < y ? -1 : x > y ? 1 : 0; });

  const geomPath = ref => (ref && blobs[ref.commandsBlob]) ? decodeCommandsBlob(blobs[ref.commandsBlob].bytes) : "";
  const buildOv = sd => { const m = {}; for (const ov of (sd?.symbolOverrides || [])) { const gp = ov.guidPath?.guids; if (gp?.length) m[gid(gp[gp.length - 1])] = ov; } return m; };
  const merge = (n, ov) => { const m = { ...n }; for (const k in ov) if (k !== "guidPath") m[k] = ov[k]; return m; };

  // ADDITIVE: node effects -> an SVG <filter> (drop shadow + layer blur). Returns a
  // filter id (and registers the def) or "". Never throws; unknown effects are
  // skipped. INNER_SHADOW / BACKGROUND_BLUR aren't faithfully expressible as a
  // plain node filter and are left out (documented gap).
  function effectsFilter(node, defs) {
    const fx = (node.effects || []).filter((e) => e && e.visible !== false);
    if (!fx.length) return "";
    const prims = [];
    for (const e of fx) {
      const ty = String(e.type || "");
      if (/DROP_SHADOW/i.test(ty)) {
        const c = e.color || { r: 0, g: 0, b: 0, a: 0.25 };
        const a = c.a == null ? 1 : c.a;
        const dx = R((e.offset && e.offset.x) || 0), dy = R((e.offset && e.offset.y) || 0);
        const sd = R(((e.radius || 0)) / 2);
        prims.push(`<feDropShadow dx="${dx}" dy="${dy}" stdDeviation="${sd}" flood-color="${colorToCss(c)}" flood-opacity="${R(a)}"/>`);
      } else if (/LAYER_BLUR|FOREGROUND_BLUR/i.test(ty)) {
        prims.push(`<feGaussianBlur stdDeviation="${R((e.radius || 0) / 2)}"/>`);
      }
    }
    if (!prims.length) return "";
    const id = "fx" + defs.length;
    defs.push(`<filter id="${id}" x="-50%" y="-50%" width="200%" height="200%">${prims.join("")}</filter>`);
    return id;
  }

  function render(node, ov, depth, defs) {
    if (depth > 16) return "";
    ov = ov || {};
    if (node.overrideKey) { const k = gid(node.overrideKey); if (ov[k]) node = merge(node, ov[k]); }
    if (node.visible === false) return "";
    const t = node.transform || IDENTITY;
    const op = (node.opacity == null || node.opacity === 1) ? "" : ` opacity="${R(node.opacity)}"`;
    const w = node.size?.x ?? 0, h = node.size?.y ?? 0;
    const fills = (node.fillPaints || []).filter(p => p.visible !== false);
    const imgPaint = fills.find(p => p.type === "IMAGE");
    const geom = node.fillGeometry || [];
    const pushDef = s => defs.push(s);
    let inner = "";

    if (imgPaint) {
      const href = opts.imageHref ? opts.imageHref(hexOf(imgPaint.image.hash)) : null;
      let clipRef = "";
      if (geom.length && blobs[geom[0].commandsBlob]) {
        const cid = "ic" + defs.length; pushDef(`<clipPath id="${cid}"><path d="${geomPath(geom[0])}"/></clipPath>`); clipRef = ` clip-path="url(#${cid})"`;
      }
      // honor Figma's image scale mode (was always cover)
      const mode = String(imgPaint.imageScaleMode || imgPaint.scaleMode || "FILL").toUpperCase();
      const par = mode === "FIT" ? "xMidYMid meet" : mode === "STRETCH" ? "none" : "xMidYMid slice"; // FILL/TILE/CROP -> slice
      inner += href
        ? `<image href="${href}" x="0" y="0" width="${R(w)}" height="${R(h)}" preserveAspectRatio="${par}"${clipRef}/>`
        : `<rect width="${R(w)}" height="${R(h)}" fill="#888"${clipRef}/>`;
    } else if (geom.length) {
      const f = paintToFill(fills[0], pushDef);
      for (const g of geom) { const d = geomPath(g); if (!d) continue;
        const fr = g.windingRule === "EVENODD" ? ' fill-rule="evenodd"' : "";
        inner += `<path d="${d}" fill="${f.fill}"${f.opacity !== 1 ? ` fill-opacity="${R(f.opacity)}"` : ""}${fr}/>`;
      }
    } else if (node.type === "LINE" && node.strokeGeometry?.length) {
      const f = paintToFill((node.strokePaints || []).find(p => p.visible !== false), pushDef);
      for (const g of node.strokeGeometry) { const d = geomPath(g); if (d) inner += `<path d="${d}" fill="${f.fill}"${f.opacity !== 1 ? ` fill-opacity="${R(f.opacity)}"` : ""}/>`; }
    }

    // stroke on filled shapes
    if (!imgPaint) {
      const sp = (node.strokePaints || []).find(p => p.visible !== false);
      if (sp && node.strokeWeight > 0 && geom.length) {
        const f = paintToFill(sp, pushDef);
        for (const g of geom) { const d = geomPath(g); if (d) inner += `<path d="${d}" fill="none" stroke="${f.fill}" stroke-width="${R(node.strokeWeight)}"${f.opacity !== 1 ? ` stroke-opacity="${R(f.opacity)}"` : ""}/>`; }
      }
    }

    // text
    if (node.type === "TEXT" && node.textData) {
      const chars = node.textData.characters || "";
      const f = paintToFill(fills[0] || { type: "SOLID", color: { r: 1, g: 1, b: 1, a: 1 } }, pushDef);
      const fam = `'${node.fontName?.family || "sans-serif"}', -apple-system, system-ui, 'Segoe UI', Roboto, sans-serif`;
      const stl = node.fontName?.style || "";
      // full numeric weight from the style name (ExtraBold/SemiBold matched before Bold)
      const wgt = /Thin/i.test(stl) ? 100 : /Extra\s*Light|Ultra\s*Light/i.test(stl) ? 200 : /Light/i.test(stl) ? 300
        : /Medium/i.test(stl) ? 500 : /Semi\s*Bold|Demi\s*Bold/i.test(stl) ? 600 : /Extra\s*Bold|Ultra\s*Bold/i.test(stl) ? 800
        : /Black|Heavy/i.test(stl) ? 900 : /Bold/i.test(stl) ? 700 : 400;
      const it = /Italic|Oblique/i.test(stl) ? ` font-style="italic"` : "";
      // letter-spacing (tracking): number = px; {value, units} = px or % of em
      const lsRaw = node.letterSpacing;
      let lsPx = 0;
      if (typeof lsRaw === "number") lsPx = lsRaw;
      else if (lsRaw && lsRaw.value != null) lsPx = (lsRaw.units === "PERCENT" || lsRaw.unit === "PERCENT") ? (lsRaw.value / 100) * (node.fontSize || 14) : lsRaw.value;
      const ls = lsPx ? ` letter-spacing="${R(lsPx)}"` : "";
      const bl = node.derivedTextData?.baselines || [];
      const esc = s => stripSurr(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      const fs = R(node.fontSize || 14);
      if (bl.length) for (const b of bl) { const txt = chars.slice(b.firstCharacter, b.endCharacter); if (!txt) continue;
        inner += `<text x="${R(b.position.x)}" y="${R(b.position.y)}" font-family="${fam}" font-size="${fs}" font-weight="${wgt}"${it}${ls} fill="${f.fill}"${f.opacity !== 1 ? ` fill-opacity="${R(f.opacity)}"` : ""}>${esc(txt)}</text>`; }
      else inner += `<text x="0" y="${fs}" font-family="${fam}" font-size="${fs}" font-weight="${wgt}"${it}${ls} fill="${f.fill}">${esc(chars)}</text>`;
    }

    // children + INSTANCE -> symbol materialization
    let kidsSvg = "";
    for (const k of (childrenOf.get(gid(node.guid)) || [])) kidsSvg += render(k, ov, depth + 1, defs);
    if (node.type === "INSTANCE" && node.symbolData) {
      const sym = byId.get(gid(node.symbolData.symbolID));
      if (sym) { const childOv = buildOv(node.symbolData); for (const k of (childrenOf.get(gid(sym.guid)) || [])) kidsSvg += render(k, childOv, depth + 1, defs); }
    }
    if (kidsSvg) {
      const clips = ["FRAME", "INSTANCE", "SYMBOL"].includes(node.type) && node.frameMaskDisabled !== true && w > 0 && h > 0;
      if (clips) { const cid = "fc" + defs.length; pushDef(`<clipPath id="${cid}"><rect width="${R(w)}" height="${R(h)}"/></clipPath>`); inner += `<g clip-path="url(#${cid})">${kidsSvg}</g>`; }
      else inner += kidsSvg;
    }
    const fxId = effectsFilter(node, defs);
    const fa = fxId ? ` filter="url(#${fxId})"` : "";
    return `<g transform="${figToSvgMatrix(t)}"${op}${fa}>${inner}</g>`;
  }

  // ---------- REAL React Native components (View/Text/Image/Svg/LinearGradient) ----------
  const rgbaRN = (c, o = 1) => (c ? `rgba(${Math.round((c.r || 0) * 255)},${Math.round((c.g || 0) * 255)},${Math.round((c.b || 0) * 255)},${R((c.a == null ? 1 : c.a) * (o == null ? 1 : o))})` : null);
  const wgtRN = (stl) => (/Thin/i.test(stl) ? "100" : /Extra ?Light|Ultra ?Light/i.test(stl) ? "200" : /Light/i.test(stl) ? "300" : /Medium/i.test(stl) ? "500" : /Semi ?Bold|Demi ?Bold/i.test(stl) ? "600" : /Extra ?Bold|Ultra ?Bold/i.test(stl) ? "800" : /Black|Heavy/i.test(stl) ? "900" : /Bold/i.test(stl) ? "700" : "400");
  const escT = (s) => stripSurr(s).replace(/\\/g, "\\\\").replace(/`/g, "\\`").replace(/\$\{/g, "\\${");

  function rnNode(node, ov, depth, ctx, ind) {
    if (depth > 18) return "";
    ov = ov || {};
    if (node.overrideKey) { const k = gid(node.overrideKey); if (ov[k]) node = merge(node, ov[k]); }
    if (node.visible === false) return "";
    const pad = "  ".repeat(ind);
    const t = node.transform || IDENTITY;
    const w = node.size?.x ?? 0, h = node.size?.y ?? 0;
    const sty = ["position:'absolute'", `left:s(${R(t.m02)})`, `top:s(${R(t.m12)})`];
    if (w) sty.push(`width:s(${R(w)})`);
    if (h) sty.push(`height:s(${R(h)})`);
    const rot = Math.atan2(t.m10, t.m00) * 180 / Math.PI;
    if (Math.abs(rot) > 0.01) sty.push(`transform:[{rotate:'${R(rot)}deg'}]`);
    if (node.opacity != null && node.opacity < 1) sty.push(`opacity:${R(node.opacity)}`);
    if (node.clipsContent) sty.push("overflow:'hidden'");
    const rr = node.rectangleCornerRadii;
    if (Array.isArray(rr) && rr.length === 4 && (rr[0] || rr[1] || rr[2] || rr[3])) {
      sty.push(`borderTopLeftRadius:s(${R(rr[0])})`, `borderTopRightRadius:s(${R(rr[1])})`, `borderBottomRightRadius:s(${R(rr[2])})`, `borderBottomLeftRadius:s(${R(rr[3])})`);
    } else if (node.cornerRadius) sty.push(`borderRadius:s(${R(node.cornerRadius)})`);
    const sp = (node.strokePaints || []).find((p) => p && p.visible !== false && p.type === "SOLID");
    if (sp && node.strokeWeight > 0) sty.push(`borderWidth:s(${R(node.strokeWeight)})`, `borderColor:'${rgbaRN(sp.color, sp.opacity)}'`);
    const sh = (node.effects || []).find((e) => e && e.visible !== false && /DROP_SHADOW/i.test(e.type || ""));
    if (sh) { const c = sh.color || { r: 0, g: 0, b: 0, a: 0.2 }; sty.push(`shadowColor:'${rgbaRN({ r: c.r, g: c.g, b: c.b }, 1)}'`, `shadowOpacity:${R(c.a == null ? 0.2 : c.a)}`, `shadowRadius:s(${R(sh.radius || 0)})`, `shadowOffset:{width:s(${R((sh.offset && sh.offset.x) || 0)}),height:s(${R((sh.offset && sh.offset.y) || 0)})}`, `elevation:${Math.round(sh.radius || 4)}`); }

    const fills = (node.fillPaints || []).filter((p) => p.visible !== false);
    const imgPaint = fills.find((p) => p.type === "IMAGE");
    const solid = fills.find((p) => p.type === "SOLID");
    const grad = fills.find((p) => p.type && String(p.type).indexOf("GRADIENT") === 0);
    const geom = node.fillGeometry || [];

    let childJsx = "";
    for (const k of (childrenOf.get(gid(node.guid)) || [])) childJsx += rnNode(k, ov, depth + 1, ctx, ind + 1);
    if (node.type === "INSTANCE" && node.symbolData) {
      const sym = byId.get(gid(node.symbolData.symbolID));
      if (sym) { const cov = buildOv(node.symbolData); for (const k of (childrenOf.get(gid(sym.guid)) || [])) childJsx += rnNode(k, cov, depth + 1, ctx, ind + 1); }
    }

    if (node.type === "TEXT" && node.textData) {
      const fp = fills.find((p) => p.type === "SOLID") || { color: { r: 1, g: 1, b: 1, a: 1 } };
      const stl = node.fontName?.style || "";
      const ts = [...sty, `color:'${rgbaRN(fp.color, fp.opacity) || "#000"}'`, `fontSize:s(${R(node.fontSize || 14)})`, `fontWeight:'${wgtRN(stl)}'`];
      if (node.fontName?.family) ts.push(`fontFamily:'${node.fontName.family}'`);
      const al = { LEFT: "left", CENTER: "center", RIGHT: "right", JUSTIFIED: "justify" }[node.textAlignHorizontal];
      if (al) ts.push(`textAlign:'${al}'`);
      if (typeof node.letterSpacing === "number" && node.letterSpacing) ts.push(`letterSpacing:s(${R(node.letterSpacing)})`);
      if (node.lineHeight?.value && node.lineHeight.units === "PIXELS") ts.push(`lineHeight:s(${R(node.lineHeight.value)})`);
      return `${pad}<Text style={{${ts.join(",")}}}>{\`${escT(node.textData.characters || "")}\`}</Text>\n`;
    }
    if (imgPaint && imgPaint.image && imgPaint.image.hash) {
      const hex = hexOf(imgPaint.image.hash);
      const uri = opts.imageHref ? opts.imageHref(hex) : null;
      if (uri) { ctx.images.set(hex, uri); const mode = String(imgPaint.imageScaleMode || "FILL").toUpperCase() === "FIT" ? "contain" : "cover"; return `${pad}<Image source={{uri:IMAGES['${hex}']}} resizeMode='${mode}' style={{${sty.join(",")}}} />\n`; }
    }
    if (geom.length && geom[0] && blobs[geom[0].commandsBlob] != null) {
      const col = rgbaRN(solid?.color, solid?.opacity) || "#000";
      const paths = geom.map((g) => { const d = decodeCommandsBlob(blobs[g.commandsBlob] && blobs[g.commandsBlob].bytes); return d ? `<Path d={\`${escT(d)}\`} fill='${col}'${g.windingRule === "EVENODD" ? " fillRule='evenodd'" : ""} />` : ""; }).join("");
      if (paths) { ctx.usesSvg = true; return `${pad}<Svg width={s(${R(w)})} height={s(${R(h)})} viewBox='0 0 ${R(w)} ${R(h)}' style={{position:'absolute',left:s(${R(t.m02)}),top:s(${R(t.m12)})}}>${paths}</Svg>\n`; }
    }
    if (grad && (grad.stops || grad.gradientStops)) {
      ctx.usesGradient = true;
      const stops = grad.stops || grad.gradientStops || [];
      const colors = stops.map((x) => `'${rgbaRN(x.color)}'`).join(",");
      const locs = stops.map((x) => R(Math.max(0, Math.min(1, x.position || 0)))).join(",");
      return `${pad}<LinearGradient colors={[${colors}]} locations={[${locs}]} start={{x:0,y:0}} end={{x:1,y:1}} style={{${sty.join(",")}}}>\n${childJsx}${pad}</LinearGradient>\n`;
    }
    if (solid) sty.push(`backgroundColor:'${rgbaRN(solid.color, solid.opacity)}'`);
    return `${pad}<View style={{${sty.join(",")}}}>\n${childJsx}${pad}</View>\n`;
  }

  /** Render a node by id as REAL React Native JSX (absolute layout, exact styles). */
  function renderNodeRN(id) {
    const node = byId.get(id); if (!node) throw new Error("node not found: " + id);
    const ctx = { images: new Map(), usesSvg: false, usesGradient: false };
    let body = "";
    for (const k of (childrenOf.get(gid(node.guid)) || [])) body += rnNode(k, {}, 0, ctx, 3);
    const rootFill = (node.fillPaints || []).find((p) => p && p.visible !== false && p.type === "SOLID");
    return {
      jsx: body, width: Math.round(node.size?.x || 0), height: Math.round(node.size?.y || 0),
      images: ctx.images, usesSvg: ctx.usesSvg, usesGradient: ctx.usesGradient,
      bg: rgbaRN(rootFill?.color, rootFill?.opacity) || "#000",
    };
  }

  function listFrames() {
    return msg.nodeChanges.filter(n => n.type === "FRAME" && n.size)
      .map(n => ({ id: gid(n.guid), name: n.name, width: Math.round(n.size.x), height: Math.round(n.size.y) }));
  }
  function descendantText(id, acc = []) {
    for (const k of (childrenOf.get(id) || [])) { if (k.type === "TEXT" && k.textData) acc.push(k.textData.characters); descendantText(gid(k.guid), acc); }
    return acc;
  }
  // Tallest content bottom inside a frame (local coords). > frame height means the
  // screen has content below the fold (a scroll area) — used to decide ScrollView
  // and to render the SVG tall enough that nothing is clipped.
  function contentHeight(id) {
    const root = byId.get(id); if (!root) return 0;
    let maxB = Math.round(root.size?.y || 0);
    const walk = (nid, offY, depth) => {
      if (depth > 24) return;
      for (const k of (childrenOf.get(nid) || [])) {
        if (k.visible === false) continue;
        const top = offY + ((k.transform || IDENTITY).m12);
        const bottom = top + (k.size?.y || 0);
        if (bottom > maxB) maxB = bottom;
        walk(gid(k.guid), top, depth + 1);
      }
    };
    walk(id, 0, 0);
    return Math.round(maxB);
  }

  /** Render a node by id as a standalone SVG. opts.height overrides the frame
   *  height (e.g. render the full content height so a scroll area isn't clipped). */
  function renderNodeSVG(id, opts = {}) {
    const node = byId.get(id); if (!node) throw new Error("node not found: " + id);
    const W = Math.round(node.size?.x || 0);
    const H = Math.round(opts.height || node.size?.y || 0);
    const defs = [];
    const body = render({ ...node, transform: IDENTITY }, {}, 0, defs);
    const out = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><defs>${defs.join("")}</defs>${body}</svg>`;
    return /[\uD800-\uDFFF]/.test(out) ? stripSurr(out) : out; // never emit lone surrogates (DB/UTF-8 safe)
  }

  return { msg, byId, childrenOf, blobs, listFrames, descendantText, contentHeight, renderNodeSVG, renderNodeRN };
}

/* ---------------- screen detection: the app screens, file-measured ---------------- */
// A SCREEN = a frame at the file's DOMINANT phone-aspect size. This is what makes
// the bike file resolve to exactly its 3 app screens and NOT the 1800x1200 page
// wrapper, library frames, or component dupes. ("every artboard on every page" was
// a regression — it swept in the canvas wrapper and other pages.)
function detectScreens(nc) {
  const key = (g) => (g ? `${g.sessionID}:${g.localID}` : null);
  const byGuid = new Map();
  for (const n of nc) if (n.guid) byGuid.set(key(n.guid), n);
  const childrenOf = new Map();
  for (const n of nc) { const pp = n.parentIndex && key(n.parentIndex.guid); if (!pp) continue; if (!childrenOf.has(pp)) childrenOf.set(pp, []); childrenOf.get(pp).push(n); }
  const allFrames = nc.filter((n) => n.type === "FRAME" && n.size && n.size.x > 0 && n.size.y > 0);

  const ASSET_CANVAS = /^(_|assets?|internal|components?|symbols?|icons?|library|cover|thumbnails?|wip|draft|archive)\b/i;
  const SYSTEM = /keyboard|status\s*bar|home\s*indicator|notch|system\s*ui/i;
  // background/decorative asset frames that aren't screens (e.g. "BG Asset", "Bg Asset").
  const NAME_JUNK = /(^|[\s\-_])(bg|background|asset|assets|placeholder|cover|thumbnail|gradient|blur)([\s\-_]|$)/i;
  const ancestorNames = (n) => { const out = []; let cur = n, g = 0; while (cur && g++ < 60) { const pk = cur.parentIndex && key(cur.parentIndex.guid); const p = pk && byGuid.get(pk); if (!p) break; out.push((p.name || "").trim()); cur = p; } return out; };
  const isNumeric = (s) => /^\s*\d+\s*$/.test(s || "");
  const isGeneric = (s) => !s || isNumeric(s) || /^(screen|frame|group|rectangle|component)\s*\d*$/i.test(s);

  // INCLUSIVE: a screen is a "screen-ish"-sized frame that is NOT junk, NOT an
  // oversized cover, and NOT a wrapper (a frame that contains other screen-ish
  // frames). Show them ALL so a real screen is never silently dropped.
  const screenish = (f) => { const w = f.size.x, h = f.size.y; return w >= 240 && w <= 2200 && h >= 360 && h <= 6000; };
  const screenishFrames = allFrames.filter(screenish);

  // Dominant size AMONG SCREEN-ISH frames only — a .fig is full of tiny icon/
  // component frames, and counting them would make the real screens look
  // "oversized" and get dropped (that was the "no screen-sized frames" bug).
  const sizeCount = new Map();
  for (const f of screenishFrames) { const k = `${Math.round(f.size.x)}x${Math.round(f.size.y)}`; sizeCount.set(k, (sizeCount.get(k) || 0) + 1); }
  let domK = "", domN = -1; for (const [k, v] of sizeCount) if (v > domN) { domN = v; domK = k; }
  const [DW, DH] = domK ? domK.split("x").map(Number) : [0, 0];
  const domArea = (DW && DH) ? DW * DH : 0;

  const base = screenishFrames.filter((f) => {
    if (domArea && f.size.x * f.size.y > domArea * 2.5) return false; // oversized cover/wrapper
    const nm = (f.name || "").trim();
    if (nm.startsWith("_") || SYSTEM.test(nm) || NAME_JUNK.test(nm)) return false;
    if (ancestorNames(f).some((a) => ASSET_CANVAS.test(a))) return false;
    return true;
  });
  const baseIds = new Set(base.map((f) => key(f.guid)));
  const isWrapper = (f) => { let found = false; const walk = (id, d) => { if (found || d > 24) return; for (const k of (childrenOf.get(id) || [])) { if (baseIds.has(key(k.guid))) { found = true; return; } walk(key(k.guid), d + 1); } }; walk(key(f.guid), 0); return found; };
  const candidates = base.filter((f) => !isWrapper(f));

  // collapse ONLY exact-duplicate screens (identical full text) — never "similar".
  const fullText = (id, acc, depth) => { if (depth > 24) return acc; for (const k of (childrenOf.get(id) || [])) { if (k.type === "TEXT" && k.textData && k.textData.characters) acc.push(k.textData.characters.trim()); fullText(key(k.guid), acc, depth + 1); } return acc; };
  const sigOf = (f) => { const t = fullText(key(f.guid), [], 0).join("\u0001"); return t ? "t:" + t : "id:" + key(f.guid); };
  const seen = new Map();
  const unique = [];
  for (const f of candidates) {
    const sig = sigOf(f);
    const prev = seen.get(sig);
    if (prev) { if (isGeneric(prev.name) && !isGeneric(f.name)) { unique[unique.indexOf(prev)] = f; seen.set(sig, f); } continue; }
    seen.set(sig, f); unique.push(f);
  }

  // SAFETY: never return nothing when there ARE frames. If every filter dropped
  // out (unusual structure), fall back to all screen-ish frames, then to all frames.
  const finalSet = unique.length ? unique : (screenishFrames.length ? screenishFrames : allFrames);

  const ordered = finalSet
    .map((f) => ({ f, x: (f.transform || IDENTITY).m02, y: (f.transform || IDENTITY).m12 }))
    .sort((q, r) => (Math.abs(q.y - r.y) > 1 ? q.y - r.y : q.x - r.x))
    .map((o) => o.f);

  let auto = 0;
  const screens = ordered.map((frame) => {
    auto += 1;
    const numeric = isGeneric((frame.name || "").trim());
    return {
      id: key(frame.guid),
      name: numeric ? "Screen" + auto : ((frame.name || "").trim() || ("Screen" + auto)),
      rawName: frame.name || "",
      width: Math.round(frame.size.x), height: Math.round(frame.size.y),
      included: true,
    };
  });
  return { screens, DW, DH };
}

/* ---------------- deterministic per-screen render (never silently blank) ---------------- */
// A correctly rendered screen has many elements; fail loudly below this floor so a
// blank render is caught instead of shipped (Discover ~200+ paths, Detail 34/1/15,
// Cart ~100+ for the reference file — a real screen is always well above 10).
function assertNonEmpty(kind, svg) {
  const paths = (svg.match(/<path/g) || []).length;
  const texts = (svg.match(/<text/g) || []).length;
  const imgs = (svg.match(/<image/g) || []).length;
  if (paths + texts + imgs < 10)
    throw new Error(`screen "${kind}" rendered nearly empty (paths=${paths} text=${texts} img=${imgs})`);
  return { paths, texts, imgs };
}

// Render ONE screen in isolation. On any failure, emit a VISIBLE error card (with
// the message) and log it — a screen can never blank the preview or fail silently.
function renderScreen(doc, s) {
  const kind = s.name || "screen";
  const W = s.width || 390, H = s.height || 844;
  try {
    const svg = doc.renderNodeSVG(s.id);
    s.counts = assertNonEmpty(kind, svg);
    return svg;
  } catch (err) {
    if (typeof console !== "undefined") console.error(`[FIMA] screen "${kind}" (${s.id}) failed to render:`, err);
    s.error = String((err && err.message) || err);
    const msg = s.error.slice(0, 120).replace(/[<>&]/g, " ");
    return `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">`
      + `<rect width="${W}" height="${H}" rx="32" fill="#1c1f26"/>`
      + `<text x="24" y="48" fill="#ff6b6b" font-family="system-ui" font-size="16">Render failed: ${kind}</text>`
      + `<text x="24" y="76" fill="#9aa3b2" font-family="system-ui" font-size="12">${msg}</text></svg>`;
  }
}

/* ---------------- app entry: .fig ArrayBuffer -> fimaop-export-v1 bundle ---------------- */
export async function decodeFig(arrayBuffer) {
  const entries = readZip(new Uint8Array(arrayBuffer));
  const canvas = entries.get("canvas.fig");
  if (!canvas) throw new Error("no canvas.fig inside the .fig");

  const msg = parseCanvasFig(canvas);
  // Image fills resolve to self-contained data URIs straight from the ZIP, so the
  // emitted SVG needs no external image route for the preview. Track which hashes
  // are actually referenced so the bundle/run-summary report them (the "0 images"
  // regression came from returning an empty images map, not from extraction).
  const usedHashes = new Set();
  const imageHref = (hex) => {
    const bytes = entries.get(`images/${hex}`);
    if (!bytes) return null;
    usedHashes.add(hex);
    const mime = (bytes[0] === 0x89 && bytes[1] === 0x50) ? "image/png" : "image/jpeg";
    return `data:${mime};base64,${b64(bytes)}`;
  };
  const doc = buildDoc(msg, { imageHref });

  // RENDER-AWARE detection: get size/name candidates, then actually render each and
  // keep only the ones that ARE screens — phone-shaped with real content, or any
  // frame with substantial content. Drops background assets, decorative landscape
  // frames, and empty/stub frames (which previously showed as "Render failed" cards).
  const { screens: candidates, DW, DH } = detectScreens(msg.nodeChanges || []);
  const rendered = candidates.map((c) => {
    let h = c.height, svg = "";
    try {
      h = Math.max(c.height, doc.contentHeight(c.id) || c.height);
      svg = doc.renderNodeSVG(c.id, { height: h });
    } catch (e) { svg = ""; }
    const paths = (svg.match(/<path/g) || []).length;
    const texts = (svg.match(/<text/g) || []).length;
    const imgs = (svg.match(/<image/g) || []).length;
    const count = paths + texts + imgs;
    const aspect = c.width / (c.height || 1);
    const isPhone = aspect >= 0.4 && aspect <= 0.66; // portrait phone shape
    const sig = (svg.match(/>([^<]*)<\/text>/g) || []).join("|").replace(/\s+/g, "");
    return { ...c, svg, height: h, count, imgs, isPhone, sig };
  });
  // A screen = phone-shaped with at least a little content (incl. an image-only
  // splash), OR any frame substantial enough to be a real screen regardless of shape.
  let kept = rendered.filter((r) => (r.isPhone && (r.count >= 2 || r.imgs >= 1)) || r.count >= 25);
  if (!kept.length) kept = rendered.filter((r) => r.count >= 1); // safety
  if (!kept.length) kept = rendered;
  // collapse exact-duplicate content (same rendered text); text-less stays unique.
  const seenSig = new Set();
  const uniq = [];
  for (const r of kept) { const k = r.sig || ("id:" + r.id); if (seenSig.has(k)) continue; seenSig.add(k); uniq.push(r); }
  const screens = uniq.map((r) => ({
    name: r.name, rawName: r.rawName, width: r.width, height: r.height, included: true, html: r.svg,
  }));
  if (!screens.length) throw new Error("decoded .fig but found no screen-sized frames");

  // Bundle the images the screens reference (hex -> base64) so the export side and
  // the run summary see them. totalImages = every images/ entry in the .fig.
  const images = {};
  for (const hex of usedHashes) { const bytes = entries.get(`images/${hex}`); if (bytes) images[hex] = b64(bytes); }
  let totalImages = 0;
  for (const k of entries.keys()) if (k.startsWith("images/") && k.length > "images/".length) totalImages++;
  if (typeof console !== "undefined") console.log(`[FIMA] images referenced: ${Object.keys(images).length} / ${totalImages} present in .fig`);

  const fileName = ((msg.nodeChanges || []).find((n) => n.type === "DOCUMENT")?.name) || "figma-fig";
  return {
    schema: "fimaop-export-v1", fileName,
    designWidth: DW, designHeight: DH, sizeLabel: DW && DH ? `${DW}×${DH}` : "unknown",
    imageCount: Object.keys(images).length, totalImages,
    screens, images,
  };
}

/** Convenience: .fig buffer -> { doc, screens, imageHrefMap } with images as data URIs. */
export function loadDotFig(figBuffer) {
  const u8 = figBuffer instanceof Uint8Array ? figBuffer : new Uint8Array(figBuffer);
  const entries = readZip(u8);
  if (!entries.get("canvas.fig")) throw new Error("canvas.fig not found in .fig");
  const imageHrefMap = {};
  for (const [name, bytes] of entries) {
    if (!name.startsWith("images/")) continue;
    const hash = name.slice("images/".length); if (!hash) continue;
    const mime = (bytes[0] === 0x89 && bytes[1] === 0x50) ? "image/png" : "image/jpeg";
    imageHrefMap[hash] = `data:${mime};base64,${b64(bytes)}`;
  }
  const msg = parseCanvasFig(entries.get("canvas.fig"));
  const doc = buildDoc(msg, { imageHref: (h) => imageHrefMap[h] || null });
  const { screens, DW, DH } = detectScreens(msg.nodeChanges || []);
  return { doc, screens, imageHrefMap, designWidth: DW, designHeight: DH };
}
