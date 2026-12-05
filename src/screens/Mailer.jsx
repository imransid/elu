/**
 * EluInstnt — Mailer Screen
 * ===========================
 * Four tabs:
 *   1. Inbox    — recent IMAP mail (unread marked; "Unread only" filter),
 *                 opening one marks it read; Reply opens Compose
 *   2. Sent     — the account's Sent folder; Follow up opens Compose
 *   3. Compose  — send a one-off email with attachments + signature
 *   4. Status   — SMTP + IMAP health, accounts, signature + templates
 *
 * Layout follows the rest of the app: card lists + a reading card (like
 * Send Mail's lists), Settings-style card headers, full-width columns.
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
  AlertTriangle,
  FileText,
  Inbox,
  Loader2,
  Mail,
  Paperclip,
  PenLine,
  Plus,
  RefreshCw,
  Reply,
  Send,
  Server,
  ShieldAlert,
  ShieldCheck,
  SquarePen,
  Trash2,
  Users,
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

// ----- Shared bits ------------------------------------------------------------
const ellipsis = { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" };

const sectionLabel = {
  fontSize: 11,
  fontWeight: 600,
  letterSpacing: 0.5,
  textTransform: "uppercase",
  color: "var(--color-text-tertiary)",
};

// Card with the same header as Settings' <Section> (icon + title + actions),
// minus its page-flow margin so cards can sit in grids and columns.
function Panel({ icon: Icon, title, actions, children, style }) {
  return (
    <section className="glass-card" style={style}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 14 }}>
        <Icon size={16} style={{ color: "var(--color-brand-500)", flexShrink: 0 }} />
        <span style={{ flex: 1, fontSize: 14, fontWeight: 600, color: "var(--color-text-primary)" }}>
          {title}
        </span>
        {actions}
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>{children}</div>
    </section>
  );
}

function EmptyState({ icon: Icon, title, text, spin = false, tone }) {
  return (
    <div
      style={{
        flex: 1,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: 8,
        padding: "48px 24px",
        textAlign: "center",
      }}
    >
      <div
        style={{
          width: 44,
          height: 44,
          borderRadius: "50%",
          display: "grid",
          placeItems: "center",
          background: tone === "error" ? "rgba(239, 68, 68, 0.12)" : "var(--color-surface-200)",
          color: tone === "error" ? "var(--color-accent-red)" : "var(--color-text-tertiary)",
        }}
      >
        <Icon size={20} className={spin ? "animate-spin" : undefined} />
      </div>
      {title && (
        <div style={{ fontSize: 14, fontWeight: 600, color: "var(--color-text-primary)" }}>{title}</div>
      )}
      {text && (
        <div style={{ fontSize: 12.5, color: "var(--color-text-tertiary)", maxWidth: 360, lineHeight: 1.5 }}>
          {text}
        </div>
      )}
    </div>
  );
}

const initialOf = (name) => ([...(name || "").trim()][0] || "?").toUpperCase();

function fullDate(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

// ----- Inbox / Sent -------------------------------------------------------------
// Shared mailbox view used by both the Inbox and Sent tabs. ``folder`` is
// "inbox" or "sent"; the only differences are which endpoint loads the list,
// the copy, and whether each row shows the sender (inbox) or recipient (sent).
// Laid out like Send Mail's lists: message cards on the left, the open
// message in a card on the right.
function MailboxView({ status, accountId = 0, folder = "inbox", onReply }) {
  const isSent = folder === "sent";
  const [box, setBox] = useState(null); // { messages, error } from the last load
  const [loading, setLoading] = useState(true);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [selected, setSelected] = useState(null);
  const openIdRef = useRef(0);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = isSent
        ? await getMailerSent(50, accountId)
        : await getMailerInbox(50, accountId, unreadOnly);
      setBox({ messages: data.messages || [] });
    } catch (err) {
      setBox({ messages: [], error: err.response?.data?.detail || err.message });
    }
    setLoading(false);
  }, [accountId, isSent, unreadOnly]);

  useEffect(() => {
    // Re-fetch whenever IMAP comes up, the account changes or the filter flips;
    // drop the old list so another account's mail never lingers on screen.
    setSelected(null);
    setBox(null);
    if (status?.imap_ok) load();
  }, [status?.imap_ok, load]);

  const openMessage = async (msg) => {
    const myId = ++openIdRef.current;
    // Show the header straight away; the body follows.
    setSelected({ ...msg, body: undefined, loading: true });
    try {
      const full = await getMailerMessage(msg.uid, accountId, folder);
      if (myId !== openIdRef.current) return; // a later click won
      setSelected(full);
      // Opening marks it read on the server; mirror that in the list.
      if (msg.unread) {
        setBox((b) => b && {
          ...b,
          messages: b.messages.map((m) => (m.uid === msg.uid ? { ...m, unread: false } : m)),
        });
      }
    } catch (err) {
      if (myId !== openIdRef.current) return;
      setSelected({ ...msg, loading: false, error: err.response?.data?.detail || err.message });
    }
  };

  if (!status?.imap_ok) {
    return (
      <div className="glass-card" style={{ height: "100%", display: "flex" }}>
        <EmptyState
          icon={WifiOff}
          title="IMAP is not connected"
          text={status?.imap_error || "Add the account's IMAP login on the Status tab to read mail here."}
        />
      </div>
    );
  }

  const messages = box?.messages || [];
  const unreadCount = messages.filter((m) => m.unread).length;
  const countText =
    loading && !box
      ? "loading…"
      : isSent
        ? `${messages.length} sent`
        : `${messages.length} · ${unreadCount} unread`;

  let list;
  if (loading && !box) {
    list = <EmptyState icon={Loader2} spin text={isSent ? "Fetching sent mail…" : "Fetching your inbox…"} />;
  } else if (box?.error) {
    list = <EmptyState icon={AlertTriangle} tone="error" title="Couldn't load messages" text={box.error} />;
  } else if (messages.length === 0) {
    list = (
      <EmptyState
        icon={isSent ? Send : Inbox}
        title={isSent ? "No sent mail" : unreadOnly ? "No unread mail" : "Your inbox is empty"}
        text={isSent ? "Emails you send from this account show up here." : "New mail shows up here."}
      />
    );
  } else {
    list = messages.map((msg) => (
      <MessageCard
        key={msg.uid}
        msg={msg}
        isSent={isSent}
        active={selected?.uid === msg.uid}
        onOpen={() => openMessage(msg)}
      />
    ));
  }

  return (
    <div style={{ display: "flex", height: "100%", gap: 16 }}>
      <div style={{ width: 360, flexShrink: 0, display: "flex", flexDirection: "column", gap: 10, minHeight: 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, minHeight: 30 }}>
          <span style={{ ...sectionLabel, flex: 1 }}>
            {isSent ? "Sent" : "Inbox"} · {countText}
          </span>
          {!isSent && (
            <label
              style={{
                display: "flex",
                alignItems: "center",
                gap: 6,
                fontSize: 12,
                color: "var(--color-text-secondary)",
                cursor: "pointer",
                whiteSpace: "nowrap",
              }}
            >
              <input type="checkbox" checked={unreadOnly} onChange={(e) => setUnreadOnly(e.target.checked)} />
              Unread only
            </label>
          )}
          <button
            type="button"
            className="icon-btn"
            onClick={load}
            disabled={loading}
            title={isSent ? "Refresh sent" : "Refresh inbox"}
            aria-label={isSent ? "Refresh sent" : "Refresh inbox"}
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : undefined} />
          </button>
        </div>
        <div
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: "auto",
            display: "flex",
            flexDirection: "column",
            gap: 8,
            paddingRight: 2,
          }}
        >
          {list}
        </div>
      </div>

      <div
        className="glass-card"
        style={{ flex: 1, minWidth: 0, padding: 0, display: "flex", flexDirection: "column", overflow: "hidden" }}
      >
        <MessagePane selected={selected} isSent={isSent} onReply={onReply} />
      </div>
    </div>
  );
}

function MessageCard({ msg, isSent, active, onOpen }) {
  const who = msg.from_name || msg.from_email || (isSent ? "(no recipient)" : "(unknown sender)");
  return (
    <button
      type="button"
      onClick={onOpen}
      style={{
        flexShrink: 0,
        width: "100%",
        textAlign: "left",
        padding: "12px 14px",
        borderRadius: "var(--radius-lg)",
        border: `1px solid ${active ? "var(--color-brand-500)" : "var(--color-surface-300)"}`,
        background: active ? "var(--color-surface-200)" : "var(--color-surface-150)",
        boxShadow: active ? "var(--shadow-glow)" : "none",
        cursor: "pointer",
        fontFamily: "var(--font-sans)",
        transition: "border-color 0.15s ease, background 0.15s ease",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        {msg.unread && (
          <span
            aria-label="Unread"
            style={{ width: 7, height: 7, borderRadius: "50%", background: "var(--color-brand-500)", flexShrink: 0 }}
          />
        )}
        <span
          style={{
            ...ellipsis,
            flex: 1,
            minWidth: 0,
            fontSize: 13,
            fontWeight: msg.unread ? 700 : 600,
            color: "var(--color-text-primary)",
          }}
          title={msg.from_email || undefined}
        >
          {isSent ? `To: ${who}` : who}
        </span>
        <span style={{ fontSize: 11, color: "var(--color-text-muted)", flexShrink: 0 }}>{timeAgo(msg.date)}</span>
      </div>
      <div
        style={{
          ...ellipsis,
          marginTop: 4,
          fontSize: 13,
          fontWeight: msg.unread ? 600 : 500,
          color: msg.unread ? "var(--color-text-primary)" : "var(--color-text-secondary)",
        }}
      >
        {msg.subject}
      </div>
      {msg.preview && (
        <div
          style={{
            marginTop: 3,
            fontSize: 12,
            lineHeight: 1.45,
            color: "var(--color-text-tertiary)",
            display: "-webkit-box",
            WebkitLineClamp: 2,
            WebkitBoxOrient: "vertical",
            overflow: "hidden",
          }}
        >
          {msg.preview}
        </div>
      )}
    </button>
  );
}

function MessagePane({ selected, isSent, onReply }) {
  if (!selected) {
    return (
      <EmptyState
        icon={Mail}
        title="Select a message"
        text={isSent ? "Pick a sent email on the left to read it." : "Pick an email on the left to read it."}
      />
    );
  }
  if (selected.error) {
    return <EmptyState icon={AlertTriangle} tone="error" title="Couldn't open this message" text={selected.error} />;
  }
  const who = selected.from_name || selected.from_email || "";
  return (
    <>
      <div style={{ padding: "18px 20px 16px", borderBottom: "1px solid var(--color-surface-300)" }}>
        <div style={{ display: "flex", alignItems: "flex-start", gap: 12 }}>
          <div
            style={{
              flex: 1,
              minWidth: 0,
              fontSize: 17,
              fontWeight: 700,
              lineHeight: 1.35,
              color: "var(--color-text-primary)",
              wordBreak: "break-word",
            }}
          >
            {selected.subject}
          </div>
          {onReply && selected.from_email && (
            <button type="button" className="btn btn-secondary" onClick={() => onReply(selected)}>
              <Reply size={14} />
              {isSent ? "Follow up" : "Reply"}
            </button>
          )}
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 12 }}>
          <div
            aria-hidden="true"
            style={{
              width: 34,
              height: 34,
              flexShrink: 0,
              borderRadius: "50%",
              display: "grid",
              placeItems: "center",
              background: "rgba(109, 40, 217, 0.14)",
              color: "var(--color-brand-300)",
              fontWeight: 700,
              fontSize: 14,
            }}
          >
            {initialOf(who)}
          </div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ ...ellipsis, fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)" }}>
              {isSent ? `To ${who}` : who}
            </div>
            {selected.from_name && selected.from_email && (
              <div style={{ ...ellipsis, fontSize: 12, color: "var(--color-text-tertiary)" }}>
                {selected.from_email}
              </div>
            )}
          </div>
          <div style={{ fontSize: 12, color: "var(--color-text-muted)", flexShrink: 0 }}>{fullDate(selected.date)}</div>
        </div>
      </div>
      <div style={{ flex: 1, overflowY: "auto", padding: "18px 20px 24px" }}>
        {selected.loading ? (
          <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, color: "var(--color-text-muted)" }}>
            <Loader2 size={14} className="animate-spin" />
            Loading message…
          </div>
        ) : (
          <div
            style={{
              maxWidth: 820,
              fontSize: 13.5,
              lineHeight: 1.7,
              color: "var(--color-text-secondary)",
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
            }}
          >
            {selected.body || "(empty body)"}
          </div>
        )}
      </div>
    </>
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

// ----- Compose tab (attachments + signature) ----------------------------------
// The message card fills the width (email-client rows: To / Subject / From
// name, then the body); the side column says which account sends and which
// signature gets appended. ``draft`` pre-fills a Reply / Follow up.
function ComposeTab({ status, accountId = 0, signatures, draft, onDraftUsed, onOpenStatus }) {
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
  const toRef = useRef(null);
  const bodyRef = useRef(null);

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

  // A Reply / Follow up from Inbox or Sent: fill To + Subject, then write.
  useEffect(() => {
    if (!draft) {
      toRef.current?.focus();
      return;
    }
    setTo(draft.to || "");
    setSubject(draft.subject || "");
    setBody("");
    setFiles([]);
    setResult(null);
    bodyRef.current?.focus();
    onDraftUsed?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft]);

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
      setResult({ ok: false, error: err.response?.data?.detail || err.message });
    }
    setSending(false);
  };

  if (!status?.smtp_ok) {
    return (
      <div className="glass-card" style={{ height: "100%", display: "flex" }}>
        <EmptyState
          icon={ShieldAlert}
          title="SMTP is not connected"
          text={status?.smtp_error || "Add the account's SMTP login on the Status tab to send mail."}
        />
      </div>
    );
  }

  const missing = !to ? "Add a recipient" : !subject ? "Add a subject" : !body ? "Write a message" : "";

  return (
    <div
      style={{ height: "100%", overflowY: "auto" }}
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

      <div style={{ display: "flex", gap: 16, alignItems: "flex-start", flexWrap: "wrap" }}>
        {/* Message */}
        <section
          className="glass-card"
          style={{ flex: "1 1 560px", minWidth: 0, padding: 0, overflow: "hidden", display: "flex", flexDirection: "column" }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              padding: "14px 20px",
              borderBottom: "1px solid var(--color-surface-300)",
              fontSize: 14,
              fontWeight: 600,
              color: "var(--color-text-primary)",
            }}
          >
            <SquarePen size={16} style={{ color: "var(--color-brand-500)" }} />
            New message
          </div>
          <label className="compose-row">
            <span className="compose-row-label">To</span>
            <input
              ref={toRef}
              className="bare-input"
              type="email"
              placeholder="someone@example.com"
              value={to}
              onChange={(e) => setTo(e.target.value)}
            />
          </label>
          <label className="compose-row">
            <span className="compose-row-label">Subject</span>
            <input
              className="bare-input"
              placeholder="What's it about?"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
            />
          </label>
          <label className="compose-row">
            <span className="compose-row-label">From name</span>
            <input
              className="bare-input"
              placeholder="Optional — the sender name people see, e.g. Rafa"
              value={fromName}
              onChange={(e) => setFromName(e.target.value)}
            />
          </label>
          <textarea
            ref={bodyRef}
            className="bare-input"
            placeholder="Write your message…"
            value={body}
            onChange={(e) => setBody(e.target.value)}
            rows={14}
            style={{ padding: "16px 20px", minHeight: 280, resize: "vertical", lineHeight: 1.6 }}
          />

          {/* Attachments — only once at least one file is picked */}
          {files.length > 0 && (
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                gap: 6,
                padding: "12px 20px",
                borderTop: "1px solid var(--color-surface-300)",
              }}
            >
              {files.map((f, idx) => (
                <AttachmentChip key={`${f.name}-${idx}`} file={f} onRemove={() => removeFile(idx)} />
              ))}
              <span style={{ fontSize: 11, marginLeft: 4, color: overCap ? "var(--color-accent-red)" : "var(--color-text-muted)" }}>
                {files.length} file{files.length === 1 ? "" : "s"} · {formatBytes(totalBytes)}
                {overCap && " — exceeds limit"}
              </span>
            </div>
          )}

          {/* Footer — attach, result, send */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 10,
              flexWrap: "wrap",
              padding: "12px 20px",
              borderTop: "1px solid var(--color-surface-300)",
            }}
          >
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
            <span style={{ fontSize: 11.5, color: "var(--color-text-muted)" }}>
              or drop files · up to {MAX_FILE_COUNT} files, {formatBytes(MAX_TOTAL_BYTES)}
            </span>
            <div style={{ flex: 1 }} />
            {result?.ok && (
              <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12.5, color: "var(--color-accent-green)" }}>
                <ShieldCheck size={14} />
                Sent
                {result.attached_count > 0 &&
                  ` with ${result.attached_count} attachment${result.attached_count === 1 ? "" : "s"}`}
              </span>
            )}
            {result && !result.ok && (
              <span style={{ fontSize: 12.5, color: "var(--color-accent-red)", maxWidth: 360 }}>
                {result.error || "Send failed"}
              </span>
            )}
            <button
              type="button"
              className="btn btn-primary"
              onClick={submit}
              disabled={sending || Boolean(missing) || overCap}
              title={missing || "Send this email"}
              style={sending || missing || overCap ? { opacity: 0.55, cursor: "not-allowed" } : undefined}
            >
              {sending ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
              {sending ? "Sending…" : "Send"}
            </button>
          </div>
        </section>

        {/* Side column */}
        <div style={{ flex: "0 1 320px", minWidth: 280, display: "flex", flexDirection: "column", gap: 16 }}>
          <Panel icon={Server} title="Sending from">
            <div>
              <div style={{ fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)", wordBreak: "break-all" }}>
                {status.smtp_email}
              </div>
              <div style={{ fontSize: 12, color: "var(--color-text-tertiary)", marginTop: 2 }}>via {status.smtp_host}</div>
            </div>
            <p style={{ margin: 0, fontSize: 12, lineHeight: 1.55, color: "var(--color-text-muted)" }}>
              Switch accounts at the top right. Emails sent here aren't tracked or added to your
              leads — use Send Mail to email your leads.
            </p>
          </Panel>

          <Panel icon={PenLine} title="Signature">
            <select
              className="select"
              value={sigChoice}
              onChange={(e) => setSigChoice(Number(e.target.value))}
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
            {sigChoice !== -1 && sigPreview ? (
              <pre
                style={{
                  margin: 0,
                  padding: "10px 12px",
                  borderRadius: "var(--radius-md)",
                  background: "var(--color-surface-200)",
                  border: "1px solid var(--color-surface-300)",
                  fontFamily: "inherit",
                  fontSize: 12,
                  lineHeight: 1.55,
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                  color: "var(--color-text-secondary)",
                }}
              >
                {sigPreview}
              </pre>
            ) : (
              <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>No signature will be added.</div>
            )}
            <button
              type="button"
              className="btn btn-ghost"
              onClick={onOpenStatus}
              style={{ alignSelf: "flex-start", padding: "4px 8px", fontSize: 12 }}
            >
              Manage signatures
            </button>
          </Panel>
        </div>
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
  variant,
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
    background: "var(--color-surface-200)",
    color: "var(--color-text-primary)",
    fontSize: 13,
    fontFamily: "var(--font-sans)",
  };

  // variant="card": its own card with a Panel-style header (Mailer Status
  // tab). Default: bare, for hosts that supply the card (Send Mail SMTP tab).
  const card = variant === "card";
  return (
    <div className={card ? "glass-card" : undefined} style={card ? undefined : { marginTop: 28 }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          marginBottom: card ? 14 : 10,
        }}
      >
        {card ? (
          <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 14, fontWeight: 600, color: "var(--color-text-primary)" }}>
            <Users size={16} style={{ color: "var(--color-brand-500)" }} />
            Email accounts
          </div>
        ) : (
          <div style={{ fontSize: 14, color: "var(--color-text-secondary)" }}>
            Email accounts
          </div>
        )}
        <button
          type="button"
          className="btn btn-ghost"
          style={card ? { padding: "4px 10px" } : undefined}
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
                    background: "var(--color-surface-200)",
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
            background: "var(--color-surface-200)",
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
    background: "var(--color-surface-200)",
    color: "var(--color-text-primary)",
    fontSize: 13,
    fontFamily: "var(--font-sans)",
  };

  return (
    <div className="glass-card">
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          marginBottom: 14,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 14, fontWeight: 600, color: "var(--color-text-primary)" }}>
          <FileText size={16} style={{ color: "var(--color-brand-500)" }} />
          Signature templates
        </div>
        <button type="button" className="btn btn-ghost" onClick={startNew} style={{ padding: "4px 10px" }}>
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
          background: "var(--color-surface-200)",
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
        background: "var(--color-surface-200)",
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

// ----- Status tab (connection, accounts, signature, templates) --------------
// Two card columns (connection + accounts | signature + templates) so the tab
// uses the full width; they stack on a narrow window.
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

  const column = { display: "flex", flexDirection: "column", gap: 16, minWidth: 0 };

  return (
    <div style={{ height: "100%", overflowY: "auto", paddingRight: 4 }}>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(420px, 1fr))",
          gap: 16,
          alignItems: "start",
        }}
      >
        <div style={column}>
          <Panel
            icon={Wifi}
            title="Connection"
            actions={
              <button
                type="button"
                className="btn btn-ghost"
                onClick={refresh}
                disabled={loading}
                style={{ padding: "4px 10px" }}
              >
                <RefreshCw size={14} className={loading ? "animate-spin" : undefined} />
                Re-test
              </button>
            }
          >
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
            <p style={{ margin: 0, fontSize: 12, lineHeight: 1.6, color: "var(--color-text-muted)" }}>
              The Default account comes from <code>SMTP_EMAIL</code>, <code>SMTP_PASSWORD</code>,{" "}
              <code>SMTP_HOST</code>, <code>SMTP_PORT</code> and <code>SMTP_USE_SSL</code> in{" "}
              <code>.env</code> (Hostinger: <code>smtp.hostinger.com</code>, port 465, SSL). IMAP uses
              the same login. Add more accounts below.
            </p>
          </Panel>

          {/* Account management — add / pick / remove sending accounts */}
          <AccountsManager
            variant="card"
            accounts={accounts}
            activeAccountId={activeAccountId}
            onAccountsChanged={onAccountsChanged}
            onSelectAccount={onSelectAccount}
          />
        </div>

        <div style={column}>
          <Panel
            icon={PenLine}
            title="Email signature"
            actions={
              sigSavedAt && Date.now() - sigSavedAt < 3000 ? (
                <span style={{ fontSize: 12, color: "var(--color-accent-green)" }}>✓ Saved</span>
              ) : null
            }
          >
            <p style={{ margin: 0, fontSize: 12, lineHeight: 1.55, color: "var(--color-text-tertiary)" }}>
              The “Default” signature on the Compose tab. Plain text only — links work,
              formatting won’t.
            </p>
            <textarea
              className="input"
              value={signature}
              disabled={!sigLoaded || sigSaving}
              onChange={(e) => setSignature(e.target.value)}
              rows={7}
              placeholder={sigLoaded ? "" : "Loading…"}
              style={{ resize: "vertical", fontFamily: "inherit", fontSize: 12.5, minHeight: 120, lineHeight: 1.55 }}
            />
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <button
                type="button"
                className="btn btn-primary"
                onClick={saveSig}
                disabled={!sigLoaded || sigSaving}
              >
                {sigSaving ? "Saving…" : "Save signature"}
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
              >
                Reset to default
              </button>
            </div>
          </Panel>

          {/* Signature templates + per-account default */}
          <SignatureTemplatesManager
            signatures={signatures}
            accounts={accounts}
            activeAccountId={activeAccountId}
            onSignaturesChanged={onSignaturesChanged}
          />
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
    <div
      style={{
        padding: "10px 12px",
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-200)",
        border: "1px solid var(--color-surface-300)",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <div style={{ fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)" }}>{label}</div>
        {badge}
      </div>
      <div style={{ ...ellipsis, fontSize: 12, color: "var(--color-text-tertiary)", marginTop: 2 }}>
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

  // Reply (Inbox) / Follow up (Sent): open Compose addressed to that person.
  const [draft, setDraft] = useState(null);
  const startReply = useCallback((msg) => {
    const subject = (msg.subject || "").trim();
    setDraft({
      to: msg.from_email || "",
      subject: /^re:/i.test(subject) ? subject : `Re: ${subject}`,
    });
    setActiveTab("compose");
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
          <MailboxView status={status} accountId={accountId} folder="inbox" onReply={startReply} />
        )}
        {activeTab === "sent" && (
          <MailboxView status={status} accountId={accountId} folder="sent" onReply={startReply} />
        )}
        {activeTab === "compose" && (
          <ComposeTab
            status={status}
            accountId={accountId}
            signatures={signatures}
            draft={draft}
            onDraftUsed={() => setDraft(null)}
            onOpenStatus={() => setActiveTab("status")}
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
