"""
EluInstnt — rich (HTML) email bodies
====================================
Message templates written in the Send Mail rich editor are HTML (bold,
headings, lists, links, text colour). Plain AI drafts stay plain text. This
module makes the rich ones safe and identical in the recipient's inbox:

  looks_like_html(text)  — True for rich-editor bodies, False for plain drafts
  sanitize(html)         — keep only formatting tags/attributes (no scripts,
                           event handlers, images, iframes, url() styles)
  to_email_html(html)    — sanitized, with inline styles (Gmail / Outlook drop
                           <style> blocks) and https:// on bare-domain links —
                           the text/html part recipients see
  to_plaintext(html)     — the text/plain alternative (lists as "• ", links as
                           "text (url)")
  escape_value(v)        — for filling {placeholders} inside HTML

The browser editor (src/lib/emailHtml.js) applies the same whitelist and the
same look (.email-paper in globals.css), so what you write is what they get.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Optional

_HTML_HINT_RE = re.compile(
    r"</(?:p|div|b|strong|i|em|u|s|a|li|ul|ol|h[1-6]|span|blockquote|font)\s*>|<br\s*/?>",
    re.I,
)


def looks_like_html(text: Optional[str]) -> bool:
    return bool(text and _HTML_HINT_RE.search(text))


def escape_value(value: str) -> str:
    return html.escape(value or "", quote=True)


# --------------------------------------------------------------------------- #
# Whitelist
# --------------------------------------------------------------------------- #
_ALLOWED = {
    "p", "br", "div", "span", "b", "strong", "i", "em", "u", "s", "strike",
    "h1", "h2", "h3", "h4", "ul", "ol", "li", "a", "blockquote",
}
_VOID = {"br"}
# Dropped together with everything inside them.
_DROP_WITH_CONTENT = {
    "script", "style", "head", "title", "iframe", "object", "embed", "noscript",
    "template", "svg", "math", "textarea", "select", "button",
}
_STYLE_PROPS = {"color", "background-color", "text-align", "font-weight", "font-style", "text-decoration"}
_STYLE_VALUE_RE = re.compile(r"^[#\w\s.,%()\-]+$")
_SAFE_HREF_RE = re.compile(r"^(?:https?:|mailto:|tel:|\{\w+\})", re.I)
_BARE_DOMAIN_RE = re.compile(r"^[\w.-]+\.[a-z]{2,}(?:[/?#].*)?$", re.I)

# Email-client look, mirrored by .email-paper in the app.
_TAG_STYLES = {
    "p": "margin:0 0 14px",
    "div": "margin:0",
    "h1": "margin:20px 0 10px;font-size:24px;line-height:1.3;font-weight:700;color:#111",
    "h2": "margin:18px 0 8px;font-size:20px;line-height:1.3;font-weight:700;color:#111",
    "h3": "margin:16px 0 6px;font-size:16px;line-height:1.35;font-weight:700;color:#111",
    "h4": "margin:14px 0 6px;font-size:14px;line-height:1.4;font-weight:700;color:#111",
    "ul": "margin:0 0 14px;padding-left:22px",
    "ol": "margin:0 0 14px;padding-left:22px",
    "li": "margin:0 0 4px",
    "a": "color:#2563eb;text-decoration:underline",
    "blockquote": "margin:0 0 14px;padding-left:12px;border-left:3px solid #d4d4d8;color:#52525b",
}
_WRAPPER_STYLE = (
    "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;"
    "font-size:14px;line-height:1.6;color:#222222"
)


def _clean_style(raw: str) -> str:
    keep = []
    for decl in (raw or "").split(";"):
        if ":" not in decl:
            continue
        prop, value = (part.strip() for part in decl.split(":", 1))
        prop = prop.lower()
        if prop in _STYLE_PROPS and value and "url" not in value.lower() and _STYLE_VALUE_RE.match(value):
            keep.append(f"{prop}:{value}")
    return ";".join(keep)


def _clean_href(raw: str, *, for_email: bool) -> Optional[str]:
    href = (raw or "").strip()
    if not href:
        return None
    if _SAFE_HREF_RE.match(href):
        return href
    if _BARE_DOMAIN_RE.match(href):  # "example.com/page" → https://example.com/page
        return f"https://{href}" if for_email else href
    return None  # javascript:, data:, relative paths…


class _Sanitizer(HTMLParser):
    def __init__(self, *, inline_styles: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.inline_styles = inline_styles
        self.out: list[str] = []
        self.open: list[str] = []   # allowed tags currently open (for balancing)
        self.drop_depth = 0         # >0 while inside a _DROP_WITH_CONTENT element

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _DROP_WITH_CONTENT:
            if tag not in _VOID:
                self.drop_depth += 1
            return
        if self.drop_depth:
            return
        if tag == "font":
            # <font color> (older execCommand output) → <span style="color">
            color = dict(attrs).get("color")
            tag, attrs = "span", ([("style", f"color:{color}")] if color else [])
        if tag not in _ALLOWED:
            return
        a = dict((k.lower(), v or "") for k, v in attrs)
        parts = []
        style = _clean_style(a.get("style", ""))
        if tag == "a":
            href = _clean_href(a.get("href", ""), for_email=self.inline_styles)
            if not href:
                return  # no usable link: keep only the text
            parts.append(f' href="{html.escape(href, quote=True)}"')
            if self.inline_styles:
                parts.append(' target="_blank" rel="noopener"')
        if self.inline_styles and tag in _TAG_STYLES:
            # User colour / alignment after the base so it wins.
            style = ";".join(s for s in (_TAG_STYLES[tag], style) if s)
        if style:
            parts.append(f' style="{html.escape(style, quote=True)}"')
        self.out.append(f"<{tag}{''.join(parts)}>")
        if tag not in _VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        tag = tag.lower()
        if tag not in _VOID and self.open and self.open[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _DROP_WITH_CONTENT:
            self.drop_depth = max(0, self.drop_depth - 1)
            return
        if self.drop_depth:
            return
        if tag == "font":
            tag = "span"
        if tag in _VOID or tag not in self.open:
            return
        # Close anything left open inside it first (keeps the output balanced).
        while self.open:
            t = self.open.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.drop_depth:
            self.out.append(html.escape(data, quote=False))

    def result(self) -> str:
        while self.open:
            self.out.append(f"</{self.open.pop()}>")
        return "".join(self.out)


def sanitize(raw_html: str) -> str:
    p = _Sanitizer(inline_styles=False)
    p.feed(raw_html or "")
    p.close()
    return p.result()


def to_email_html(raw_html: str) -> str:
    p = _Sanitizer(inline_styles=True)
    p.feed(raw_html or "")
    p.close()
    return f'<div style="{_WRAPPER_STYLE}">{p.result()}</div>'


# --------------------------------------------------------------------------- #
# Plain-text alternative
# --------------------------------------------------------------------------- #
_BLOCKS = {"p", "div", "h1", "h2", "h3", "h4", "ul", "ol", "blockquote"}


class _TextOut(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.lists: list[list] = []  # stack of [kind, counter]
        self.href: Optional[str] = None
        self.link_text: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _DROP_WITH_CONTENT:
            self.skip += 1
        elif tag == "br":
            self.parts.append("\n")
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
            self.parts.append("\n")
        elif tag == "li":
            prefix = "• "
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                prefix = f"{self.lists[-1][1]}. "
            self.parts.append("\n" + "  " * max(0, len(self.lists) - 1) + prefix)
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag == "a":
            # Same link rules as the HTML part: unsafe hrefs never surface.
            self.href = _clean_href(dict(attrs).get("href") or "", for_email=True) or ""
            self.link_text = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _DROP_WITH_CONTENT:
            self.skip = max(0, self.skip - 1)
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.parts.append("\n")
        elif tag in _BLOCKS:
            self.parts.append("\n\n" if tag in ("p", "h1", "h2", "h3", "h4", "blockquote") else "\n")
        elif tag == "a" and self.href is not None:
            text = "".join(self.link_text).strip()
            href = self.href.removeprefix("mailto:")
            if href and href != text:
                self.parts.append(f" ({self.href})")
            self.href = None

    def handle_data(self, data):
        if self.skip:
            return
        self.parts.append(data)
        if self.href is not None:
            self.link_text.append(data)


def to_plaintext(raw_html: str) -> str:
    p = _TextOut()
    p.feed(raw_html or "")
    p.close()
    text = "".join(p.parts).replace(" ", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).rstrip() for ln in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
