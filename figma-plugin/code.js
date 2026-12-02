// FimaOP Export — runs INSIDE Figma (no REST API, no token, no network).
// Serializes the selected frame(s) + decodes their real image bytes + a 2x PNG
// render of each frame, and hands it to the UI which downloads a
// <fileName>.fimaop.json bundle (schema "fimaop-export-v1").

figma.showUI(__html__, { width: 360, height: 260 });

// Collect image hashes as we serialize, so we fetch each set of bytes once.
const imageHashes = new Set();

// ROUTE A — vector icons: Figma's .fig stores vector geometry as a binary
// commandsBlob (not an inline path), so the raw-.fig transpiler can only draw a
// box. The plugin instead RASTERIZES each vector with exportAsync and represents
// it as an IMAGE fill, so the existing IMAGE pipeline places it 1:1 at its box.
// key -> plain byte array (merged into the bundle `images` map).
const rasterImages = {};
const VECTOR_TYPES = { VECTOR: 1, BOOLEAN_OPERATION: 1, STAR: 1, LINE: 1, ELLIPSE: 1, POLYGON: 1, REGULAR_POLYGON: 1 };
const rasterKey = (id) => "vec_" + String(id).replace(/[^a-zA-Z0-9]/g, "_");

// Rasterize a vector-ish node to a crisp PNG and return an IMAGE-fill array, or
// null to fall back to the normal serialization. Never throws.
async function rasterizeVector(node) {
  try {
    const b = node.absoluteBoundingBox;
    if (!b || b.width <= 0 || b.height <= 0) return null;
    const scale = Math.max(b.width, b.height) <= 256 ? 3 : 2; // sharp icons, bounded files
    const bytes = await node.exportAsync({ format: "PNG", constraint: { type: "SCALE", value: scale } });
    const key = rasterKey(node.id);
    rasterImages[key] = Array.from(bytes);
    return [{ type: "IMAGE", visible: true, opacity: 1, imageHash: key, scaleMode: "FILL" }];
  } catch (e) {
    return null; // export failed -> normal path -> box fallback (never aborts)
  }
}

function bbox(node) {
  const b = node.absoluteBoundingBox;
  return b ? { x: b.x, y: b.y, width: b.width, height: b.height } : null;
}

function cornerRadii(node) {
  // A single number, or per-corner when Figma reports `figma.mixed`.
  if (typeof node.cornerRadius === "number") return { cornerRadius: node.cornerRadius };
  if ("topLeftRadius" in node) {
    return {
      cornerRadii: [
        node.topLeftRadius || 0, node.topRightRadius || 0,
        node.bottomRightRadius || 0, node.bottomLeftRadius || 0,
      ],
    };
  }
  return {};
}

function serializePaints(paints) {
  if (!paints || paints === figma.mixed) return [];
  return paints.map((p) => {
    const out = { type: p.type, visible: p.visible !== false, opacity: p.opacity == null ? 1 : p.opacity };
    if (p.type === "SOLID") out.color = p.color; // {r,g,b} 0-1
    if (p.type && p.type.indexOf("GRADIENT") === 0) {
      out.gradientStops = (p.gradientStops || []).map((s) => ({ color: s.color, position: s.position }));
      out.gradientTransform = p.gradientTransform; // 2x3 affine
    }
    if (p.type === "IMAGE") {
      out.imageHash = p.imageHash;
      out.scaleMode = p.scaleMode;
      if (p.imageHash) imageHashes.add(p.imageHash);
    }
    return out;
  });
}

function textStyle(node) {
  const lh = node.lineHeight;
  const ls = node.letterSpacing;
  return {
    fontFamily: node.fontName && node.fontName.family ? node.fontName.family : "Inter",
    fontStyle: node.fontName && node.fontName.style ? node.fontName.style : "Regular",
    fontWeight: typeof node.fontWeight === "number" ? node.fontWeight : 400,
    fontSize: typeof node.fontSize === "number" ? node.fontSize : 16,
    lineHeightPx: lh && lh.unit === "PIXELS" ? lh.value : null,
    lineHeightPct: lh && lh.unit === "PERCENT" ? lh.value : null,
    letterSpacing: ls && ls.unit === "PIXELS" ? ls.value : (ls && ls.unit === "PERCENT" ? null : 0),
    textAlignHorizontal: node.textAlignHorizontal || "LEFT",
    textAlignVertical: node.textAlignVertical || "TOP",
  };
}

async function serializeNode(node) {
  const out = {
    id: node.id,
    name: node.name,
    type: node.type,
    visible: node.visible !== false,
    opacity: "opacity" in node ? node.opacity : 1,
    clipsContent: "clipsContent" in node ? !!node.clipsContent : false,
    absoluteBoundingBox: bbox(node),
  };
  // ROUTE A: a vector node becomes a rasterized IMAGE (exact pixels at its box).
  // It has no meaningful children to place, so we stop here on success.
  if (node.visible !== false && VECTOR_TYPES[node.type]) {
    const raster = await rasterizeVector(node);
    if (raster) { out.fills = raster; return out; }
  }
  if ("fills" in node) out.fills = serializePaints(node.fills);
  if ("strokes" in node && node.strokes && node.strokes.length) {
    out.strokes = serializePaints(node.strokes);
    out.strokeWeight = typeof node.strokeWeight === "number" ? node.strokeWeight : 1;
  }
  Object.assign(out, cornerRadii(node));
  if ("effects" in node && node.effects && node.effects.length) {
    out.effects = node.effects.map((e) => ({
      type: e.type, visible: e.visible !== false, color: e.color,
      offset: e.offset, radius: e.radius, spread: e.spread || 0,
    }));
  }
  if (node.type === "TEXT") {
    out.characters = node.characters;
    out.style = textStyle(node);
  }
  if ("children" in node && node.children) {
    out.children = await Promise.all(node.children.map(serializeNode));
  }
  return out;
}

async function run() {
  const sel = figma.currentPage.selection.filter((n) => n.absoluteBoundingBox);
  if (!sel.length) {
    figma.ui.postMessage({ type: "error", message: "Select at least one frame, then click Export." });
    return;
  }
  imageHashes.clear();
  for (const k in rasterImages) delete rasterImages[k];
  const frames = await Promise.all(sel.map(serializeNode));

  // 2x PNG render per frame (Figma's own renderer — pixel-accurate).
  const renders = {};
  for (const node of sel) {
    try {
      const bytes = await node.exportAsync({ format: "PNG", constraint: { type: "SCALE", value: 2 } });
      renders[node.id] = Array.from(bytes); // plain array for structured clone
    } catch (e) {
      // a frame that can't render is non-fatal; the transpiler still works.
    }
  }

  // Real image bytes for every IMAGE fill we saw, plus the rasterized vectors
  // (Route A) keyed by their vec_<id> hashes.
  const images = {};
  for (const hash of imageHashes) {
    try {
      const img = figma.getImageByHash(hash);
      if (img) images[hash] = Array.from(await img.getBytesAsync());
    } catch (e) { /* skip a missing image */ }
  }
  for (const k in rasterImages) images[k] = rasterImages[k];

  figma.ui.postMessage({
    type: "bundle",
    fileName: figma.root.name || "figma-export",
    frames, images, renders,
  });
}

figma.ui.onmessage = (msg) => {
  if (msg.type === "export") run();
  if (msg.type === "done") figma.notify("Exported " + (msg.count || 0) + " frame(s) to a .fimaop.json bundle.");
};
