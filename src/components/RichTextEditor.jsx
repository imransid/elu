/**
 * EluInstnt — Rich text editor (email bodies)
 * ============================================
 * A small contentEditable editor for message templates: bold, italic,
 * underline, H2/H3, bullet + numbered lists, links, text colour, clear
 * formatting, undo/redo. Its output is the HTML the backend sends (sanitized
 * there and here, src/lib/emailHtml.js). The writing area is a white "email
 * page" (.email-paper) so colours look exactly as recipients will see them.
 *
 * Uncontrolled inside: `value` is written into the DOM only when it changes
 * from outside (e.g. switching templates); typing reports through onChange
 * without re-rendering the DOM, so the caret never jumps.
 * Ref API: insertText(text) at the caret (or the end) — used for {placeholders}.
 * Electron has no window.prompt, so links use a small inline popover.
 */

import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import {
  Baseline,
  Bold,
  Check,
  Heading2,
  Heading3,
  Italic,
  Link as LinkIcon,
  List,
  ListOrdered,
  Redo2,
  RemoveFormatting,
  Underline,
  Undo2,
  Unlink,
  X,
} from "lucide-react";
import { safeHref, sanitizeHtml } from "../lib/emailHtml.js";

const COLORS = [
  { name: "Default", value: "#222222" },
  { name: "Gray", value: "#6b7280" },
  { name: "Red", value: "#dc2626" },
  { name: "Orange", value: "#ea580c" },
  { name: "Amber", value: "#d97706" },
  { name: "Green", value: "#16a34a" },
  { name: "Teal", value: "#0d9488" },
  { name: "Blue", value: "#2563eb" },
  { name: "Purple", value: "#7c3aed" },
  { name: "Pink", value: "#db2777" },
];

const isEmpty = (el) => !el.textContent.trim() && !el.querySelector("li");

const escapeHtml = (s) =>
  String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// "example.com" → https://example.com, "a@b.co" → mailto:a@b.co; {placeholders} stay.
function normalizeUrl(raw) {
  const url = raw.trim();
  if (!url || /^(https?:|mailto:|tel:|\{)/i.test(url)) return url;
  if (/^[^\s/@]+@[^\s/@]+\.[a-z]{2,}$/i.test(url)) return `mailto:${url}`;
  return `https://${url}`;
}

function ToolButton({ icon: Icon, label, active, onClick, disabled, children }) {
  return (
    <button
      type="button"
      className={`rte-btn${active ? " is-active" : ""}`}
      title={label}
      aria-label={label}
      aria-pressed={active === undefined ? undefined : active}
      onMouseDown={(e) => e.preventDefault()} // keep the text selection
      onClick={onClick}
      disabled={disabled}
    >
      <Icon size={15} />
      {children}
    </button>
  );
}

const RichTextEditor = forwardRef(function RichTextEditor(
  { value, onChange, placeholder = "", minHeight = 260, onFocus, disabled = false },
  ref,
) {
  const rootRef = useRef(null);
  const areaRef = useRef(null);
  const lastHtml = useRef(null);
  const rangeRef = useRef(null); // last caret / selection inside the editor
  const [state, setState] = useState({});
  const [panel, setPanel] = useState(null); // null | "link" | "color"
  const [linkUrl, setLinkUrl] = useState("");
  const [linkError, setLinkError] = useState("");
  const [empty, setEmpty] = useState(true);
  const [focused, setFocused] = useState(false);
  const [color, setColor] = useState(COLORS[0].value);

  // Outside value → DOM (template switch). Our own edits don't round-trip.
  useEffect(() => {
    const el = areaRef.current;
    if (!el || value === lastHtml.current) return;
    el.innerHTML = value || "";
    lastHtml.current = value;
    rangeRef.current = null;
    setEmpty(isEmpty(el));
  }, [value]);

  // Reported HTML is re-parsed + whitelisted: tidy, and what the backend sends.
  const emit = useCallback(() => {
    const el = areaRef.current;
    const html = isEmpty(el) ? "" : sanitizeHtml(el.innerHTML);
    lastHtml.current = html;
    setEmpty(!html);
    onChange?.(html);
  }, [onChange]);

  const saveRange = useCallback(() => {
    const sel = window.getSelection();
    if (sel.rangeCount && areaRef.current?.contains(sel.anchorNode)) {
      rangeRef.current = sel.getRangeAt(0).cloneRange();
    }
  }, []);

  const restoreRange = useCallback(() => {
    const el = areaRef.current;
    el.focus();
    const sel = window.getSelection();
    sel.removeAllRanges();
    if (rangeRef.current && el.contains(rangeRef.current.startContainer)) {
      sel.addRange(rangeRef.current);
    } else {
      const r = document.createRange();
      r.selectNodeContents(el);
      r.collapse(false); // caret at the end
      sel.addRange(r);
    }
  }, []);

  const anchorAtCaret = () => {
    const sel = window.getSelection();
    const node = sel.anchorNode?.nodeType === 1 ? sel.anchorNode : sel.anchorNode?.parentElement;
    const a = node?.closest?.("a");
    return a && areaRef.current?.contains(a) ? a : null;
  };

  // Toolbar highlight follows the caret.
  const refresh = useCallback(() => {
    const sel = window.getSelection();
    if (!sel.rangeCount || !areaRef.current?.contains(sel.anchorNode)) return;
    saveRange();
    const q = (c) => {
      try {
        return document.queryCommandState(c);
      } catch {
        return false;
      }
    };
    let block = "";
    try {
      block = String(document.queryCommandValue("formatBlock") || "").toLowerCase();
    } catch {
      /* not supported */
    }
    setState({
      bold: q("bold"),
      italic: q("italic"),
      underline: q("underline"),
      ul: q("insertUnorderedList"),
      ol: q("insertOrderedList"),
      h2: block === "h2",
      h3: block === "h3",
      link: Boolean(anchorAtCaret()),
    });
  }, [saveRange]);

  useEffect(() => {
    document.addEventListener("selectionchange", refresh);
    return () => document.removeEventListener("selectionchange", refresh);
  }, [refresh]);

  // Close a popover on any click outside the editor.
  useEffect(() => {
    if (!panel) return undefined;
    const onDown = (e) => {
      if (!rootRef.current?.contains(e.target)) setPanel(null);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [panel]);

  // Chrome can create a list INSIDE the current <p> (<p><ul>…</ul></p>),
  // which leaves blank paragraphs in the email. Lift such lists out, keeping
  // the caret where it was (the moved nodes are the same objects).
  const liftListsOutOfParagraphs = () => {
    const el = areaRef.current;
    const nested = el.querySelectorAll("p > ul, p > ol");
    if (!nested.length) return;
    const sel = window.getSelection();
    const r = sel.rangeCount ? sel.getRangeAt(0) : null;
    const at = r && [r.startContainer, r.startOffset, r.endContainer, r.endOffset];
    nested.forEach((list) => {
      const p = list.parentElement;
      const rest = document.createElement("p");
      while (list.nextSibling) rest.appendChild(list.nextSibling);
      p.after(list);
      if (rest.textContent.trim() || rest.querySelector("br")) list.after(rest);
      if (!p.textContent.trim()) p.remove();
    });
    if (at) {
      try {
        const nr = document.createRange();
        nr.setStart(at[0], at[1]);
        nr.setEnd(at[2], at[3]);
        sel.removeAllRanges();
        sel.addRange(nr);
      } catch {
        /* caret node gone — leave the browser's caret */
      }
    }
  };

  const exec = (command, arg = null) => {
    if (disabled) return;
    restoreRange();
    // Colour as <span style="color">; everything else as plain tags (<b>, <i>…).
    document.execCommand("styleWithCSS", false, command === "foreColor");
    document.execCommand(command, false, arg);
    if (command === "insertUnorderedList" || command === "insertOrderedList") liftListsOutOfParagraphs();
    emit();
    refresh();
  };

  const toggleBlock = (tag) => exec("formatBlock", state[tag] ? "<p>" : `<${tag}>`);

  useImperativeHandle(ref, () => ({
    insertText(text) {
      if (disabled) return;
      restoreRange();
      document.execCommand("insertText", false, text);
      emit();
    },
    focus: restoreRange,
  }));

  const openLink = () => {
    saveRange();
    setLinkUrl(anchorAtCaret()?.getAttribute("href") || "");
    setLinkError("");
    setPanel((p) => (p === "link" ? null : "link"));
  };

  const applyLink = () => {
    const url = normalizeUrl(linkUrl);
    if (!url || !safeHref(url)) {
      setLinkError("Enter a web address, an email address or a {placeholder}.");
      return;
    }
    restoreRange();
    const sel = window.getSelection();
    const a = anchorAtCaret();
    if (a && sel.isCollapsed) {
      // Caret inside an existing link: change that link's address.
      const r = document.createRange();
      r.selectNodeContents(a);
      sel.removeAllRanges();
      sel.addRange(r);
    }
    document.execCommand("styleWithCSS", false, false);
    if (sel.isCollapsed) {
      // Nothing selected: the address itself becomes the link text.
      document.execCommand("insertHTML", false, `<a href="${escapeHtml(url)}">${escapeHtml(linkUrl.trim())}</a>`);
    } else {
      document.execCommand("createLink", false, url);
    }
    setPanel(null);
    emit();
    refresh();
  };

  const removeLink = () => {
    restoreRange();
    const sel = window.getSelection();
    const a = anchorAtCaret();
    if (a && sel.isCollapsed) {
      const r = document.createRange();
      r.selectNodeContents(a);
      sel.removeAllRanges();
      sel.addRange(r);
    }
    document.execCommand("unlink");
    setPanel(null);
    emit();
    refresh();
  };

  const pickColor = (value) => {
    setColor(value);
    setPanel(null);
    exec("foreColor", value);
  };

  // Paste keeps structure (bold, lists, links) but not foreign colours/fonts.
  const onPaste = (e) => {
    e.preventDefault();
    const html = e.clipboardData.getData("text/html");
    const text = e.clipboardData.getData("text/plain");
    document.execCommand("styleWithCSS", false, false);
    if (html) document.execCommand("insertHTML", false, sanitizeHtml(html, { styles: false }));
    else document.execCommand("insertText", false, text);
    emit();
  };

  const onKeyDown = (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openLink();
    }
  };

  const handleFocus = () => {
    setFocused(true);
    document.execCommand("defaultParagraphSeparator", false, "p");
    const el = areaRef.current;
    if (isEmpty(el) && !el.querySelector("p")) {
      // Start inside a paragraph so the first line is a <p> like the rest.
      el.innerHTML = "<p><br></p>";
      const r = document.createRange();
      r.setStart(el.firstChild, 0);
      r.collapse(true);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
    }
    onFocus?.();
  };

  return (
    <div ref={rootRef} className={`rte${focused ? " is-focused" : ""}${disabled ? " is-disabled" : ""}`}>
      <div className="rte-toolbar" role="toolbar" aria-label="Formatting">
        <ToolButton icon={Bold} label="Bold (Ctrl+B)" active={!!state.bold} onClick={() => exec("bold")} disabled={disabled} />
        <ToolButton icon={Italic} label="Italic (Ctrl+I)" active={!!state.italic} onClick={() => exec("italic")} disabled={disabled} />
        <ToolButton icon={Underline} label="Underline (Ctrl+U)" active={!!state.underline} onClick={() => exec("underline")} disabled={disabled} />
        <ToolButton icon={Heading2} label="Heading" active={!!state.h2} onClick={() => toggleBlock("h2")} disabled={disabled} />
        <ToolButton icon={Heading3} label="Subheading" active={!!state.h3} onClick={() => toggleBlock("h3")} disabled={disabled} />
        <span className="rte-sep" />
        <ToolButton icon={List} label="Bullet list" active={!!state.ul} onClick={() => exec("insertUnorderedList")} disabled={disabled} />
        <ToolButton icon={ListOrdered} label="Numbered list" active={!!state.ol} onClick={() => exec("insertOrderedList")} disabled={disabled} />
        <span className="rte-sep" />
        <ToolButton icon={Baseline} label="Text colour" active={panel === "color"} onClick={() => { saveRange(); setPanel((p) => (p === "color" ? null : "color")); }} disabled={disabled}>
          <span className="rte-color-bar" style={{ background: color }} />
        </ToolButton>
        <ToolButton icon={LinkIcon} label="Add link (Ctrl+K)" active={!!state.link || panel === "link"} onClick={openLink} disabled={disabled} />
        <ToolButton icon={Unlink} label="Remove link" onClick={removeLink} disabled={disabled || !state.link} />
        <span className="rte-sep" />
        <ToolButton icon={RemoveFormatting} label="Clear formatting" onClick={() => { exec("removeFormat"); exec("formatBlock", "<p>"); }} disabled={disabled} />
        <ToolButton icon={Undo2} label="Undo (Ctrl+Z)" onClick={() => exec("undo")} disabled={disabled} />
        <ToolButton icon={Redo2} label="Redo (Ctrl+Y)" onClick={() => exec("redo")} disabled={disabled} />
      </div>

      {panel === "link" && (
        <div className="rte-popover" style={{ width: 360 }}>
          <input
            className="input"
            autoFocus
            value={linkUrl}
            onChange={(e) => {
              setLinkUrl(e.target.value);
              setLinkError("");
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                applyLink();
              } else if (e.key === "Escape") {
                setPanel(null);
              }
            }}
            placeholder="https://… , name@company.com or {website}"
            style={{ flex: 1 }}
          />
          <button type="button" className="btn btn-primary" style={{ padding: "6px 10px" }} onClick={applyLink} title="Apply link">
            <Check size={14} />
          </button>
          <button type="button" className="btn btn-ghost" style={{ padding: "6px 8px" }} onClick={() => setPanel(null)} title="Cancel">
            <X size={14} />
          </button>
          {linkError && <div className="rte-popover-error">{linkError}</div>}
        </div>
      )}

      {panel === "color" && (
        <div className="rte-popover rte-colors" role="listbox" aria-label="Text colour">
          {COLORS.map((c) => (
            <button
              key={c.value}
              type="button"
              className={`rte-swatch${c.value === color ? " is-active" : ""}`}
              title={c.name}
              aria-label={c.name}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => pickColor(c.value)}
              style={{ background: c.value }}
            />
          ))}
        </div>
      )}

      <div
        ref={areaRef}
        className="rte-content email-paper"
        contentEditable={!disabled}
        suppressContentEditableWarning
        role="textbox"
        aria-multiline="true"
        aria-label={placeholder || "Message"}
        data-placeholder={placeholder}
        data-empty={empty ? "true" : "false"}
        style={{ minHeight }}
        onInput={emit}
        onFocus={handleFocus}
        onBlur={() => {
          saveRange();
          setFocused(false);
        }}
        onKeyUp={refresh}
        onMouseUp={refresh}
        onKeyDown={onKeyDown}
        onPaste={onPaste}
      />
    </div>
  );
});

export default RichTextEditor;
