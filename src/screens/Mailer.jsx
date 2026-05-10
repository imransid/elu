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
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import {
  getMailerInbox,
  getMailerMessage,
  getMailerSignature,
  getMailerStatus,
  sendManualEmail,
  setMailerSignature,
} from "../api/client.js";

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
function InboxTab({ status }) {
  const [inbox, setInbox] = useState(null);
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setInbox(await getMailerInbox(50));
    } catch (err) {
      setInbox({ count: 0, messages: [], error: err.message });
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    if (status?.imap_ok) load();
  }, [status?.imap_ok, load]);

  const openMessage = async (uid) => {
    setSelected({ uid, loading: true });
    try {
      setSelected(await getMailerMessage(uid));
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
            {loading ? "Loading…" : `${inbox?.count ?? 0} unread`}
          </div>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={load}
            disabled={loading}
            title="Refresh inbox"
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
            Fetching unread messages…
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
            <Inbox size={28} style={{ opacity: 0.5, marginBottom: 8 }} />
            <div style={{ fontSize: 13 }}>No unread messages.</div>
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
                  From {selected.from_name || selected.from_email}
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
function ComposeTab({ status }) {
  const [to, setTo] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [fromName, setFromName] = useState("");
  const [files, setFiles] = useState([]); // File[] from <input type=file>
  const [useSignature, setUseSignature] = useState(true);
  const [signaturePreview, setSignaturePreview] = useState("");
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState(null);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef(null);

  // Pull the current saved signature once, just for the preview line.
  // Editing it is in the Status tab; we don't make it editable here to
  // avoid the "saved this email's signature changes broke my next email"
  // confusion.
  useEffect(() => {
    let alive = true;
    getMailerSignature()
      .then((s) => {
        if (alive) setSignaturePreview(s);
      })
      .catch(() => {
        /* keep empty preview */
      });
    return () => {
      alive = false;
    };
  }, []);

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
        use_signature: useSignature,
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
                cursor: "pointer",
                userSelect: "none",
              }}
            >
              <input
                type="checkbox"
                checked={useSignature}
                onChange={(e) => setUseSignature(e.target.checked)}
              />
              Include signature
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

      {useSignature && signaturePreview && (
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
            {signaturePreview}
          </pre>
          <div style={{ marginTop: 6, fontSize: 10 }}>
            Edit your signature in the <strong>Status</strong> tab.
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

// ----- Status tab (now with signature editor) ------------------------------
function StatusTab({ status, loading, refresh }) {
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
        the same login by default.
      </div>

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
              if (
                !window.confirm(
                  "Clear your custom signature and revert to the default?",
                )
              )
                return;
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

  const refreshStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      setStatus(await getMailerStatus());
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
  }, []);

  useEffect(() => {
    refreshStatus();
    const id = setInterval(refreshStatus, POLL_STATUS_MS);
    return () => clearInterval(id);
  }, [refreshStatus]);

  const tabs = [
    { id: "inbox", label: "Inbox", icon: Inbox },
    { id: "compose", label: "Compose", icon: Send },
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
        <ConnectionBadge status={status} loading={statusLoading} />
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
        {activeTab === "inbox" && <InboxTab status={status} />}
        {activeTab === "compose" && <ComposeTab status={status} />}
        {activeTab === "status" && (
          <StatusTab
            status={status}
            loading={statusLoading}
            refresh={refreshStatus}
          />
        )}
      </div>
    </motion.div>
  );
}
