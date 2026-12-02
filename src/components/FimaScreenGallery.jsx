/**
 * FimaScreenGallery — a "like web Figma" preview of the screens decoded from a .fig.
 * ================================================================================
 * The decoder (figDecode.js -> fimaop-export-v1 bundle) already produces a
 * self-contained SVG string per screen (`screen.html`, with inline data-URI images
 * and no scripts). This component renders those SVGs visually instead of as a text
 * list: a responsive grid of scaled thumbnails (a canvas of frames), click-to-zoom
 * into a device frame, per-screen selection, and an "as React Native" preview mode.
 *
 * Why an <img> with an SVG data URL (not an iframe): the SVG is self-contained and
 * script-free, so <img> renders it faithfully, sandboxed (no script execution, no
 * network), and stays light even with dozens of screens. The same vector render is
 * exactly what the generated React Native draws via react-native-svg <SvgXml>, so the
 * device-frame view is an honest RN preview, not a mock.
 */

import { useEffect, useMemo, useState } from "react";
import { Check, Maximize2, X, Smartphone, LayoutGrid, ChevronLeft, ChevronRight } from "lucide-react";

// SVG string -> a safe, self-contained image source. encodeURIComponent escapes the
// '#' in colors and any unicode, so the data URL is always valid.
function svgToUrl(html) {
  if (!html || typeof html !== "string") return null;
  return "data:image/svg+xml;charset=utf-8," + encodeURIComponent(html);
}

export default function FimaScreenGallery({ screens, selected, onToggle, onSetAll }) {
  const [zoom, setZoom] = useState(null); // index of the open screen, or null
  const [rnMode, setRnMode] = useState(false);

  const urls = useMemo(() => (screens || []).map((s) => svgToUrl(s.html)), [screens]);
  const selCount = (selected || []).filter(Boolean).length;

  // Keyboard nav for the zoom viewer.
  useEffect(() => {
    if (zoom === null) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") setZoom(null);
      else if (e.key === "ArrowRight") setZoom((z) => Math.min((z ?? 0) + 1, screens.length - 1));
      else if (e.key === "ArrowLeft") setZoom((z) => Math.max((z ?? 0) - 1, 0));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoom, screens]);

  if (!screens?.length) return null;

  return (
    <div style={{ marginBottom: 14 }}>
      <style>{`.fz-thumb-box:hover > .fz-card-hover{opacity:1}`}</style>
      {/* Toolbar */}
      <div style={bar}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <span style={{ fontSize: 12, fontWeight: 600, color: "var(--color-text-primary)" }}>
            {screens.length} screen{screens.length === 1 ? "" : "s"}
          </span>
          <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>· {selCount} selected to build</span>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          <button type="button" onClick={() => setRnMode((v) => !v)} style={rnMode ? toggleOn : toggleOff}
            title="Frame each screen in a phone bezel — exactly what the generated React Native renders">
            {rnMode ? <Smartphone size={12} /> : <LayoutGrid size={12} />} {rnMode ? "RN preview" : "Grid"}
          </button>
          <button type="button" onClick={() => onSetAll?.(true)} style={miniBtn}>All</button>
          <button type="button" onClick={() => onSetAll?.(false)} style={miniBtn}>None</button>
        </div>
      </div>

      {/* Gallery */}
      <div style={rnMode ? rnGrid : grid}>
        {screens.map((s, i) => (
          <ScreenCard
            key={i}
            screen={s}
            url={urls[i]}
            index={i}
            selected={!!(selected || [])[i]}
            rnMode={rnMode}
            onToggle={() => onToggle?.(i)}
            onZoom={() => setZoom(i)}
          />
        ))}
      </div>

      <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 8, lineHeight: 1.5 }}>
        {rnMode
          ? "This is exactly what the generated React Native draws — each screen rendered natively as vectors via react-native-svg."
          : "Click a screen to open it full size. Off-size frames, library (_), and asset canvases are excluded automatically."}
      </div>

      {zoom !== null && (
        <ZoomViewer
          screens={screens}
          urls={urls}
          index={zoom}
          rnMode={rnMode}
          onClose={() => setZoom(null)}
          onPrev={() => setZoom((z) => Math.max((z ?? 0) - 1, 0))}
          onNext={() => setZoom((z) => Math.min((z ?? 0) + 1, screens.length - 1))}
        />
      )}
    </div>
  );
}

function ScreenCard({ screen, url, selected, rnMode, onToggle, onZoom }) {
  // Thumbnail aspect from the real frame size; cap absurdly tall screens.
  const w = screen.width || 390;
  const h = screen.height || 844;
  const aspect = Math.min(Math.max(h / w, 0.4), 3.2);

  return (
    <div style={{ ...card, ...(selected ? cardOn : null) }}>
      <button
        type="button"
        onClick={onToggle}
        title={selected ? "Selected — click to exclude from build" : "Click to include in build"}
        style={{ ...checkbox, ...(selected ? checkboxOn : null) }}
      >
        {selected ? <Check size={12} /> : null}
      </button>

      <div
        onClick={onZoom}
        className="fz-thumb-box"
        style={{
          ...thumbBox,
          aspectRatio: `${1} / ${aspect}`,
          ...(rnMode ? phoneBezel : null),
        }}
      >
        {url ? (
          <img src={url} alt={screen.name} loading="lazy" style={thumbImg} draggable={false} />
        ) : (
          <div style={noRender}>{screen.name}</div>
        )}
        <div className="fz-card-hover" style={hoverIcon}>
          <Maximize2 size={14} />
        </div>
      </div>

      <div style={cardFoot}>
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={screen.name}>
          {screen.name}
        </span>
        <span style={{ color: "var(--color-text-muted)", flexShrink: 0 }}>{screen.width}×{screen.height}</span>
      </div>
    </div>
  );
}

function ZoomViewer({ screens, urls, index, rnMode, onClose, onPrev, onNext }) {
  const s = screens[index];
  const url = urls[index];
  const w = s.width || 390;
  const h = s.height || 844;
  return (
    <div style={zoomMask} onClick={onClose}>
      <button style={{ ...zoomNav, left: 16 }} onClick={(e) => { e.stopPropagation(); onPrev(); }} title="Previous (←)">
        <ChevronLeft size={22} />
      </button>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10 }} onClick={(e) => e.stopPropagation()}>
        <div style={{ fontSize: 13, fontWeight: 600, color: "#fff", display: "flex", alignItems: "center", gap: 8 }}>
          {rnMode && <Smartphone size={14} />} {s.name}
          <span style={{ fontSize: 11, color: "rgba(255,255,255,.55)", fontWeight: 400 }}>
            {s.width}×{s.height} · {index + 1}/{screens.length}
          </span>
        </div>
        <div style={{ ...zoomFrame, ...(rnMode ? zoomBezel : null) }}>
          {url ? (
            <img
              src={url}
              alt={s.name}
              style={{ display: "block", width: "auto", height: "auto", maxWidth: "44vw", maxHeight: "78vh", borderRadius: rnMode ? 28 : 6 }}
              draggable={false}
            />
          ) : (
            <div style={{ ...noRender, width: 320, height: 480 }}>{s.name}</div>
          )}
        </div>
      </div>
      <button style={{ ...zoomNav, right: 16 }} onClick={(e) => { e.stopPropagation(); onNext(); }} title="Next (→)">
        <ChevronRight size={22} />
      </button>
      <button style={zoomClose} onClick={onClose} title="Close (Esc)"><X size={18} /></button>
    </div>
  );
}

/* ----------------------------- styles ----------------------------- */
const bar = {
  display: "flex", justifyContent: "space-between", alignItems: "center",
  gap: 8, marginBottom: 10, flexWrap: "wrap",
};
const grid = {
  display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(118px, 1fr))",
  gap: 12, maxHeight: 360, overflowY: "auto", padding: 2,
};
const rnGrid = { ...grid, gridTemplateColumns: "repeat(auto-fill, minmax(140px, 1fr))" };
const card = {
  position: "relative", borderRadius: 10, border: "1px solid var(--color-surface-300)",
  background: "var(--color-surface-150)", overflow: "hidden", transition: "border-color .12s, box-shadow .12s",
};
const cardOn = {
  borderColor: "var(--color-brand-500)",
  boxShadow: "0 0 0 1px var(--color-brand-500)",
};
const checkbox = {
  position: "absolute", top: 6, left: 6, zIndex: 2, width: 20, height: 20, borderRadius: 6,
  display: "grid", placeItems: "center", cursor: "pointer", color: "#fff",
  border: "1px solid rgba(255,255,255,.5)", background: "rgba(0,0,0,.45)",
};
const checkboxOn = { background: "var(--color-brand-500)", borderColor: "var(--color-brand-500)" };
const thumbBox = {
  position: "relative", width: "100%", background: "#0c0e13", cursor: "pointer",
  display: "grid", placeItems: "center", overflow: "hidden",
};
const phoneBezel = { background: "#000", padding: 6, borderRadius: 22 };
const thumbImg = { width: "100%", height: "100%", objectFit: "contain", display: "block" };
const noRender = {
  display: "grid", placeItems: "center", color: "var(--color-text-muted)", fontSize: 11,
  textAlign: "center", padding: 8, width: "100%", height: "100%",
};
const hoverIcon = {
  position: "absolute", bottom: 6, right: 6, width: 26, height: 26, borderRadius: 7,
  background: "rgba(0,0,0,.55)", color: "#fff", display: "grid", placeItems: "center",
  opacity: 0, transition: "opacity .12s", pointerEvents: "none",
};
const cardFoot = {
  display: "flex", justifyContent: "space-between", gap: 6, alignItems: "center",
  padding: "6px 8px", fontSize: 11, color: "var(--color-text-primary)",
};
const miniBtn = {
  padding: "3px 9px", fontSize: 11, fontWeight: 600, borderRadius: 7, cursor: "pointer",
  border: "1px solid var(--color-surface-300)", background: "transparent", color: "var(--color-text-secondary)",
};
const toggleOff = { ...miniBtn, display: "inline-flex", alignItems: "center", gap: 5 };
const toggleOn = {
  ...toggleOff, color: "#fff",
  background: "var(--color-brand-500)", borderColor: "var(--color-brand-500)",
};
const zoomMask = {
  position: "fixed", inset: 0, zIndex: 1000, background: "rgba(8,9,12,.88)",
  display: "grid", placeItems: "center", backdropFilter: "blur(2px)",
};
const zoomFrame = { display: "grid", placeItems: "center" };
const zoomBezel = { background: "#000", padding: 10, borderRadius: 38, boxShadow: "0 20px 60px rgba(0,0,0,.6)" };
const zoomNav = {
  position: "fixed", top: "50%", transform: "translateY(-50%)", zIndex: 1001,
  width: 40, height: 40, borderRadius: "50%", border: "none", cursor: "pointer",
  background: "rgba(255,255,255,.1)", color: "#fff", display: "grid", placeItems: "center",
};
const zoomClose = {
  position: "fixed", top: 16, right: 16, zIndex: 1001, width: 36, height: 36, borderRadius: "50%",
  border: "none", cursor: "pointer", background: "rgba(255,255,255,.1)", color: "#fff",
  display: "grid", placeItems: "center",
};
