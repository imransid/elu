/**
 * EluInstnt — FIMA sandboxed preview
 * ====================================
 * Renders FIMA's AI-generated HTML in an ISOLATED iframe. The HTML is
 * untrusted, so:
 *   - srcDoc + sandbox="allow-scripts" ONLY (never allow-same-origin) → the
 *     document runs in a unique opaque origin with no access to the parent
 *     window, our renderer, Node, window.electronAPI, IPC, or the API key.
 *   - A strict CSP <meta> is injected so the preview cannot make any network
 *     request (no fetch/xhr/websocket, no remote images/fonts/scripts). This
 *     matches FIMA's "single self-contained file, no external resources" rule
 *     and blocks any attempt to phone home / exfiltrate.
 *   - referrerPolicy=no-referrer; no allow-popups / allow-top-navigation /
 *     allow-same-origin / allow-modals.
 */

// STRICT policy (default, for FIMA-generated designs): nothing remote leaves the
// frame. Inline styles/scripts + data:/blob: only - blob:/data: are in-document,
// so there's no network exfiltration path (no http(s)/ws anywhere). Self-contained
// designs need nothing more.
const CSP_STRICT =
  "default-src 'none'; " +
  "img-src data: blob:; " +
  "media-src data: blob:; " +
  "style-src 'unsafe-inline'; " +
  "font-src data:; " +
  "script-src 'unsafe-inline' blob:; " +
  "connect-src 'self' data: blob:; " +
  "worker-src blob:; " +
  "child-src blob:; " +
  "base-uri 'none'; " +
  "form-action 'none'";

// NETWORK policy (for imported real pages): some imports legitimately load their
// runtime from a CDN (e.g. claude .dc.html bundles pull React/ReactDOM from unpkg)
// and use eval-based template engines, blob: fonts, etc. We permit https/data/blob
// resources and unsafe-eval so the page actually runs. This is the user's OWN
// imported design, and the iframe is still sandboxed WITHOUT allow-same-origin, so
// it runs in an opaque origin with zero access to our app, Node, IPC, or keys.
const CSP_NETWORK =
  "default-src 'none'; " +
  "img-src data: blob: https:; " +
  "media-src data: blob: https:; " +
  "style-src 'unsafe-inline' https:; " +
  "font-src data: blob: https:; " +
  "script-src 'unsafe-inline' 'unsafe-eval' blob: https:; " +
  "connect-src 'self' data: blob: https:; " +
  "worker-src blob:; " +
  "child-src blob:; " +
  "base-uri 'none'; " +
  "form-action 'none'";

/** Inject the CSP meta into the document head (untrusted input, so be lenient). */
function withCSP(html, allowNetwork) {
  const meta = `<meta http-equiv="Content-Security-Policy" content="${allowNetwork ? CSP_NETWORK : CSP_STRICT}">`;
  const doc = html || "";
  if (/<head[^>]*>/i.test(doc)) {
    return doc.replace(/<head[^>]*>/i, (m) => m + meta);
  }
  if (/<html[^>]*>/i.test(doc)) {
    return doc.replace(/<html[^>]*>/i, (m) => `${m}<head>${meta}</head>`);
  }
  return `<!doctype html><head>${meta}</head>${doc}`;
}

export default function FimaPreview({ html, style, allowNetwork = false }) {
  if (!html) {
    return (
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          height: "100%",
          color: "var(--color-text-muted)",
          fontSize: 13,
          ...style,
        }}
      >
        No preview yet.
      </div>
    );
  }

  return (
    <iframe
      title="FIMA preview"
      sandbox="allow-scripts"
      referrerPolicy="no-referrer"
      srcDoc={withCSP(html, allowNetwork)}
      style={{
        width: "100%",
        height: "100%",
        border: "none",
        background: "white",
        ...style,
      }}
    />
  );
}
