/**
 * EluInstnt — Mailer Screen
 * ===========================
 * Three tabs:
 *   1. Inbox    — list of unread messages from IMAP
 *   2. Compose  — send a one-off email with attachments + signature
 *   3. Status   — SMTP + IMAP connection health, signature editor
 *
 * Compose tab features:
 *   - Multiple file attachments (drag-drop OR file picker), 15MB total cap
 *   - Auto-signature toggle (on by default)
 *   - Signature stored in DB via /api/mailer/signature, editable from
 *     the Status tab
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  Inbox,
  Mail,
  Paperclip,
  Plus,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  SquarePen,
  Trash2,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import {
  addMailerAccount,
  createSignatureTemplate,
  deleteMailerAccount,
  deleteSignatureTemplate,
  getMailerInbox,
  getMailerMessage,
  getMailerSent,
  getMailerSignature,
  getMailerStatus,
  listMailerAccounts,
  listSignatureTemplates,
  sendManualEmail,
  sendTestApplication,
  setAccountPersonal,
  setAccountSignature,
  setActiveMailerAccount,
  setMailerSignature,
  testMailerAccount,
  updateSignatureTemplate,
  uploadAccountCv,
} from "../api/client.js";
import { useConfirm } from "../components/ConfirmDialog.jsx";

const POLL_STATUS_MS = 60 * 1000;
const MAX_TOTAL_BYTES = 15 * 1024 * 1024; // matches backend cap
const MAX_FILE_COUNT = 10;

function timeAgo(iso) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  const now = Date.now();
  const sec = Math.max(1, Math.round((now - then) / 1000));
  if (sec < 60) return `${sec}s ago`;
  if (sec < 3600) return `${Math.round(sec / 60)}m ago`;
  if (sec < 86400) return `${Math.round(sec / 3600)}h ago`;
  if (sec < 86400 * 7) return `${Math.round(sec / 86400)}d ago`;
  return new Date(iso).toLocaleDateString();
}

function formatBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

// ----- Connection badge ----------------------------------------------------
function ConnectionBadge({ status, loading }) {
  if (loading && !status) {
    return (
      <div style={badgeStyle("#444")}>
        <RefreshCw size={12} className="spin" />
        Checking…
      </div>
    );
  }
  if (!status) {
    return (
      <div style={badgeStyle("#888")}>
        <WifiOff size={12} />
        Unknown
      </div>
    );
  }
  if (status.fully_connected) {
    return (
      <div style={badgeStyle("#10b981")}>
        <Wifi size={12} />
        Connected
      </div>
    );
  }
  if (status.smtp_ok || status.imap_ok) {
    return (
      <div style={badgeStyle("#f59e0b")}>
        <ShieldAlert size={12} />
        Partial: {status.smtp_ok ? "SMTP" : "IMAP"} only
      </div>
    );
  }
  return (
    <div style={badgeStyle("#ef4444")}>
      <WifiOff size={12} />
      Disconnected
    </div>
  );
}

function badgeStyle(color) {
  return {
    display: "inline-flex",
    alignItems: "center",
    gap: "6px",
    padding: "4px 10px",
    background: `${color}20`,
    color,
    borderRadius: "999px",
    fontSize: "12px",
    fontWeight: 500,
  };
}

// ----- Inbox tab (unchanged from previous version) -------------------------
// Shared mailbox view used by both the Inbox and Sent tabs. ``folder`` is
// "inbox" or "sent"; the only differences are which endpoint loads the list,
// the copy, and whether each row shows the sender (inbox) or recipient (sent).
function MailboxView({ status, accountId = 0, folder = "inbox" }) {
  const isSent = folder === "sent";
  const [inbox, setInbox] = useState(null);
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = isSent
        ? await getMailerSent(50, accountId)
        : await getMailerInbox(50, accountId);
      setInbox(data);
    } catch (err) {
      setInbox({ count: 0, messages: [], error: err.message });
    }
    setLoading(false);
  }, [accountId, isSent]);

  useEffect(() => {
    // Re-fetch whenever IMAP comes up OR the selected account changes.
    setSelected(null);
    if (status?.imap_ok) load();
  }, [status?.imap_ok, accountId, load]);

  const openMessage = async (uid) => {
    setSelected({ uid, loading: true });
    try {
      setSelected(await getMailerMessage(uid, accountId, folder));
    } catch (err) {
      setSelected({ uid, error: err.message });
    }
  };

  if (!status?.imap_ok) {
    return (
      <div
        style={{
          padding: "40px",
          textAlign: "center",
          color: "var(--color-text-muted)",
        }}
      >
        <WifiOff size={32} style={{ opacity: 0.5, marginBottom: 12 }} />
        <div style={{ fontSize: 14, marginBottom: 4 }}>
          IMAP is not connected.
        </div>
        <div style={{ fontSize: 12 }}>
          {status?.imap_error ||
            "Configure IMAP credentials in .env to view your inbox."}
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", height: "100%", gap: 12 }}>
      <div
        style={{
          flex: "0 0 380px",
          borderRight: "1px solid var(--color-surface-300)",
          overflow: "auto",
          paddingRight: 12,
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            marginBottom: 12,
          }}
        >
          <div style={{ fontSize: 13, color: "var(--color-text-tertiary)" }}>
            {loading
              ? "Loading…"
              : `${inbox?.count ?? 0} ${isSent ? "sent" : "unread"}`}
          </div>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={load}
            disabled={loading}
            title={isSent ? "Refresh sent" : "Refresh inbox"}
          >
            <RefreshCw size={12} />
          </button>
        </div>

        {loading && !inbox && (
          <div
            style={{
              color: "var(--color-text-muted)",
              fontSize: 12,
              padding: "20px 0",
            }}
          >
            {isSent ? "Fetching sent messages…" : "Fetching unread messages…"}
          </div>
        )}
        {inbox && inbox.count === 0 && (
          <div
            style={{
              padding: "40px 20px",
              textAlign: "center",
              color: "var(--color-text-muted)",
            }}
          >
            {isSent ? (
              <Send size={28} style={{ opacity: 0.5, marginBottom: 8 }} />
            ) : (
              <Inbox size={28} style={{ opacity: 0.5, marginBottom: 8 }} />
            )}
            <div style={{ fontSize: 13 }}>
              {isSent ? "No sent messages." : "No unread messages."}
            </div>
          </div>
        )}

        {inbox?.messages?.map((msg) => (
          <button
            key={msg.uid}
            type="button"
            onClick={() => openMessage(msg.uid)}
            style={{
              display: "block",
              width: "100%",
              textAlign: "left",
              padding: "10px 12px",
              marginBottom: 6,
              background:
                selected?.uid === msg.uid
                  ? "var(--color-surface-300)"
                  : "var(--color-surface-200)",
              border: "1px solid var(--color-surface-300)",
              borderRadius: "var(--radius-md)",
              cursor: "pointer",
              color: "var(--color-text-primary)",
            }}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                fontSize: 12,
                marginBottom: 2,
              }}
            >
              <span
                style={{
                  fontWeight: 600,
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  maxWidth: "60%",
                }}
              >
                {msg.from_name || msg.from_email}
              </span>
              <span style={{ color: "var(--color-text-muted)", fontSize: 11 }}>
                {timeAgo(msg.date)}
              </span>
            </div>
            <div
              style={{
                fontSize: 13,
                fontWeight: 500,
                marginBottom: 4,
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {msg.subject}
            </div>
            <div
              style={{
                fontSize: 12,
                color: "var(--color-text-secondary)",
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {msg.preview}
            </div>
          </button>
        ))}
      </div>

      <div style={{ flex: 1, overflow: "auto", padding: "0 4px" }}>
        {!selected && (
          <div
            style={{
              padding: "40px",
              textAlign: "center",
              color: "var(--color-text-muted)",
            }}
          >
            Select a message to read it.
          </div>
        )}
        {selected?.loading && (
          <div style={{ padding: 20, color: "var(--color-text-muted)" }}>
            Loading message…
          </div>
        )}
        {selected?.error && (
          <div style={{ padding: 20, color: "#ef4444" }}>
            Error: {selected.error}
          </div>
        )}
        {selected &&
          !selected.loading &&
          !selected.error &&
          selected.body !== undefined && (
            <div>
              <div style={{ marginBottom: 12 }}>
                <div
                  style={{
                    fontSize: 16,
                    fontWeight: 600,
                    color: "var(--color-text-primary)",
                    marginBottom: 4,
                  }}
                >
                  {selected.subject}
                </div>
                <div
                  style={{ fontSize: 12, color: "var(--color-text-tertiary)" }}
                >
                  {isSent ? "To " : "From "}
                  {selected.from_name || selected.from_email}
                  {selected.from_name && (
                    <span style={{ color: "var(--color-text-muted)" }}>
                      {" "}
                      · {selected.from_email}
                    </span>
                  )}
                  {selected.date && (
                    <span style={{ color: "var(--color-text-muted)" }}>
                      {" "}
                      · {timeAgo(selected.date)}
                    </span>
                  )}
                </div>
              </div>
              <div
                style={{
                  fontSize: 13,
                  color: "var(--color-text-secondary)",
                  whiteSpace: "pre-wrap",
                  lineHeight: 1.6,
                  padding: 16,
                  background: "var(--color-surface-200)",
                  border: "1px solid var(--color-surface-300)",
                  borderRadius: "var(--radius-md)",
                }}
              >
                {selected.body || "(empty body)"}
              </div>
            </div>
          )}
      </div>
    </div>
  );
}

// ----- Attachment chip (small visual element per file) ---------------------
function AttachmentChip({ file, onRemove }) {
  return (
    <div
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 8,
        padding: "4px 8px 4px 10px",
        background: "var(--color-surface-300)",
        border: "1px solid var(--color-surface-400, var(--color-surface-300))",
        borderRadius: 999,
        fontSize: 11,
        color: "var(--color-text-secondary)",
        maxWidth: 280,
      }}
    >
      <Paperclip size={11} style={{ flexShrink: 0 }} />
      <span
        style={{
          whiteSpace: "nowrap",
          overflow: "hidden",
          textOverflow: "ellipsis",
        }}
      >
        {file.name}
      </span>
      <span style={{ color: "var(--color-text-muted)", fontSize: 10 }}>
        {formatBytes(file.size)}
      </span>
      <button
        type="button"
        onClick={onRemove}
        title="Remove attachment"
        style={{
          background: "transparent",
          border: "none",
          cursor: "pointer",
          color: "var(--color-text-muted)",
          padding: 2,
          display: "inline-flex",
          alignItems: "center",
        }}
      >
        <X size={11} />
      </button>
    </div>
  );
}

// ----- Compose tab (now with attachments + signature) ----------------------
function ComposeTab({ status, accountId = 0, signatures }) {
  const [to, setTo] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [fromName, setFromName] = useState("");
  const [files, setFiles] = useState([]); // File[] from <input type=file>
  // Signature choice: -1 = none, 0 = Default (global), >0 = a template id.
  const [sigChoice, setSigChoice] = useState(0);
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState(null);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef(null);

  const templates = signatures?.templates || [];
  const defaultSignature = signatures?.default_signature || "";
  const accountDefaults = signatures?.account_defaults || {};

  // Pre-select the signature the chosen account defaults to (set in Status).
  // Re-runs when you switch accounts or the templates data reloads.
  useEffect(() => {
    const def = accountDefaults[String(accountId)];
    setSigChoice(typeof def === "number" ? def : 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountId, signatures]);

  // Resolve the chosen signature to the text we'll show + append.
  const sigPreview =
    sigChoice === -1
      ? ""
      : sigChoice === 0
        ? defaultSignature
        : templates.find((t) => t.id === sigChoice)?.body || "";

  const totalBytes = files.reduce((sum, f) => sum + (f.size || 0), 0);
  const overCap = totalBytes > MAX_TOTAL_BYTES || files.length > MAX_FILE_COUNT;

  const addFiles = (newFiles) => {
    if (!newFiles || newFiles.length === 0) return;
    // Merge with existing — but don't double-add same-name+same-size duplicates,
    // since users sometimes drop the same folder twice and would expect dedup.
    setFiles((prev) => {
      const merged = [...prev];
      for (const f of newFiles) {
        const dup = merged.some((x) => x.name === f.name && x.size === f.size);
        if (!dup) merged.push(f);
      }
      return merged.slice(0, MAX_FILE_COUNT);
    });
  };

  const removeFile = (idx) => {
    setFiles((prev) => prev.filter((_, i) => i !== idx));
  };

  const onDrop = (e) => {
    e.preventDefault();
    setDragOver(false);
    addFiles(Array.from(e.dataTransfer.files || []));
  };

  const submit = async () => {
    if (sending) return;
    if (overCap) {
      setResult({
        ok: false,
        error: `Attachments exceed limits (max ${MAX_FILE_COUNT} files, ${formatBytes(MAX_TOTAL_BYTES)} total).`,
      });
      return;
    }
    setSending(true);
    setResult(null);
    try {
      const data = await sendManualEmail({
        to,
        subject,
        body,
        from_name: fromName,
        attachments: files,
        // none → no signature; Default(0) → let backend append the global
        // one; a template → send its body as a one-off override.
        use_signature: sigChoice !== -1,
        signature_override: sigChoice > 0 ? sigPreview : null,
        account_id: accountId,
      });
      setResult(data);
      if (data.ok) {
        // Reset form on success — keep fromName since the user usually
        // sends multiple emails as the same identity.
        setTo("");
        setSubject("");
        setBody("");
        setFiles([]);
      }
    } catch (err) {
      setResult({ ok: false, error: err.message });
    }
    setSending(false);
  };

  if (!status?.smtp_ok) {
    return (
      <div
        style={{
          padding: "40px",
          textAlign: "center",
          color: "var(--color-text-muted)",
        }}
      >
        <ShieldAlert size={32} style={{ opacity: 0.5, marginBottom: 12 }} />
        <div style={{ fontSize: 14, marginBottom: 4 }}>
          SMTP is not connected.
        </div>
        <div style={{ fontSize: 12 }}>
          {status?.smtp_error ||
            "Configure SMTP credentials in .env to send mail."}
        </div>
      </div>
    );
  }

  return (
    <div
      style={{ maxWidth: 760, padding: "0 4px" }}
      onDragOver={(e) => {
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={onDrop}
    >
      {/* Drag overlay — covers the whole compose pane while dragging */}
      {dragOver && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(124, 58, 237, 0.1)",
            border: "2px dashed var(--color-brand-500)",
            borderRadius: "var(--radius-lg)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            fontSize: 16,
            color: "var(--color-brand-500)",
            fontWeight: 600,
            pointerEvents: "none",
            zIndex: 100,
          }}
        >
          <Paperclip size={20} style={{ marginRight: 8 }} />
          Drop files to attach
        </div>
      )}

      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <input
          className="input"
          placeholder="From name (optional, e.g. Rafa)"
          value={fromName}
          onChange={(e) => setFromName(e.target.value)}
        />
        <input
          className="input"
          placeholder="To: someone@example.com"
          value={to}
          onChange={(e) => setTo(e.target.value)}
          autoFocus
        />
        <input
          className="input"
          placeholder="Subject"
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
        />
        <textarea
          className="input"
          placeholder="Write your message…"
          value={body}
          onChange={(e) => setBody(e.target.value)}
          rows={12}
          style={{ resize: "vertical", fontFamily: "inherit" }}
        />

        {/* Attachments row — only shows once at least one file is selected */}
        {files.length > 0 && (
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              gap: 6,
              padding: 10,
              background: "var(--color-surface-200)",
              border: "1px solid var(--color-surface-300)",
              borderRadius: "var(--radius-md)",
            }}
          >
            {files.map((f, idx) => (
              <AttachmentChip
                key={`${f.name}-${idx}`}
                file={f}
                onRemove={() => removeFile(idx)}
              />
            ))}
            <div
              style={{
                fontSize: 11,
                color: overCap ? "#ef4444" : "var(--color-text-muted)",
                alignSelf: "center",
                marginLeft: 4,
              }}
            >
              {files.length} file{files.length === 1 ? "" : "s"} ·{" "}
              {formatBytes(totalBytes)}
              {overCap && " — exceeds limit"}
            </div>
          </div>
        )}

        {/* Action row — attach button, signature toggle, send button */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => fileInputRef.current?.click()}
              title="Attach files"
              disabled={sending}
            >
              <Paperclip size={14} />
              Attach
            </button>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              style={{ display: "none" }}
              onChange={(e) => {
                addFiles(Array.from(e.target.files || []));
                e.target.value = ""; // allow re-picking same file
              }}
            />

            <label
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                fontSize: 12,
                color: "var(--color-text-secondary)",
                userSelect: "none",
              }}
            >
              Signature
              <select
                className="select"
                value={sigChoice}
                onChange={(e) => setSigChoice(Number(e.target.value))}
                style={{ fontSize: 12, maxWidth: 220, padding: "4px 8px" }}
                title="Pick which signature to append"
              >
                <option value={-1}>No signature</option>
                <option value={0}>Default</option>
                {templates.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <button
            type="button"
            className="btn"
            onClick={submit}
            disabled={sending || !to || !subject || !body || overCap}
            style={{
              background: "var(--color-brand-500)",
              color: "white",
              border: "none",
              padding: "8px 16px",
              fontWeight: 500,
            }}
          >
            <Send size={14} />
            {sending ? "Sending…" : "Send"}
          </button>
        </div>

        {result && result.ok && (
          <span style={{ color: "#10b981", fontSize: 13 }}>
            ✓ Sent successfully
            {result.attached_count > 0 && (
              <>
                {" "}
                · {result.attached_count} attachment
                {result.attached_count === 1 ? "" : "s"}
              </>
            )}
          </span>
        )}
        {result && !result.ok && (
          <span style={{ color: "#ef4444", fontSize: 13 }}>
            ✗ {result.error || "Send failed"}
          </span>
        )}
      </div>

      {sigChoice !== -1 && sigPreview && (
        <div
          style={{
            marginTop: 16,
            padding: 10,
            background: "var(--color-surface-200)",
            border: "1px solid var(--color-surface-300)",
            borderRadius: "var(--radius-md)",
            fontSize: 11,
            color: "var(--color-text-muted)",
          }}
        >
          <div
            style={{
              fontWeight: 500,
              marginBottom: 4,
              color: "var(--color-text-secondary)",
            }}
          >
            Signature preview (auto-appended)
          </div>
          <pre
            style={{
              fontFamily: "inherit",
              fontSize: 11,
              margin: 0,
              whiteSpace: "pre-wrap",
              color: "var(--color-text-tertiary)",
            }}
          >
            {sigPreview}
          </pre>
          <div style={{ marginTop: 6, fontSize: 10 }}>
            Manage signatures &amp; templates in the <strong>Status</strong> tab.
          </div>
        </div>
      )}

      <div
        style={{
          marginTop: 16,
          fontSize: 11,
          color: "var(--color-text-muted)",
          padding: 10,
          borderRadius: "var(--radius-md)",
          background: "var(--color-surface-200)",
        }}
      >
        Sending from <strong>{status.smtp_email}</strong> via {status.smtp_host}
        . Manual emails aren't tracked or logged in the leads table — use the
        cold-outreach pipeline for that.
      </div>
    </div>
  );
}

// ----- Accounts manager (Status tab here; also the Send Mail SMTP tab) -----
export function AccountsManager({
  accounts,
  activeAccountId,
  onAccountsChanged,
  onSelectAccount,
}) {
  const confirm = useConfirm();
  const [showForm, setShowForm] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [form, setForm] = useState({
    email: "",
    password: "",
    label: "",
    smtp_host: "",
    smtp_port: "",
    imap_host: "",
    imap_port: "",
    use_ssl: false,
  });
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null); // null | status dict
  const [error, setError] = useState(null);
  const [cvBusy, setCvBusy] = useState(0); // account id currently uploading
  const cvInputs = useRef({}); // hidden file inputs per account
  const [testBusy, setTestBusy] = useState(0); // account id sending a test
  const [appTest, setAppTest] = useState(null); // { accountId, ok, error, to, subject, body }

  const sendTest = async (a) => {
    setTestBusy(a.id);
    setAppTest(null);
    try {
      const r = await sendTestApplication(a.id); // sends to the account's own inbox
      setAppTest({ accountId: a.id, ...r });
    } catch (err) {
      setAppTest({
        accountId: a.id,
        ok: false,
        error: err.response?.data?.detail || err.message,
      });
    }
    setTestBusy(0);
  };

  const togglePersonal = async (a) => {
    try {
      await setAccountPersonal(a.id, !a.is_personal);
      await onAccountsChanged?.();
    } catch (err) {
      window.alert(`Couldn't update: ${err.response?.data?.detail || err.message}`);
    }
  };

  const uploadCv = async (a, file) => {
    if (!file) return;
    setCvBusy(a.id);
    try {
      await uploadAccountCv(a.id, file);
      await onAccountsChanged?.();
    } catch (err) {
      window.alert(`CV upload failed: ${err.response?.data?.detail || err.message}`);
    }
    setCvBusy(0);
  };

  const set = (k) => (e) => {
    setTestResult(null); // editing invalidates the last test
    setForm((f) => ({
      ...f,
      [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value,
    }));
  };

  const resetForm = () => {
    setForm({
      email: "",
      password: "",
      label: "",
      smtp_host: "",
      smtp_port: "",
      imap_host: "",
      imap_port: "",
      use_ssl: false,
    });
    setShowAdvanced(false);
    setError(null);
    setTestResult(null);
  };

  // Build the request payload — only send Advanced fields when filled so the
  // backend auto-detects host/port from the provider.
  const buildPayload = () => {
    const payload = {
      email: form.email.trim(),
      password: form.password,
      label: form.label.trim() || null,
    };
    if (form.smtp_host.trim()) payload.smtp_host = form.smtp_host.trim();
    if (form.imap_host.trim()) payload.imap_host = form.imap_host.trim();
    if (form.smtp_port) payload.smtp_port = Number(form.smtp_port);
    if (form.imap_port) payload.imap_port = Number(form.imap_port);
    if (showAdvanced) payload.use_ssl = form.use_ssl;
    return payload;
  };

  const save = async () => {
    setSaving(true);
    try {
      const created = await addMailerAccount(buildPayload());
      resetForm();
      setShowForm(false);
      await onAccountsChanged?.();
      if (created?.id) onSelectAccount?.(created.id);
    } catch (err) {
      setError(
        err.response?.data?.detail || err.message || "Failed to add account.",
      );
    }
    setSaving(false);
  };

  // Verify the credentials connect (login to SMTP + IMAP) without saving.
  // Returns the status dict, or null if the inputs were invalid.
  const runTest = async () => {
    setError(null);
    setTestResult(null);
    if (!form.email.trim() || !form.password.trim()) {
      setError("Email and password are required.");
      return null;
    }
    setTesting(true);
    let status = null;
    try {
      status = await testMailerAccount(buildPayload());
      setTestResult(status);
    } catch (err) {
      setError(
        err.response?.data?.detail || err.message || "Connection test failed.",
      );
    }
    setTesting(false);
    return status;
  };

  // "Add account" = confirm it connects first, then save. If it can't connect
  // we keep the form open and show why, with a Save-anyway escape hatch.
  const submit = async () => {
    if (saving || testing) return;
    const status = await runTest();
    if (status && status.smtp_ok && status.imap_ok) {
      await save();
    }
  };

  const remove = async (id, email) => {
    const confirmed = await confirm({
      title: `Remove ${email}?`,
      message: "This only removes the account from EluInstnt. Nothing in the mailbox itself is touched.",
      confirmLabel: "Remove account",
      tone: "danger",
    });
    if (!confirmed) return;
    try {
      await deleteMailerAccount(id);
      await onAccountsChanged?.();
    } catch (err) {
      window.alert(
        `Delete failed: ${err.response?.data?.detail || err.message}`,
      );
    }
  };

  const inputStyle = {
    width: "100%",
    padding: "8px 10px",
    borderRadius: "var(--radius-sm)",
    border: "1px solid var(--color-surface-300)",
    background: "var(--color-surface-150)",
    color: "var(--color-text-primary)",
    fontSize: 13,
    fontFamily: "var(--font-sans)",
  };

  return (
    <div style={{ marginTop: 28 }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 10,
        }}
      >
        <div style={{ fontSize: 14, color: "var(--color-text-secondary)" }}>
          Email accounts
        </div>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => {
            setShowForm((s) => !s);
            setError(null);
          }}
        >
          <Plus size={14} />
          Add account
        </button>
      </div>

      {/* Account list */}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {accounts.map((a) => {
          const isActive = a.id === activeAccountId;
          return (
            <div
              key={a.id}
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 8,
                padding: "10px 12px",
                borderRadius: "var(--radius-md)",
                background: isActive
                  ? "var(--color-surface-300)"
                  : "var(--color-surface-200)",
                border: isActive
                  ? "1px solid var(--color-brand-500)"
                  : "1px solid var(--color-surface-300)",
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                }}
              >
                <button
                  type="button"
                  onClick={() => onSelectAccount?.(a.id)}
                  style={{
                    flex: 1,
                    textAlign: "left",
                    background: "none",
                    border: "none",
                    cursor: "pointer",
                    color: "var(--color-text-primary)",
                    padding: 0,
                  }}
                  title="Use this account"
                >
                  <div style={{ fontSize: 13, fontWeight: 600 }}>
                    {a.label}
                    {a.is_env ? " · Default" : ""}
                    {a.is_personal ? " · Personal" : ""}
                    {isActive ? " · in use" : ""}
                  </div>
                  <div
                    style={{ fontSize: 12, color: "var(--color-text-tertiary)" }}
                  >
                    {a.email}
                    {!a.is_env && a.smtp_host ? ` · ${a.smtp_host}` : ""}
                    {a.is_env && !a.configured ? " · not configured" : ""}
                  </div>
                </button>
                {!a.is_env && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => remove(a.id, a.email)}
                    title="Remove account"
                    style={{ color: "var(--color-accent-red)" }}
                  >
                    <Trash2 size={14} />
                  </button>
                )}
              </div>

              {/* Personal-account + CV controls (user-added accounts only).
                  A personal account with a CV can send job applications to
                  software/app-dev leads. */}
              {!a.is_env && (
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 12,
                    flexWrap: "wrap",
                    fontSize: 12,
                    color: "var(--color-text-secondary)",
                    paddingTop: 6,
                    borderTop: "1px solid var(--color-surface-300)",
                  }}
                >
                  <label
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                      cursor: "pointer",
                    }}
                    title="Use this account for personal job applications (CV + cover letter)"
                  >
                    <input
                      type="checkbox"
                      checked={!!a.is_personal}
                      onChange={() => togglePersonal(a)}
                    />
                    Personal (job applications)
                  </label>
                  <span style={{ color: "var(--color-text-tertiary)" }}>
                    {a.has_cv ? `CV: ${a.cv_filename}` : "No CV"}
                  </span>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => cvInputs.current[a.id]?.click()}
                    disabled={cvBusy === a.id}
                    style={{ fontSize: 12 }}
                  >
                    <Paperclip size={12} />
                    {cvBusy === a.id
                      ? "Uploading…"
                      : a.has_cv
                        ? "Replace CV"
                        : "Upload CV"}
                  </button>
                  <input
                    ref={(el) => (cvInputs.current[a.id] = el)}
                    type="file"
                    accept=".pdf,.docx,.txt"
                    style={{ display: "none" }}
                    onChange={(e) => {
                      uploadCv(a, e.target.files?.[0]);
                      e.target.value = "";
                    }}
                  />
                  {a.has_cv && (
                    <button
                      type="button"
                      className="btn btn-ghost"
                      onClick={() => sendTest(a)}
                      disabled={testBusy === a.id}
                      title={`Generate a sample cover letter and email it to ${a.email}`}
                      style={{ fontSize: 12 }}
                    >
                      <Send size={12} />
                      {testBusy === a.id ? "Sending…" : "Send test to me"}
                    </button>
                  )}
                </div>
              )}

              {/* Test-letter result + preview for this account */}
              {appTest && appTest.accountId === a.id && (
                <div
                  style={{
                    marginTop: 4,
                    padding: 10,
                    borderRadius: "var(--radius-sm)",
                    background: "var(--color-surface-150)",
                    border: "1px solid var(--color-surface-300)",
                    fontSize: 12,
                  }}
                >
                  {appTest.ok ? (
                    <div style={{ color: "#22c55e", marginBottom: 6 }}>
                      ✓ Test sent to {appTest.to} (check your inbox). Preview:
                    </div>
                  ) : (
                    <div style={{ color: "var(--color-accent-red)", marginBottom: 6 }}>
                      ✗ {appTest.error || "Send failed"}
                      {appTest.subject ? " — generated preview below:" : ""}
                    </div>
                  )}
                  {appTest.subject && (
                    <div
                      style={{
                        fontWeight: 600,
                        color: "var(--color-text-primary)",
                        marginBottom: 4,
                      }}
                    >
                      {appTest.subject}
                    </div>
                  )}
                  {appTest.body && (
                    <pre
                      style={{
                        whiteSpace: "pre-wrap",
                        fontFamily: "inherit",
                        margin: 0,
                        color: "var(--color-text-secondary)",
                        lineHeight: 1.5,
                      }}
                    >
                      {appTest.body}
                    </pre>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Add-account form */}
      {showForm && (
        <div
          style={{
            marginTop: 12,
            padding: 14,
            borderRadius: "var(--radius-md)",
            background: "var(--color-surface-150)",
            border: "1px solid var(--color-surface-300)",
            display: "flex",
            flexDirection: "column",
            gap: 10,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 12, color: "var(--color-text-tertiary)" }}>
              Email address
            </label>
            <input
              style={inputStyle}
              type="email"
              placeholder="you@gmail.com"
              value={form.email}
              onChange={set("email")}
            />
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 12, color: "var(--color-text-tertiary)" }}>
              App password
            </label>
            <input
              style={inputStyle}
              type="password"
              placeholder="app password (not your normal login)"
              value={form.password}
              onChange={set("password")}
            />
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 12, color: "var(--color-text-tertiary)" }}>
              Display name (optional)
            </label>
            <input
              style={inputStyle}
              type="text"
              placeholder="e.g. Sales inbox"
              value={form.label}
              onChange={set("label")}
            />
          </div>

          <button
            type="button"
            onClick={() => setShowAdvanced((s) => !s)}
            style={{
              alignSelf: "flex-start",
              background: "none",
              border: "none",
              color: "var(--color-text-tertiary)",
              fontSize: 12,
              cursor: "pointer",
              padding: 0,
            }}
          >
            {showAdvanced ? "▾" : "▸"} Advanced (mail servers)
          </button>

          {showAdvanced && (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "2fr 1fr",
                gap: 8,
              }}
            >
              <input
                style={inputStyle}
                placeholder="SMTP host (auto)"
                value={form.smtp_host}
                onChange={set("smtp_host")}
              />
              <input
                style={inputStyle}
                placeholder="SMTP port"
                value={form.smtp_port}
                onChange={set("smtp_port")}
              />
              <input
                style={inputStyle}
                placeholder="IMAP host (auto)"
                value={form.imap_host}
                onChange={set("imap_host")}
              />
              <input
                style={inputStyle}
                placeholder="IMAP port"
                value={form.imap_port}
                onChange={set("imap_port")}
              />
              <label
                style={{
                  gridColumn: "1 / -1",
                  fontSize: 12,
                  color: "var(--color-text-tertiary)",
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                }}
              >
                <input
                  type="checkbox"
                  checked={form.use_ssl}
                  onChange={set("use_ssl")}
                />
                Use SSL for SMTP (port 465). Leave off for STARTTLS (587).
              </label>
            </div>
          )}

          {error && (
            <div style={{ fontSize: 12, color: "var(--color-accent-red)" }}>
              {error}
            </div>
          )}

          {/* Connection test feedback — green when both protocols log in. */}
          {testResult &&
            (testResult.smtp_ok && testResult.imap_ok ? (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  fontSize: 12,
                  color: "#22c55e",
                  padding: "8px 10px",
                  borderRadius: "var(--radius-sm)",
                  background: "rgba(34, 197, 94, 0.1)",
                  border: "1px solid rgba(34, 197, 94, 0.25)",
                }}
              >
                <ShieldCheck size={14} />
                Connected — sending (SMTP) and inbox (IMAP) both verified.
              </div>
            ) : (
              <div
                style={{
                  fontSize: 12,
                  color: "var(--color-accent-red)",
                  padding: "8px 10px",
                  borderRadius: "var(--radius-sm)",
                  background: "rgba(239, 68, 68, 0.08)",
                  border: "1px solid rgba(239, 68, 68, 0.2)",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    fontWeight: 600,
                    marginBottom: 4,
                  }}
                >
                  <ShieldAlert size={14} />
                  Couldn't fully connect
                </div>
                <ul style={{ margin: "0 0 0 18px", padding: 0 }}>
                  {!testResult.smtp_ok && (
                    <li>
                      SMTP (sending): {testResult.smtp_error || "login failed"}
                    </li>
                  )}
                  {!testResult.imap_ok && (
                    <li>
                      IMAP (inbox): {testResult.imap_error || "login failed"}
                    </li>
                  )}
                </ul>
                <div style={{ marginTop: 4, color: "var(--color-text-muted)" }}>
                  Check the app password (Gmail: create one at
                  myaccount.google.com/apppasswords), or set the hosts under
                  Advanced.
                </div>
              </div>
            ))}

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={submit}
              disabled={saving || testing}
            >
              {testing ? "Checking…" : saving ? "Saving…" : "Add account"}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={runTest}
              disabled={saving || testing}
            >
              {testing ? "Testing…" : "Test connection"}
            </button>
            {testResult && !(testResult.smtp_ok && testResult.imap_ok) && (
              <button
                type="button"
                className="btn btn-ghost"
                onClick={save}
                disabled={saving}
                title="Save this account despite the connection warning"
              >
                Save anyway
              </button>
            )}
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => {
                setShowForm(false);
                resetForm();
              }}
            >
              Cancel
            </button>
          </div>
          <div style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
            Tip: Gmail/Outlook/Yahoo servers fill in automatically. "Add
            account" checks the login first — it only saves once the mailbox
            actually connects.
          </div>
        </div>
      )}
    </div>
  );
}

// ----- Signature templates manager (lives in the Status tab) ---------------
function SignatureTemplatesManager({
  signatures,
  accounts = [],
  activeAccountId = 0,
  onSignaturesChanged,
}) {
  const confirm = useConfirm();
  const templates = signatures?.templates || [];
  const accountDefaults = signatures?.account_defaults || {};
  const activeAccount = accounts.find((a) => a.id === activeAccountId);
  const currentDefault = accountDefaults[String(activeAccountId)] ?? 0;

  const [editingId, setEditingId] = useState(null); // null | "new" | id
  const [name, setName] = useState("");
  const [body, setBody] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const startNew = () => {
    setEditingId("new");
    setName("");
    setBody("");
    setError(null);
  };
  const startEdit = (t) => {
    setEditingId(t.id);
    setName(t.name);
    setBody(t.body);
    setError(null);
  };
  const cancel = () => {
    setEditingId(null);
    setError(null);
  };

  const save = async () => {
    if (!name.trim()) {
      setError("Give the template a name.");
      return;
    }
    setSaving(true);
    try {
      if (editingId === "new") {
        await createSignatureTemplate(name.trim(), body);
      } else {
        await updateSignatureTemplate(editingId, name.trim(), body);
      }
      cancel();
      await onSignaturesChanged?.();
    } catch (err) {
      setError(err.response?.data?.detail || err.message || "Save failed.");
    }
    setSaving(false);
  };

  const remove = async (t) => {
    const confirmed = await confirm({
      title: `Delete the "${t.name}" signature?`,
      message: "Accounts that used it as their default switch back to the Default signature.",
      confirmLabel: "Delete signature",
      tone: "danger",
    });
    if (!confirmed) return;
    try {
      await deleteSignatureTemplate(t.id);
      await onSignaturesChanged?.();
    } catch (err) {
      window.alert(`Delete failed: ${err.response?.data?.detail || err.message}`);
    }
  };

  const changeAccountDefault = async (sigId) => {
    try {
      await setAccountSignature(activeAccountId, sigId);
      await onSignaturesChanged?.();
    } catch (err) {
      window.alert(`Couldn't set default: ${err.response?.data?.detail || err.message}`);
    }
  };

  const inputStyle = {
    width: "100%",
    padding: "8px 10px",
    borderRadius: "var(--radius-sm)",
    border: "1px solid var(--color-surface-300)",
    background: "var(--color-surface-150)",
    color: "var(--color-text-primary)",
    fontSize: 13,
    fontFamily: "var(--font-sans)",
  };

  return (
    <div style={{ marginTop: 28 }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 10,
        }}
      >
        <div style={{ fontSize: 14, color: "var(--color-text-secondary)" }}>
          Signature templates
        </div>
        <button type="button" className="btn btn-ghost" onClick={startNew}>
          <Plus size={14} />
          New template
        </button>
      </div>

      {/* Per-account default selector */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 10,
          flexWrap: "wrap",
          padding: "10px 12px",
          marginBottom: 12,
          borderRadius: "var(--radius-md)",
          background: "var(--color-surface-150)",
          border: "1px solid var(--color-surface-300)",
        }}
      >
        <span style={{ fontSize: 12, color: "var(--color-text-secondary)" }}>
          Default when sending from{" "}
          <strong>{activeAccount?.email || "this account"}</strong>:
        </span>
        <select
          className="select"
          value={currentDefault}
          onChange={(e) => changeAccountDefault(Number(e.target.value))}
          style={{ fontSize: 12, maxWidth: 220, padding: "4px 8px" }}
        >
          <option value={0}>Default signature</option>
          {templates.map((t) => (
            <option key={t.id} value={t.id}>
              {t.name}
            </option>
          ))}
        </select>
      </div>

      {/* Template list */}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {templates.length === 0 && editingId !== "new" && (
          <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>
            No templates yet. "New template" to add one (e.g. a per-brand
            signature).
          </div>
        )}
        {templates.map((t) =>
          editingId === t.id ? (
            <SignatureEditor
              key={t.id}
              name={name}
              body={body}
              onName={setName}
              onBody={setBody}
              onSave={save}
              onCancel={cancel}
              saving={saving}
              error={error}
              inputStyle={inputStyle}
            />
          ) : (
            <div
              key={t.id}
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                padding: "10px 12px",
                borderRadius: "var(--radius-md)",
                background: "var(--color-surface-200)",
                border: "1px solid var(--color-surface-300)",
              }}
            >
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: 13, fontWeight: 600 }}>{t.name}</div>
                <div
                  style={{
                    fontSize: 11,
                    color: "var(--color-text-tertiary)",
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    maxWidth: 420,
                  }}
                >
                  {(t.body || "").replace(/\n+/g, " · ") || "(empty)"}
                </div>
              </div>
              <div style={{ display: "flex", gap: 4, flexShrink: 0 }}>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => startEdit(t)}
                  title="Edit"
                >
                  <SquarePen size={14} />
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => remove(t)}
                  title="Delete"
                  style={{ color: "var(--color-accent-red)" }}
                >
                  <Trash2 size={14} />
                </button>
              </div>
            </div>
          ),
        )}
        {editingId === "new" && (
          <SignatureEditor
            name={name}
            body={body}
            onName={setName}
            onBody={setBody}
            onSave={save}
            onCancel={cancel}
            saving={saving}
            error={error}
            inputStyle={inputStyle}
          />
        )}
      </div>
    </div>
  );
}

// Small reusable name+body editor for a signature template.
function SignatureEditor({
  name,
  body,
  onName,
  onBody,
  onSave,
  onCancel,
  saving,
  error,
  inputStyle,
}) {
  return (
    <div
      style={{
        padding: 14,
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-150)",
        border: "1px solid var(--color-brand-500)",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <input
        style={inputStyle}
        placeholder="Template name (e.g. Jumatechs - Imran)"
        value={name}
        onChange={(e) => onName(e.target.value)}
      />
      <textarea
        style={{ ...inputStyle, minHeight: 120, resize: "vertical" }}
        placeholder={"Thanks & Regards\nImran Khan\nLead Software Engineer\n..."}
        value={body}
        onChange={(e) => onBody(e.target.value)}
      />
      {error && (
        <div style={{ fontSize: 12, color: "var(--color-accent-red)" }}>
          {error}
        </div>
      )}
      <div style={{ display: "flex", gap: 8 }}>
        <button
          type="button"
          className="btn btn-primary"
          onClick={onSave}
          disabled={saving}
        >
          {saving ? "Saving…" : "Save template"}
        </button>
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

// ----- Status tab (now with signature editor + account management) ---------
function StatusTab({
  status,
  loading,
  refresh,
  accounts = [],
  activeAccountId = 0,
  onAccountsChanged,
  onSelectAccount,
  signatures = { templates: [], account_defaults: {}, default_signature: "" },
  onSignaturesChanged,
}) {
  const confirm = useConfirm();
  const [signature, setSignature] = useState("");
  const [sigLoaded, setSigLoaded] = useState(false);
  const [sigSaving, setSigSaving] = useState(false);
  const [sigSavedAt, setSigSavedAt] = useState(null);

  useEffect(() => {
    let alive = true;
    getMailerSignature()
      .then((s) => {
        if (!alive) return;
        setSignature(s);
        setSigLoaded(true);
      })
      .catch(() => setSigLoaded(true));
    return () => {
      alive = false;
    };
  }, []);

  const saveSig = async () => {
    setSigSaving(true);
    try {
      const saved = await setMailerSignature(signature);
      setSignature(saved);
      setSigSavedAt(Date.now());
    } catch (err) {
      window.alert(`Save failed: ${err.message}`);
    }
    setSigSaving(false);
  };

  return (
    <div style={{ maxWidth: 700, overflow: "auto", height: "100%" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 16,
        }}
      >
        <div style={{ fontSize: 14, color: "var(--color-text-secondary)" }}>
          Live connection check
        </div>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={refresh}
          disabled={loading}
        >
          <RefreshCw size={14} />
          Re-test
        </button>
      </div>

      <ProtocolRow
        label="SMTP (sending)"
        ok={status?.smtp_ok}
        error={status?.smtp_error}
        host={status?.smtp_host}
        email={status?.smtp_email}
        loading={loading}
      />
      <ProtocolRow
        label="IMAP (receiving)"
        ok={status?.imap_ok}
        error={status?.imap_error}
        host={status?.imap_host}
        email={status?.smtp_email}
        loading={loading}
      />

      <div
        style={{
          marginTop: 24,
          fontSize: 12,
          color: "var(--color-text-muted)",
          padding: 12,
          borderRadius: "var(--radius-md)",
          background: "var(--color-surface-200)",
          border: "1px solid var(--color-surface-300)",
        }}
      >
        <div
          style={{
            fontWeight: 500,
            marginBottom: 4,
            color: "var(--color-text-secondary)",
          }}
        >
          Where do these credentials come from?
        </div>
        Set <code>SMTP_EMAIL</code>, <code>SMTP_PASSWORD</code>,
        <code> SMTP_HOST</code>, <code>SMTP_PORT</code>, and{" "}
        <code>SMTP_USE_SSL</code> in your <code>.env</code> file. For Hostinger:
        host is <code>smtp.hostinger.com</code>, port 465, SSL true. IMAP shares
        the same login by default. Or add extra accounts below.
      </div>

      {/* Account management — add / pick / remove sending accounts */}
      <AccountsManager
        accounts={accounts}
        activeAccountId={activeAccountId}
        onAccountsChanged={onAccountsChanged}
        onSelectAccount={onSelectAccount}
      />

      {/* Signature editor */}
      <div style={{ marginTop: 28 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            marginBottom: 10,
          }}
        >
          <div
            style={{
              fontSize: 14,
              fontWeight: 600,
              color: "var(--color-text-primary)",
            }}
          >
            Email Signature
          </div>
          {sigSavedAt && Date.now() - sigSavedAt < 3000 && (
            <span style={{ fontSize: 11, color: "#10b981" }}>✓ Saved</span>
          )}
        </div>

        <div
          style={{
            fontSize: 12,
            color: "var(--color-text-tertiary)",
            marginBottom: 8,
          }}
        >
          Auto-appended to manual emails when "Include signature" is checked on
          the Compose tab. Plain text only — links work, formatting won't.
        </div>

        <textarea
          className="input"
          value={signature}
          disabled={!sigLoaded || sigSaving}
          onChange={(e) => setSignature(e.target.value)}
          rows={7}
          placeholder={sigLoaded ? "" : "Loading…"}
          style={{
            resize: "vertical",
            fontFamily: "inherit",
            fontSize: 12,
            minHeight: 100,
            lineHeight: 1.5,
          }}
        />

        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            marginTop: 8,
          }}
        >
          <button
            type="button"
            className="btn"
            onClick={saveSig}
            disabled={!sigLoaded || sigSaving}
            style={{
              background: "var(--color-brand-500)",
              color: "white",
              border: "none",
              padding: "6px 12px",
              fontWeight: 500,
              fontSize: 12,
            }}
          >
            {sigSaving ? "Saving…" : "Save Signature"}
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={sigSaving}
            onClick={async () => {
              const confirmed = await confirm({
                title: "Reset your signature?",
                message: "Your custom signature is cleared and the built-in default is used again.",
                confirmLabel: "Reset signature",
                tone: "warning",
              });
              if (!confirmed) return;
              setSigSaving(true);
              try {
                const saved = await setMailerSignature("");
                setSignature(saved);
                setSigSavedAt(Date.now());
              } finally {
                setSigSaving(false);
              }
            }}
            style={{ fontSize: 12 }}
          >
            Reset to default
          </button>
        </div>
      </div>

      {/* Signature templates + per-account default */}
      <SignatureTemplatesManager
        signatures={signatures}
        accounts={accounts}
        activeAccountId={activeAccountId}
        onSignaturesChanged={onSignaturesChanged}
      />
    </div>
  );
}

function ProtocolRow({ label, ok, error, host, email, loading }) {
  let badge;
  if (loading && ok === undefined) {
    badge = (
      <span style={badgeStyle("#888")}>
        <RefreshCw size={12} className="spin" /> Checking
      </span>
    );
  } else if (ok) {
    badge = (
      <span style={badgeStyle("#10b981")}>
        <ShieldCheck size={12} /> OK
      </span>
    );
  } else {
    badge = (
      <span style={badgeStyle("#ef4444")}>
        <ShieldAlert size={12} /> Failed
      </span>
    );
  }
  return (
    <div className="glass-card" style={{ padding: 14, marginBottom: 10 }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 4,
        }}
      >
        <div style={{ fontSize: 13, fontWeight: 600 }}>{label}</div>
        {badge}
      </div>
      <div style={{ fontSize: 11, color: "var(--color-text-tertiary)" }}>
        {host || "—"}
        {email ? ` · ${email}` : ""}
      </div>
      {!ok && error && (
        <div
          style={{
            marginTop: 8,
            padding: 8,
            background: "rgba(239, 68, 68, 0.08)",
            borderRadius: "var(--radius-sm)",
            fontSize: 11,
            color: "#ef4444",
          }}
        >
          {error}
        </div>
      )}
    </div>
  );
}

// ----- Main screen ---------------------------------------------------------
export default function Mailer() {
  const [activeTab, setActiveTab] = useState("inbox");
  const [status, setStatus] = useState(null);
  const [statusLoading, setStatusLoading] = useState(true);

  // --- Multiple accounts: which one is selected drives status/inbox/send ---
  const [accounts, setAccounts] = useState([]);
  const [accountId, setAccountId] = useState(0); // 0 = .env Default

  // Signature templates + per-account default map, shared by Compose & Status.
  const [signatures, setSignatures] = useState({
    templates: [],
    account_defaults: {},
    default_signature: "",
  });
  const loadSignatures = useCallback(async () => {
    try {
      setSignatures(await listSignatureTemplates());
    } catch {
      /* keep last good signatures */
    }
  }, []);

  // The first load adopts the server-remembered active account; later loads
  // (after adding/removing an account) keep the user's current pick. Without
  // this flag the picker could never leave Default: id 0 always exists.
  const firstAccountsLoadRef = useRef(true);
  const loadAccounts = useCallback(async () => {
    try {
      const data = await listMailerAccounts();
      const list = data.accounts || [];
      const ids = new Set(list.map((a) => a.id));
      const adoptActive = firstAccountsLoadRef.current && ids.has(data.active_id);
      firstAccountsLoadRef.current = false;
      setAccounts(list);
      // Fall back to Default if the selected account was deleted.
      setAccountId((cur) => (adoptActive ? data.active_id : ids.has(cur) ? cur : 0));
    } catch {
      setAccounts([]);
    }
  }, []);

  const refreshStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      setStatus(await getMailerStatus(accountId));
    } catch (err) {
      setStatus({
        smtp_ok: false,
        imap_ok: false,
        fully_connected: false,
        smtp_error: err.message,
        imap_error: err.message,
      });
    }
    setStatusLoading(false);
  }, [accountId]);

  useEffect(() => {
    loadAccounts();
    loadSignatures();
  }, [loadAccounts, loadSignatures]);

  useEffect(() => {
    refreshStatus();
    const id = setInterval(refreshStatus, POLL_STATUS_MS);
    return () => clearInterval(id);
  }, [refreshStatus]);

  // Switching account: persist the choice server-side and re-check status.
  const handleSelectAccount = useCallback((id) => {
    setAccountId(id);
    setActiveMailerAccount(id).catch(() => {});
  }, []);

  const tabs = [
    { id: "inbox", label: "Inbox", icon: Inbox },
    { id: "sent", label: "Sent", icon: Send },
    { id: "compose", label: "Compose", icon: SquarePen },
    { id: "status", label: "Status", icon: Wifi },
  ];

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{
        height: "100%",
        display: "flex",
        flexDirection: "column",
        padding: "24px",
        gap: 16,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
        }}
      >
        <h1
          style={{
            fontSize: 22,
            fontWeight: 700,
            color: "var(--color-text-primary)",
            display: "flex",
            alignItems: "center",
            gap: 10,
          }}
        >
          <Mail size={20} />
          Mailer
        </h1>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          {/* Account picker — which mailbox we read/send from. */}
          <select
            className="select"
            value={accountId}
            onChange={(e) => handleSelectAccount(Number(e.target.value))}
            title="Choose which email account to use"
            style={{ minWidth: 200, maxWidth: 280 }}
          >
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label === a.email ? a.email : `${a.label} · ${a.email}`}
                {a.is_env ? " (Default)" : ""}
              </option>
            ))}
          </select>
          <ConnectionBadge status={status} loading={statusLoading} />
        </div>
      </div>

      <div
        style={{
          display: "flex",
          gap: 2,
          borderBottom: "1px solid var(--color-surface-300)",
        }}
      >
        {tabs.map((tab) => {
          const Icon = tab.icon;
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              style={{
                padding: "8px 16px",
                fontSize: 13,
                fontWeight: active ? 600 : 400,
                color: active
                  ? "var(--color-text-primary)"
                  : "var(--color-text-tertiary)",
                background: "none",
                border: "none",
                cursor: "pointer",
                borderBottom: active
                  ? "2px solid var(--color-brand-500)"
                  : "2px solid transparent",
                fontFamily: "var(--font-sans)",
                display: "flex",
                alignItems: "center",
                gap: 6,
              }}
            >
              <Icon size={14} />
              {tab.label}
            </button>
          );
        })}
      </div>

      <div style={{ flex: 1, overflow: "hidden" }}>
        {activeTab === "inbox" && (
          <MailboxView status={status} accountId={accountId} folder="inbox" />
        )}
        {activeTab === "sent" && (
          <MailboxView status={status} accountId={accountId} folder="sent" />
        )}
        {activeTab === "compose" && (
          <ComposeTab
            status={status}
            accountId={accountId}
            signatures={signatures}
          />
        )}
        {activeTab === "status" && (
          <StatusTab
            status={status}
            loading={statusLoading}
            refresh={refreshStatus}
            accounts={accounts}
            activeAccountId={accountId}
            onAccountsChanged={async () => {
              await loadAccounts();
              await refreshStatus();
            }}
            onSelectAccount={handleSelectAccount}
            signatures={signatures}
            onSignaturesChanged={loadSignatures}
          />
        )}
      </div>
    </motion.div>
  );
}
