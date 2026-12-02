/**
 * figStore.js — session-scoped holder for the most recently uploaded .fig bytes,
 * so the preview's Play button can re-decode and generate code (React Native, etc.)
 * after the upload modal has closed. Cleared on a fresh non-.fig build.
 */
let _figBuffer = null;   // ArrayBuffer of the last uploaded canvas .fig
let _figName = null;

export function setFigSource(arrayBuffer, name) {
  _figBuffer = arrayBuffer || null;
  _figName = name || null;
}
export function getFigSource() { return _figBuffer; }
export function getFigName() { return _figName; }
export function clearFigSource() { _figBuffer = null; _figName = null; }
