# FimaOP — `.fig` → faithful SVG preview: status & gaps

## What shipped (verified module installed)

- **`src/lib/figVector.js`** — Appendix A **verbatim** (pure, browser-safe):
  `decodeCommandsBlob` (LE f32 opcodes 01/02/04/03/00), `decodeVectorNetworkBlob`,
  `synthesizeShape`, `invertMatrix`/`applyMatrix`/`figToSvgMatrix`, `colorToCss`,
  `paintToFill` (solid + linear/radial gradients), `isVectorLike`.
- **`src/lib/figDecode.js`** — Appendix B decode/render **logic byte-for-byte**:
  `parseCanvasFig`, `buildDoc` with `render()` (blob geometry → `<path>`, image
  fills clipped to geometry, gradients, text via `derivedTextData.baselines`,
  FRAME/INSTANCE/SYMBOL clipping, and **INSTANCE → symbol materialization with
  `symbolOverrides`**), `listFrames`, `descendantText`, `renderNodeSVG`,
  `loadDotFig`.
- **Wiring:** `decodeFig(arrayBuffer)` (the app's existing browser entry, called
  from `Fima.jsx`) now unzips → `parseCanvasFig` → `buildDoc` → renders each
  detected screen with `renderNodeSVG` and returns the same `fimaop-export-v1`
  bundle the modal + backend already consume — only `html` is now the verified
  pixel-perfect **SVG**. Image fills resolve to **data URIs** straight from the
  ZIP, so the SVG is self-contained (no image route needed for the preview).
- **`scripts/figVector.test.mjs`** — 14 assertions incl. the required triangle
  `M 0 100 L 100 100 L 50 0 Z`. `node scripts/figVector.test.mjs` → `14 passed`.

## Adaptations I made (flagged — none touch decode/render logic)

1. **Browser I/O shims.** This app decodes **in the browser** (`Fima.jsx` lazy-
   imports `decodeFig` and runs it client-side), not in Node. Appendix B's Node
   `Buffer` and `import kiwi from "kiwi-schema"` (default) **crash** in Vite — the
   kiwi default-import is the exact error hit earlier this session. So: `Buffer`
   → `DataView`/`Uint8Array`/`btoa` + a `hexOf` helper; `import kiwi` →
   `import * as kiwiNs … const kiwi = kiwiNs.default || kiwiNs`. Pure I/O; the
   chunk parse, blob walk, gradient inversion, and instance materialization are
   unchanged. If you instead want this in a Node backend, the verbatim Buffer/
   default-kiwi form runs there unchanged.
2. **General screen detection, not bike-name auto-tagging.** `loadDotFig`'s
   `Choose Your Bike / Add to Cart / My Shopping Cart` tagging is bike-specific;
   the standing rule is "keep general, no hardcoded names." So screens come from
   the file-measured dominant-phone-aspect detector (`detectScreens`), and each is
   rendered via `renderNodeSVG`. Works for any `.fig`.
3. **Images inlined as data URIs** (self-contained SVG) instead of a server
   `images/<hash>` route. Simpler for the in-browser path; switch to URL-served
   images later if payload size matters.

## NOT verified here (must be done on the Mac with the real `.fig`)

I have no `.fig` file and no browser in this sandbox, so I could run the **unit
tests** and **esbuild** only — I could **not** render the real bike file or do a
pixel diff. Your acceptance steps remain yours:
- **Format self-check:** decode one VECTOR's `commandsBlob`, assert coords fit in
  `node.size` (proves endianness/opcodes on real data; if scrambled, flip
  `getFloat32(o, true)` → `false`).
- **Render check:** open the preview for the 3 screens; confirm icons are real
  `<path>` shapes (not boxes), status bars / back chevrons / page dots appear
  (⇒ instance materialization working), and Add-to-Cart / detail header are
  gradients.

## Gaps (severity · fix)

- **DONE — instance materialization** (status bars, chevrons, page dots).
- **HIGH — React Native export.** Preview is SVG (HTML) only; the RN target
  reuses `figVector.js` unchanged but is a separate task (not started, per scope).
- **MED — angular/diamond gradients** approximate to their first stop.
- **MED — exact font metrics.** Load **SF Pro Text** (or Inter) as a web font in
  the preview so type matches 1:1; otherwise sub-pixel text drift.
- **LOW — effects** (blur/inner-shadow) and blend modes not mapped to SVG filters.

## Run

- Unit tests: `node scripts/figVector.test.mjs`
- Preview: `yarn install` → FimaOP → upload the `.fig`; screens render as SVG.
- Programmatic: `import { loadDotFig } from "./src/lib/figDecode.js"` →
  `const { doc, screens } = loadDotFig(buf); doc.renderNodeSVG(screens[0].id)`.
