#!/usr/bin/env node
/**
 * figRender.mjs — render EVERY screen of a .fig to standalone SVG + an index.html
 * gallery, using the SAME verified decoder FimaOP uses (figDecode.js / figVector.js).
 *
 * Lets you compare the raw-.fig reconstruction against Figma web side by side,
 * without the Electron/Python/Vite stack. Prints per-screen element counts so an
 * empty/under-rendered screen is obvious.
 *
 *   yarn node scripts/figRender.mjs <file.fig> [outDir]
 *
 * (Use `yarn node`, not bare `node`: this repo uses Yarn PnP, so the decoder's
 *  deps — kiwi-schema / pako / fzstd — only resolve through the PnP loader.)
 */
import fs from "node:fs";
import path from "node:path";
import { loadDotFig } from "../src/lib/figDecode.js";

const figPath = process.argv[2];
const outDir = process.argv[3] || "fig-preview-out";
if (!figPath) {
  console.error("usage: yarn node scripts/figRender.mjs <file.fig> [outDir]");
  process.exit(2);
}

const buf = fs.readFileSync(figPath);
const { doc, screens } = loadDotFig(buf);
fs.mkdirSync(outDir, { recursive: true });

console.log(`\n${screens.length} screen(s) detected in ${path.basename(figPath)}:\n`);
const cards = [];
let i = 0;
for (const s of screens) {
  i += 1;
  let svg;
  try { svg = doc.renderNodeSVG(s.id); }
  catch (e) { console.error(`  ✗ ${s.name}: render failed — ${e.message}`); continue; }
  const paths = (svg.match(/<path/g) || []).length;
  const texts = (svg.match(/<text/g) || []).length;
  const imgs = (svg.match(/<image/g) || []).length;
  const flag = paths + texts + imgs < 10 ? "  ⚠ nearly empty" : "";
  console.log(`  ${String(i).padStart(2)}. ${s.name}  ${s.width}×${s.height}  paths=${paths} text=${texts} img=${imgs}${flag}`);
  const file = `${String(i).padStart(2, "0")}-${(s.name || "screen").replace(/[^A-Za-z0-9]+/g, "-")}.svg`;
  fs.writeFileSync(path.join(outDir, file), svg);
  cards.push(`<figure><figcaption>${s.name} · ${s.width}×${s.height}</figcaption><div class="card">${svg}</div></figure>`);
}

// Figma-canvas-blue background so the gallery matches the editor for easy comparison.
const html = `<!doctype html><meta charset="utf-8"><title>FimaOP preview — ${path.basename(figPath)}</title>
<style>
  body{margin:0;background:#9bb0d6;font:13px -apple-system,system-ui,sans-serif;padding:40px}
  .gallery{display:flex;flex-wrap:wrap;gap:48px;align-items:flex-start}
  figure{margin:0}
  figcaption{color:#2c3a57;font-weight:600;padding:8px 2px}
  .card{border-radius:30px;overflow:hidden;box-shadow:0 22px 60px rgba(0,0,0,.28);background:#000}
  .card svg{display:block}
</style>
<div class="gallery">${cards.join("")}</div>`;
fs.writeFileSync(path.join(outDir, "index.html"), html);
console.log(`\nWrote ${cards.length} screen(s) → ${path.join(outDir, "index.html")}  (open it in a browser)\n`);
