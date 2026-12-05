/**
 * EluInstnt — Message Templates tab (Send Mail screen)
 * ======================================================
 * Create / edit / delete reusable outreach emails. Subject and body take
 * {placeholders} that the backend fills per lead at send time; the preview
 * pane shows the filled result for one of the user's real leads.
 *
 * The body is written in a rich editor (bold, headings, lists, links, text
 * colour) and stored as HTML; sends carry that exact formatting
 * (backend/workers/email_html.py). Older plain-text templates open as
 * paragraphs and become rich once saved.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FileText, Loader2, Plus, Save, Sparkles, Trash2 } from "lucide-react";
import {
  createMessageTemplate,
  deleteMessageTemplate,
  listMessageTemplates,
  renderMessageTemplate,
  updateMessageTemplate,
} from "../api/client.js";
import { useConfirm } from "./ConfirmDialog.jsx";
import EmailBody from "./EmailBody.jsx";
import RichTextEditor from "./RichTextEditor.jsx";
import { bodyText, toEditorHtml } from "../lib/emailHtml.js";

const EMPTY = { name: "", subject: "", body: "" };

const EXAMPLE = {
  name: "Website intro",
  subject: "Quick idea for {business_name}",
  body:
    "<p>Hi {name},</p>" +
    "<p>I came across <b>{business_name}</b> while looking at {business_type} businesses in {city}, " +
    "and had a couple of ideas that could bring you more customers online.</p>" +
    "<p>We help businesses like yours with:</p>" +
    "<ul><li>fast, modern websites</li><li>simple SEO fixes that bring in local customers</li></ul>" +
    '<p>Would you be open to a quick <b>10-minute call</b> this week?</p>' +
    '<p>Best regards,<br>{sender_name}<br>{company_name}<br><a href="{company_website}">{company_website}</a></p>',
};

// A template as the editor holds it (plain-text bodies become paragraphs).
const toForm = (t) => ({ name: t.name, subject: t.subject, body: toEditorHtml(t.body) });

const errorText = (err) => err?.response?.data?.detail || err?.message || "Something went wrong.";

const fieldLabel = {
  fontSize: 11,
  fontWeight: 600,
  letterSpacing: 0.5,
  textTransform: "uppercase",
  color: "var(--color-text-tertiary)",
  marginBottom: 6,
};

export default function MessageTemplatesTab() {
  const confirm = useConfirm();
  const [templates, setTemplates] = useState(null); // null = loading
  const [placeholders, setPlaceholders] = useState([]);
  const [editing, setEditing] = useState(null); // null | "new" | template id
  const [form, setForm] = useState(EMPTY);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  // Placeholder chips insert into whichever field was focused last.
  const subjectRef = useRef(null);
  const editorRef = useRef(null);
  const lastFieldRef = useRef("body");

  const saved = typeof editing === "number" ? templates?.find((t) => t.id === editing) : null;
  const savedForm = useMemo(() => (saved ? toForm(saved) : null), [saved]);
  const dirty = editing === "new"
    ? Boolean(form.name || form.subject || bodyText(form.body).trim())
    : Boolean(savedForm) &&
      (form.name !== savedForm.name || form.subject !== savedForm.subject || form.body !== savedForm.body);

  const load = useCallback(async (selectId) => {
    try {
      const data = await listMessageTemplates();
      const list = data.templates || [];
      setTemplates(list);
      setPlaceholders(data.placeholders || []);
      const pick = list.find((t) => t.id === selectId) || list[0];
      if (pick) {
        setEditing(pick.id);
        setForm(toForm(pick));
      } else {
        setEditing(null);
      }
    } catch (err) {
      setTemplates([]);
      setError(errorText(err));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Live preview, filled for a real lead (debounced while typing).
  useEffect(() => {
    if (editing === null || (!form.subject && !form.body)) {
      setPreview(null);
      return;
    }
    setPreviewLoading(true);
    const t = setTimeout(async () => {
      try {
        setPreview(await renderMessageTemplate({ subject: form.subject, body: form.body }));
      } catch {
        setPreview(null);
      }
      setPreviewLoading(false);
    }, 350);
    return () => clearTimeout(t);
  }, [editing, form.subject, form.body]);

  const confirmDiscard = async () =>
    !dirty ||
    confirm({
      title: "Discard unsaved changes?",
      message: "Your edits to this template haven't been saved yet.",
      confirmLabel: "Discard changes",
      cancelLabel: "Keep editing",
      tone: "warning",
    });

  const open = async (template) => {
    if (!(await confirmDiscard())) return;
    setError("");
    setEditing(template.id);
    setForm(toForm(template));
  };

  const startNew = async (initial = EMPTY) => {
    if (!(await confirmDiscard())) return;
    setError("");
    setEditing("new");
    setForm(initial);
  };

  const insertPlaceholder = (key) => {
    const token = `{${key}}`;
    if (lastFieldRef.current === "body") {
      editorRef.current?.insertText(token); // at the editor's caret
      return;
    }
    const el = subjectRef.current;
    const value = form.subject;
    const start = el?.selectionStart ?? value.length;
    const end = el?.selectionEnd ?? value.length;
    setForm((f) => ({ ...f, subject: value.slice(0, start) + token + value.slice(end) }));
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(start + token.length, start + token.length);
    });
  };

  const save = async () => {
    setSaving(true);
    setError("");
    try {
      const payload = { name: form.name.trim(), subject: form.subject.trim(), body: form.body };
      const result = editing === "new"
        ? await createMessageTemplate(payload)
        : await updateMessageTemplate(editing, payload);
      await load(result.id);
    } catch (err) {
      setError(errorText(err));
    }
    setSaving(false);
  };

  const remove = async () => {
    if (!saved) return;
    const confirmed = await confirm({
      title: `Delete the template “${saved.name}”?`,
      message: "You won't be able to pick it for single or bulk sends any more.",
      confirmLabel: "Delete template",
      tone: "danger",
    });
    if (!confirmed) return;
    try {
      await deleteMessageTemplate(saved.id);
      await load();
    } catch (err) {
      setError(errorText(err));
    }
  };

  if (templates === null) {
    return (
      <div style={{ display: "flex", alignItems: "center", gap: 8, padding: 40, color: "var(--color-text-tertiary)", fontSize: 13 }}>
        <Loader2 size={16} className="animate-pulse-glow" />
        Loading templates…
      </div>
    );
  }

  const canSave = !saving && dirty && form.name.trim() && form.subject.trim() && bodyText(form.body).trim();
  const setBody = (body) => setForm((f) => ({ ...f, body }));

  return (
    <div style={{ height: "100%", display: "flex", gap: 16 }}>
      {/* Template list */}
      <div style={{ width: 260, flexShrink: 0, display: "flex", flexDirection: "column", gap: 8, overflowY: "auto" }}>
        <button className="btn btn-primary" style={{ justifyContent: "center" }} onClick={() => startNew()}>
          <Plus size={14} />
          New template
        </button>
        {templates.map((t) => {
          const active = t.id === editing;
          return (
            <button
              key={t.id}
              onClick={() => open(t)}
              style={{
                textAlign: "left",
                padding: "10px 12px",
                borderRadius: "var(--radius-md)",
                border: `1px solid ${active ? "var(--color-brand-500)" : "var(--color-surface-300)"}`,
                background: active ? "var(--color-surface-200)" : "var(--color-surface-150)",
                cursor: "pointer",
                fontFamily: "var(--font-sans)",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)" }}>
                <FileText size={13} color="var(--color-brand-300)" />
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t.name}</span>
              </div>
              <div style={{ fontSize: 11.5, color: "var(--color-text-tertiary)", marginTop: 3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {t.subject}
              </div>
            </button>
          );
        })}
        {editing === "new" && (
          <div style={{ padding: "10px 12px", borderRadius: "var(--radius-md)", border: "1px dashed var(--color-brand-500)", fontSize: 13, color: "var(--color-text-secondary)" }}>
            {form.name.trim() || "Untitled template"} · unsaved
          </div>
        )}
      </div>

      {/* Editor + preview */}
      {editing === null ? (
        <div className="glass-card" style={{ flex: 1, alignSelf: "flex-start", textAlign: "center", padding: 36 }}>
          <FileText size={28} color="var(--color-brand-500)" />
          <div style={{ fontSize: 15, fontWeight: 600, color: "var(--color-text-primary)", marginTop: 12 }}>
            No templates yet
          </div>
          <p style={{ fontSize: 13, color: "var(--color-text-tertiary)", margin: "6px auto 18px", maxWidth: 440 }}>
            Write a message once and send it to a whole list. Placeholders like {"{business_name}"} and {"{city}"} are
            filled in for every lead.
          </p>
          <div style={{ display: "flex", gap: 8, justifyContent: "center" }}>
            <button className="btn btn-primary" onClick={() => startNew(EXAMPLE)}>
              <Sparkles size={14} />
              Start from an example
            </button>
            <button className="btn btn-secondary" onClick={() => startNew()}>
              Blank template
            </button>
          </div>
        </div>
      ) : (
        <div style={{ flex: 1, minWidth: 0, display: "grid", gridTemplateColumns: "minmax(0, 1.25fr) minmax(0, 1fr)", gap: 16, overflowY: "auto", alignItems: "start" }}>
          <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div>
              <div style={fieldLabel}>Template name</div>
              <input
                className="input"
                value={form.name}
                onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                placeholder="e.g. Website intro"
              />
            </div>
            <div>
              <div style={fieldLabel}>Subject</div>
              <input
                ref={subjectRef}
                className="input"
                value={form.subject}
                onFocus={() => (lastFieldRef.current = "subject")}
                onChange={(e) => setForm((f) => ({ ...f, subject: e.target.value }))}
                placeholder="e.g. Quick idea for {business_name}"
              />
            </div>
            <div>
              <div style={fieldLabel}>Message</div>
              <RichTextEditor
                ref={editorRef}
                value={form.body}
                onChange={setBody}
                onFocus={() => (lastFieldRef.current = "body")}
                placeholder="Hi {name}, …"
                minHeight={300}
              />
            </div>
            <div>
              <div style={fieldLabel}>Insert placeholder</div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {placeholders.map((p) => (
                  <button
                    key={p.key}
                    type="button"
                    title={p.description}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => insertPlaceholder(p.key)}
                    style={{
                      padding: "3px 9px",
                      borderRadius: 99,
                      border: "1px solid var(--color-surface-300)",
                      background: "var(--color-surface-200)",
                      color: "var(--color-brand-300)",
                      fontSize: 11.5,
                      fontFamily: "ui-monospace, Menlo, monospace",
                      cursor: "pointer",
                    }}
                  >
                    {`{${p.key}}`}
                  </button>
                ))}
              </div>
            </div>
            {error && <div style={{ fontSize: 12.5, color: "var(--color-accent-red)" }}>{error}</div>}
            <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
              {saved && (
                <button className="btn btn-danger" onClick={remove}>
                  <Trash2 size={14} />
                  Delete
                </button>
              )}
              <button
                className="btn btn-primary"
                onClick={save}
                disabled={!canSave}
                style={canSave ? undefined : { opacity: 0.5, cursor: "not-allowed" }}
              >
                {saving ? <Loader2 size={14} className="animate-pulse-glow" /> : <Save size={14} />}
                {editing === "new" ? "Save template" : "Save changes"}
              </button>
            </div>
          </div>

          <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <div style={{ fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)" }}>Preview</div>
              <div style={{ fontSize: 11.5, color: "var(--color-text-tertiary)", display: "flex", alignItems: "center", gap: 6 }}>
                {previewLoading && <Loader2 size={12} className="animate-pulse-glow" />}
                {preview?.lead?.business_name ? `Filled for ${preview.lead.business_name}` : "Sample lead"}
              </div>
            </div>
            {preview ? (
              <>
                <div style={{ fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)", paddingBottom: 10, borderBottom: "1px solid var(--color-surface-300)" }}>
                  {preview.subject || <span style={{ color: "var(--color-text-muted)" }}>(no subject)</span>}
                </div>
                <EmailBody body={preview.body} paper />
                <div style={{ fontSize: 11.5, color: "var(--color-text-muted)" }}>
                  Recipients get this exact formatting; email apps that only show plain text get a clean text version.
                </div>
              </>
            ) : (
              <div style={{ fontSize: 12.5, color: "var(--color-text-muted)" }}>
                Start typing to see how the email reads for a real lead.
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
