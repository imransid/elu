/**
 * EluInstnt — rich email bodies in the browser
 * =============================================
 * Message templates written in the rich editor are HTML; AI drafts and older
 * templates are plain text. Mirrors backend/workers/email_html.py (same tag
 * whitelist) so what the editor and previews show is what recipients get.
 */

const HTML_HINT = /<\/(?:p|div|b|strong|i|em|u|s|a|li|ul|ol|h[1-6]|span|blockquote|font)\s*>|<br\s*\/?>/i;

export const looksLikeHtml = (text) => Boolean(text) && HTML_HINT.test(text);

const escapeHtml = (s) =>
  String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

/** Plain text → editor HTML: blank-line paragraphs, single newlines as <br>. */
export function textToHtml(text) {
  const paras = String(text || "")
    .replace(/\r\n/g, "\n")
    .split(/\n{2,}/)
    .map((p) => p.trim())
    .filter(Boolean);
  return paras.map((p) => `<p>${escapeHtml(p).replace(/\n/g, "<br>")}</p>`).join("");
}

/** Whatever a body is (HTML or plain), the HTML the editor should show. */
export const toEditorHtml = (body) => (looksLikeHtml(body) ? sanitizeHtml(body) : textToHtml(body));

const ALLOWED = new Set([
  "P", "BR", "DIV", "SPAN", "B", "STRONG", "I", "EM", "U", "S", "STRIKE",
  "H1", "H2", "H3", "H4", "UL", "OL", "LI", "A", "BLOCKQUOTE",
]);
const DROP_WITH_CONTENT = new Set([
  "SCRIPT", "STYLE", "HEAD", "TITLE", "IFRAME", "OBJECT", "EMBED", "NOSCRIPT",
  "TEMPLATE", "SVG", "MATH", "TEXTAREA", "SELECT", "BUTTON", "META", "LINK",
]);
const STYLE_PROPS = ["color", "background-color", "text-align", "font-weight", "font-style", "text-decoration"];
const SAFE_HREF = /^(?:https?:|mailto:|tel:|\{\w+\})/i;
const BARE_DOMAIN = /^[\w.-]+\.[a-z]{2,}(?:[/?#].*)?$/i;

export function safeHref(raw) {
  const href = String(raw || "").trim();
  if (!href) return null;
  if (SAFE_HREF.test(href) || BARE_DOMAIN.test(href)) return href;
  return null;
}

function cleanStyle(el) {
  const keep = [];
  for (const prop of STYLE_PROPS) {
    const value = el.style.getPropertyValue(prop);
    if (value && !/url\s*\(/i.test(value)) keep.push(`${prop}: ${value}`);
  }
  return keep.join("; ");
}

/**
 * Keep only formatting tags/attributes (same whitelist as the backend).
 * `styles: false` also drops colours/alignment — used for pasted content,
 * whose colours come from another page (white text would vanish here).
 */
export function sanitizeHtml(html, { styles = true } = {}) {
  const doc = new DOMParser().parseFromString(`<body>${html || ""}</body>`, "text/html");
  const walk = (node) => {
    for (const child of [...node.childNodes]) {
      if (child.nodeType === Node.TEXT_NODE) continue;
      if (child.nodeType !== Node.ELEMENT_NODE) {
        child.remove();
        continue;
      }
      if (DROP_WITH_CONTENT.has(child.tagName)) {
        child.remove();
        continue;
      }
      walk(child);
      let el = child;
      if (el.tagName === "FONT") {
        // <font color> (older execCommand output) → <span style="color">
        const span = doc.createElement("span");
        if (el.getAttribute("color")) span.style.color = el.getAttribute("color");
        span.append(...el.childNodes);
        el.replaceWith(span);
        el = span;
      }
      if (!ALLOWED.has(el.tagName)) {
        el.replaceWith(...el.childNodes);
        continue;
      }
      const style = styles ? cleanStyle(el) : "";
      const href = el.tagName === "A" ? safeHref(el.getAttribute("href")) : null;
      for (const attr of [...el.attributes]) el.removeAttribute(attr.name);
      if (style) el.setAttribute("style", style);
      if (el.tagName === "A") {
        if (href) el.setAttribute("href", href);
        else el.replaceWith(...el.childNodes);
      }
    }
  };
  walk(doc.body);
  // Truly empty paragraphs (no text, no <br>) are editor debris, not spacing.
  doc.body.querySelectorAll("p").forEach((p) => {
    if (!p.childNodes.length) p.remove();
  });
  return doc.body.innerHTML;
}

/** Visible text of a body (HTML or plain) — for "is it empty?" checks. */
export function bodyText(body) {
  if (!looksLikeHtml(body)) return String(body || "");
  const doc = new DOMParser().parseFromString(`<body>${body}</body>`, "text/html");
  return doc.body.textContent || "";
}
