/**
 * EluInstnt — FreeZoner Client Conversations
 * ==========================================
 * Local-first client conversation workspace. List on the left, thread + composer
 * on the right. Paste the client's latest message and/or drop screenshots, hit
 * Draft reply, and get back three things every time: the reply to send, how to
 * solve it with Claude Code, and a ready-to-paste Claude Code prompt.
 *
 * Storage + AI run entirely in the Electron main process; this screen talks to
 * them only through window.freezoner (see preload.cjs). Nothing is ever sent
 * automatically: the single outbound call is the AI request the user triggers
 * with Draft reply.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  MessagesSquare,
  Plus,
  Search,
  Trash2,
  Send,
  Paperclip,
  X,
  Copy,
  Check,
  Loader2,
  SlidersHorizontal,
  MessageSquareText,
  Wrench,
  Terminal,
  RotateCw,
} from "lucide-react";

const PROVIDER_LABELS = {
  "claude-code": "Claude Code",
  anthropic: "Anthropic API",
  openai: "OpenAI",
};
const MODEL_OPTIONS = {
  "claude-code": [{ id: "claude-opus-4-8", label: "Opus 4.8 (subscription)" }],
  anthropic: [
    { id: "claude-opus-4-8", label: "Opus 4.8" },
    { id: "claude-sonnet-4-6", label: "Sonnet 4.6 (faster)" },
  ],
  openai: [{ id: "gpt-5.5", label: "GPT-5.5" }],
};
const LEVELS = [
  { id: "max", label: "Max" },
  { id: "high", label: "High" },
  { id: "medium", label: "Medium" },
  { id: "low", label: "Low" },
];

function uid() {
  try {
    return crypto.randomUUID();
  } catch {
    return `id-${Date.now()}-${Math.round(Math.random() * 1e9)}`;
  }
}

function timeAgo(ts) {
  if (!ts) return "";
  const min = Math.round((Date.now() - ts) / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min}m ago`;
  const hr = Math.round(min / 60);
  if (hr < 24) return `${hr}h ago`;
  const day = Math.round(hr / 24);
  if (day < 7) return `${day}d ago`;
  return new Date(ts).toLocaleDateString();
}

function initials(name) {
  return (name || "?")
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("");
}

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = reject;
    r.readAsDataURL(file);
  });
}

const SPIN = "@keyframes fzspin{to{transform:rotate(360deg)}}";

export default function FreeZonerConversations() {
  const fz = typeof window !== "undefined" ? window.freezoner : null;
  const [list, setList] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [settings, setSettings] = useState(null);
  const [level, setLevel] = useState("max");
  const [bootError, setBootError] = useState("");

  const refreshList = useCallback(async () => {
    if (!fz) return;
    try {
      setList(await fz.listConversations());
    } catch (e) {
      setBootError(e?.message || "Failed to load conversations");
    }
  }, [fz]);

  const loadSettings = useCallback(async () => {
    if (!fz) return;
    try {
      setSettings(await fz.getSettings());
    } catch {
      /* settings are best-effort */
    }
  }, [fz]);

  useEffect(() => {
    refreshList();
    loadSettings();
  }, [refreshList, loadSettings]);

  const onSettingsChange = useCallback(
    async (patch) => {
      if (!fz) return;
      try {
        setSettings(await fz.setSettings(patch));
      } catch (e) {
        setBootError(e?.message || "Failed to save settings");
      }
    },
    [fz],
  );

  const handleCreate = useCallback(
    async (name) => {
      if (!fz || !name.trim()) return;
      const saved = await fz.saveConversation({ name: name.trim(), source: "upwork", messages: [] });
      await refreshList();
      setSelectedId(saved.id);
    },
    [fz, refreshList],
  );

  const handleDelete = useCallback(
    async (id) => {
      if (!fz) return;
      await fz.deleteConversation(id);
      if (selectedId === id) setSelectedId(null);
      await refreshList();
    },
    [fz, refreshList, selectedId],
  );

  if (!fz) {
    return (
      <div style={{ padding: 40, color: "var(--color-text-secondary)", fontSize: 14 }}>
        Client Conversations runs in the EluInstnt desktop app. Launch the app to use it.
      </div>
    );
  }

  return (
    <div style={{ display: "flex", height: "100%", minHeight: 0 }}>
      <style>{SPIN}</style>
      <ConversationList
        list={list}
        selectedId={selectedId}
        onSelect={setSelectedId}
        onCreate={handleCreate}
        onDelete={handleDelete}
        error={bootError}
      />
      <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>
        {selectedId ? (
          <Thread
            key={selectedId}
            fz={fz}
            convId={selectedId}
            settings={settings}
            level={level}
            setLevel={setLevel}
            onSettingsChange={onSettingsChange}
            onListChanged={refreshList}
          />
        ) : (
          <EmptyState />
        )}
      </div>
    </div>
  );
}

/* ----------------------------------------------------------------- list ----- */

function ConversationList({ list, selectedId, onSelect, onCreate, onDelete, error }) {
  const [query, setQuery] = useState("");
  const [showNew, setShowNew] = useState(false);
  const [newName, setNewName] = useState("");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return list;
    return list.filter(
      (c) => c.name?.toLowerCase().includes(q) || c.preview?.toLowerCase().includes(q),
    );
  }, [list, query]);

  async function submitNew(e) {
    e.preventDefault();
    if (!newName.trim()) return;
    await onCreate(newName);
    setNewName("");
    setShowNew(false);
  }

  return (
    <div
      style={{
        width: 300,
        flexShrink: 0,
        borderRight: "1px solid var(--color-surface-300)",
        display: "flex",
        flexDirection: "column",
        minHeight: 0,
      }}
    >
      <div style={{ padding: "16px 16px 10px" }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <MessagesSquare size={18} color="var(--color-brand-400)" />
            <div style={{ fontSize: 15, fontWeight: 700, color: "var(--color-text-primary)" }}>
              Conversations
            </div>
          </div>
          <button onClick={() => setShowNew((v) => !v)} className="no-drag" style={styles.iconBtn} title="New conversation">
            <Plus size={16} />
          </button>
        </div>
        <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 4 }}>
          Stored locally · nothing is ever sent automatically
        </div>
      </div>

      {showNew && (
        <form onSubmit={submitNew} style={{ padding: "0 16px 10px", display: "flex", gap: 6 }}>
          <input
            autoFocus
            placeholder="Client name"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            style={{ ...styles.input, flex: 1 }}
          />
          <button type="submit" disabled={!newName.trim()} style={{ ...styles.primaryBtn, opacity: newName.trim() ? 1 : 0.5 }}>
            Add
          </button>
        </form>
      )}

      <div style={{ position: "relative", padding: "0 16px 10px" }}>
        <Search size={14} style={{ position: "absolute", left: 26, top: 9, color: "var(--color-text-muted)" }} />
        <input
          placeholder="Search clients…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ ...styles.input, width: "100%", paddingLeft: 28 }}
        />
      </div>

      {error && <div style={{ padding: "0 16px 8px", color: "var(--color-accent-red)", fontSize: 12 }}>{error}</div>}

      <div style={{ flex: 1, minHeight: 0, overflowY: "auto", padding: "0 8px 12px" }}>
        {filtered.length === 0 ? (
          <div style={{ textAlign: "center", padding: "40px 16px", color: "var(--color-text-muted)", fontSize: 13 }}>
            {list.length === 0 ? "No conversations yet. Add a client to start." : "No matches."}
          </div>
        ) : (
          filtered.map((c) => (
            <ConversationRow
              key={c.id}
              c={c}
              active={c.id === selectedId}
              onClick={() => onSelect(c.id)}
              onDelete={onDelete}
            />
          ))
        )}
      </div>
    </div>
  );
}

function ConversationRow({ c, active, onClick, onDelete }) {
  const [hover, setHover] = useState(false);
  return (
    <div
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      style={{
        display: "flex",
        alignItems: "center",
        gap: 10,
        padding: "9px 10px",
        borderRadius: "var(--radius-md)",
        cursor: "pointer",
        background: active ? "var(--color-surface-200)" : hover ? "var(--color-surface-150)" : "transparent",
      }}
      onClick={onClick}
      className="no-drag"
    >
      <div style={styles.avatar}>{initials(c.name)}</div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <span style={{ fontSize: 13.5, fontWeight: 600, color: "var(--color-text-primary)", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
            {c.name}
          </span>
          {c.source && <span style={styles.pill}>{c.source}</span>}
          <span style={styles.onlineDot} title="Active" />
        </div>
        <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", marginTop: 2 }}>
          {c.preview || "No messages yet"}
        </div>
      </div>
      <div style={{ flexShrink: 0, display: "flex", alignItems: "center", gap: 6 }}>
        {hover ? (
          <button
            className="no-drag"
            title="Delete conversation"
            onClick={(e) => {
              e.stopPropagation();
              if (window.confirm(`Delete the conversation with ${c.name}? This removes all its messages and screenshots and cannot be undone.`)) {
                onDelete(c.id);
              }
            }}
            style={styles.deleteBtn}
          >
            <Trash2 size={14} />
          </button>
        ) : (
          <span style={{ fontSize: 10.5, color: "var(--color-text-muted)" }}>{timeAgo(c.updatedAt)}</span>
        )}
      </div>
    </div>
  );
}

/* --------------------------------------------------------------- thread ----- */

function Thread({ fz, convId, settings, level, setLevel, onSettingsChange, onListChanged }) {
  const [conv, setConv] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [sendError, setSendError] = useState("");
  const scrollRef = useRef(null);

  useEffect(() => {
    let alive = true;
    (async () => {
      setLoading(true);
      const c = await fz.getConversation(convId);
      if (alive) {
        setConv(c);
        setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [fz, convId]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [conv?.messages?.length, busy]);

  // Run the AI call, inserting the assistant message right after the client one.
  const runGuidance = useCallback(
    async (currentConv, clientMsg, dataUrls, priorMessages) => {
      const history = priorMessages.map((m) => ({
        role: m.role,
        text: m.role === "assistant" ? m.guidance?.clientReply || "" : m.text || "",
      }));
      const res = await fz.generateGuidance({
        history,
        clientText: clientMsg.text,
        images: dataUrls,
        level,
        clientName: currentConv.name,
        provider: settings?.provider,
        model: settings?.model,
      });
      const at = (currentConv.messages || []).findIndex((m) => m.id === clientMsg.id);
      if (res?.ok) {
        const cleared = (currentConv.messages || []).map((m) =>
          m.id === clientMsg.id ? { ...m, error: null } : m,
        );
        const aMsg = {
          id: uid(),
          role: "assistant",
          createdAt: Date.now(),
          guidance: res.guidance,
          level,
          provider: settings?.provider,
          model: settings?.model,
        };
        const merged = [...cleared.slice(0, at + 1), aMsg, ...cleared.slice(at + 1)];
        const saved = await fz.saveConversation({ ...currentConv, messages: merged });
        setConv(saved);
        onListChanged?.();
      } else {
        const marked = (currentConv.messages || []).map((m) =>
          m.id === clientMsg.id ? { ...m, error: res?.error || "The AI call failed." } : m,
        );
        const saved = await fz.saveConversation({ ...currentConv, messages: marked });
        setConv(saved);
        setSendError(res?.error || "The AI call failed.");
      }
    },
    [fz, level, settings, onListChanged],
  );

  const handleSend = useCallback(
    async (text, attachments) => {
      if (busy || !conv) return;
      const trimmed = (text || "").trim();
      if (!trimmed && attachments.length === 0) return;
      setBusy(true);
      setSendError("");

      // Persist images to disk first; keep the in-memory data URLs for the AI call.
      let imageRefs = [];
      try {
        for (const a of attachments) {
          imageRefs.push(await fz.saveImage(convId, { dataUrl: a.dataUrl, name: a.name }));
        }
      } catch (e) {
        setSendError(`Could not save image: ${e?.message || e}`);
        setBusy(false);
        return;
      }
      const dataUrls = attachments.map((a) => a.dataUrl);
      const clientMsg = { id: uid(), role: "client", createdAt: Date.now(), text: trimmed, images: imageRefs };
      const priorMessages = conv.messages || [];

      // Save the message immediately so the user's input is never lost on failure.
      const saved = await fz.saveConversation({ ...conv, messages: [...priorMessages, clientMsg] });
      setConv(saved);
      onListChanged?.();

      await runGuidance(saved, clientMsg, dataUrls, priorMessages);
      setBusy(false);
    },
    [busy, conv, fz, convId, runGuidance, onListChanged],
  );

  const handleRetry = useCallback(
    async (clientMsg) => {
      if (busy || !conv) return;
      setBusy(true);
      setSendError("");
      const idx = conv.messages.findIndex((m) => m.id === clientMsg.id);
      const priorMessages = conv.messages.slice(0, idx);
      const dataUrls = [];
      for (const ref of clientMsg.images || []) {
        const d = await fz.loadImage(convId, ref.id, ref.ext);
        if (d) dataUrls.push(d);
      }
      await runGuidance(conv, clientMsg, dataUrls, priorMessages);
      setBusy(false);
    },
    [busy, conv, fz, convId, runGuidance],
  );

  if (loading) {
    return <div style={{ padding: 24, color: "var(--color-text-tertiary)", fontSize: 13 }}>Loading…</div>;
  }
  if (!conv) {
    return <div style={{ padding: 24, color: "var(--color-accent-red)", fontSize: 13 }}>Conversation not found.</div>;
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}>
      {/* Header */}
      <div style={{ padding: "14px 20px", borderBottom: "1px solid var(--color-surface-300)", display: "flex", alignItems: "center", gap: 10 }}>
        <div style={styles.avatar}>{initials(conv.name)}</div>
        <div>
          <div style={{ fontSize: 14, fontWeight: 700, color: "var(--color-text-primary)" }}>{conv.name}</div>
          <div style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
            {conv.source} · {(conv.messages || []).length} messages
          </div>
        </div>
      </div>

      {/* Messages */}
      <div ref={scrollRef} style={{ flex: 1, minHeight: 0, overflowY: "auto", padding: "18px 20px" }}>
        {(conv.messages || []).length === 0 ? (
          <div style={{ textAlign: "center", color: "var(--color-text-muted)", fontSize: 13, padding: "40px 0" }}>
            Paste the client's latest message or drop a screenshot below, then Draft reply.
          </div>
        ) : (
          (conv.messages || []).map((m) =>
            m.role === "assistant" ? (
              <GuidanceView key={m.id} msg={m} />
            ) : (
              <ClientBubble key={m.id} fz={fz} convId={convId} msg={m} onRetry={handleRetry} busy={busy} />
            ),
          )
        )}
        {busy && (
          <div style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--color-brand-300)", fontSize: 13, margin: "10px 2px" }}>
            <Loader2 size={15} style={{ animation: "fzspin 0.8s linear infinite" }} /> Drafting reply…
          </div>
        )}
      </div>

      {sendError && (
        <div style={{ padding: "8px 20px", color: "var(--color-accent-red)", fontSize: 12, borderTop: "1px solid var(--color-surface-300)" }}>
          {sendError}
        </div>
      )}

      <Composer
        busy={busy}
        settings={settings}
        level={level}
        setLevel={setLevel}
        onSettingsChange={onSettingsChange}
        onSend={handleSend}
      />
    </div>
  );
}

function ClientBubble({ fz, convId, msg, onRetry, busy }) {
  return (
    <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 16 }}>
      <div style={{ maxWidth: "78%" }}>
        <div
          style={{
            background: "var(--color-brand-600)",
            color: "#fff",
            padding: "10px 13px",
            borderRadius: "14px 14px 4px 14px",
            fontSize: 13.5,
            lineHeight: 1.5,
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {msg.text || (msg.images?.length ? "(screenshot)" : "")}
          {msg.images?.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: msg.text ? 8 : 0 }}>
              {msg.images.map((img) => (
                <StoredImage key={img.id} fz={fz} convId={convId} image={img} />
              ))}
            </div>
          )}
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center", gap: 8, marginTop: 4 }}>
          {msg.error && (
            <button
              onClick={() => onRetry(msg)}
              disabled={busy}
              className="no-drag"
              style={{ ...styles.tinyBtn, color: "var(--color-accent-amber)", borderColor: "var(--color-accent-amber)" }}
            >
              <RotateCw size={11} /> Retry
            </button>
          )}
          <span style={{ fontSize: 10.5, color: msg.error ? "var(--color-accent-red)" : "var(--color-text-muted)" }}>
            {msg.error ? "Not answered" : timeAgo(msg.createdAt)}
          </span>
        </div>
      </div>
    </div>
  );
}

function StoredImage({ fz, convId, image }) {
  const [src, setSrc] = useState(null);
  useEffect(() => {
    let alive = true;
    fz.loadImage(convId, image.id, image.ext).then((d) => {
      if (alive) setSrc(d);
    });
    return () => {
      alive = false;
    };
  }, [fz, convId, image.id, image.ext]);
  if (!src) return <div style={{ width: 90, height: 64, borderRadius: 8, background: "rgba(0,0,0,0.25)" }} />;
  return (
    <img
      src={src}
      alt="screenshot"
      style={{ maxWidth: 180, maxHeight: 140, borderRadius: 8, border: "1px solid rgba(255,255,255,0.18)", objectFit: "cover" }}
    />
  );
}

/* ------------------------------------------------------------- guidance ----- */

function GuidanceView({ msg }) {
  const g = msg.guidance || {};
  return (
    <div style={{ marginBottom: 18, maxWidth: "92%" }}>
      {g.situation && (
        <div
          style={{
            fontSize: 12.5,
            color: "var(--color-text-secondary)",
            fontStyle: "italic",
            marginBottom: 10,
            paddingLeft: 10,
            borderLeft: "2px solid var(--color-brand-500)",
            lineHeight: 1.5,
          }}
        >
          {g.situation}
        </div>
      )}
      <GuidanceCard
        icon={<MessageSquareText size={14} />}
        title="Send this to the client"
        text={g.clientReply}
        accent="var(--color-accent-green)"
      />
      <GuidanceCard
        icon={<Wrench size={14} />}
        title="Solve it with Claude Code"
        text={g.solutionApproach}
        accent="var(--color-accent-blue)"
      />
      <GuidanceCard
        icon={<Terminal size={14} />}
        title="Claude Code prompt"
        text={g.claudeCodePrompt}
        accent="var(--color-brand-400)"
        mono
      />
      <div style={{ fontSize: 10, color: "var(--color-text-muted)", marginTop: 2 }}>
        {PROVIDER_LABELS[msg.provider] || msg.provider} · {msg.model} · thinking: {msg.level}
      </div>
    </div>
  );
}

function GuidanceCard({ icon, title, text, accent, mono }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text || "");
      setCopied(true);
      setTimeout(() => setCopied(false), 1300);
    } catch {
      /* clipboard unavailable */
    }
  }
  return (
    <div
      style={{
        background: "var(--color-surface-150)",
        border: "1px solid var(--color-surface-300)",
        borderRadius: "var(--radius-md)",
        padding: "10px 12px",
        marginBottom: 8,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 6 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 7, color: accent, fontSize: 12, fontWeight: 700 }}>
          {icon} {title}
        </div>
        <button onClick={copy} className="no-drag" style={styles.tinyBtn} title="Copy">
          {copied ? <Check size={11} /> : <Copy size={11} />} {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <div
        style={{
          fontSize: 12.5,
          color: "var(--color-text-primary)",
          lineHeight: 1.55,
          whiteSpace: "pre-wrap",
          wordBreak: "break-word",
          fontFamily: mono ? "ui-monospace, SFMono-Regular, Menlo, monospace" : "inherit",
        }}
      >
        {text}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------- composer ----- */

function Composer({ busy, settings, level, setLevel, onSettingsChange, onSend }) {
  const [text, setText] = useState("");
  const [attachments, setAttachments] = useState([]); // {id, dataUrl, name}
  const [showBackend, setShowBackend] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const fileRef = useRef(null);

  const addFiles = useCallback(async (files) => {
    const imgs = Array.from(files || []).filter((f) => f.type.startsWith("image/"));
    const next = [];
    for (const f of imgs) {
      next.push({ id: uid(), dataUrl: await fileToDataUrl(f), name: f.name || null });
    }
    if (next.length) setAttachments((prev) => [...prev, ...next]);
  }, []);

  function onPaste(e) {
    const items = e.clipboardData?.items || [];
    const files = [];
    for (const it of items) {
      if (it.kind === "file" && it.type.startsWith("image/")) {
        const f = it.getAsFile();
        if (f) files.push(f);
      }
    }
    if (files.length) {
      e.preventDefault();
      addFiles(files);
    }
  }

  function onDrop(e) {
    e.preventDefault();
    setDragOver(false);
    if (e.dataTransfer?.files?.length) addFiles(e.dataTransfer.files);
  }

  function onKeyDown(e) {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      submit();
    }
  }

  function submit() {
    if (busy) return;
    if (!text.trim() && attachments.length === 0) return;
    onSend(text, attachments);
    setText("");
    setAttachments([]);
  }

  const provider = settings?.provider || "claude-code";
  const model = settings?.model || MODEL_OPTIONS[provider]?.[0]?.id;
  const canSend = !busy && (text.trim() || attachments.length > 0);

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={onDrop}
      style={{
        borderTop: "1px solid var(--color-surface-300)",
        padding: "10px 16px 14px",
        background: dragOver ? "var(--color-surface-150)" : "transparent",
      }}
    >
      {showBackend && (
        <BackendPanel settings={settings} onSettingsChange={onSettingsChange} onClose={() => setShowBackend(false)} />
      )}

      {attachments.length > 0 && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
          {attachments.map((a) => (
            <div key={a.id} style={{ position: "relative" }}>
              <img src={a.dataUrl} alt="" style={{ width: 56, height: 56, objectFit: "cover", borderRadius: 8, border: "1px solid var(--color-surface-300)" }} />
              <button
                onClick={() => setAttachments((prev) => prev.filter((x) => x.id !== a.id))}
                className="no-drag"
                style={styles.thumbX}
                title="Remove"
              >
                <X size={11} />
              </button>
            </div>
          ))}
        </div>
      )}

      <div style={{ display: "flex", alignItems: "flex-end", gap: 8 }}>
        <button onClick={() => fileRef.current?.click()} className="no-drag" style={styles.iconBtn} title="Attach screenshot">
          <Paperclip size={17} />
        </button>
        <input
          ref={fileRef}
          type="file"
          accept="image/*"
          multiple
          style={{ display: "none" }}
          onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = "";
          }}
        />
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
          rows={2}
          placeholder="Paste the client's message (or Cmd/Ctrl+V a screenshot)…"
          style={{
            flex: 1,
            resize: "none",
            minHeight: 44,
            maxHeight: 160,
            padding: "10px 12px",
            borderRadius: "var(--radius-md)",
            border: "1px solid var(--color-surface-300)",
            background: "var(--color-surface-100)",
            color: "var(--color-text-primary)",
            fontSize: 13.5,
            lineHeight: 1.5,
            outline: "none",
            fontFamily: "inherit",
          }}
        />
        <button
          onClick={submit}
          disabled={!canSend}
          className="no-drag"
          style={{
            ...styles.primaryBtn,
            padding: "10px 16px",
            opacity: canSend ? 1 : 0.5,
            cursor: canSend ? "pointer" : "default",
            display: "flex",
            alignItems: "center",
            gap: 6,
          }}
        >
          {busy ? <Loader2 size={15} style={{ animation: "fzspin 0.8s linear infinite" }} /> : <Send size={15} />}
          Draft reply
        </button>
      </div>

      {/* Toolbar: thinking level + backend/model */}
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 8, gap: 10, flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <span style={{ fontSize: 10.5, color: "var(--color-text-muted)", marginRight: 2 }}>Thinking</span>
          {LEVELS.map((l) => {
            const active = level === l.id;
            return (
              <button
                key={l.id}
                onClick={() => setLevel(l.id)}
                className="no-drag"
                style={{
                  ...styles.levelBtn,
                  background: active ? "var(--color-brand-500)" : "transparent",
                  color: active ? "#fff" : "var(--color-text-secondary)",
                  borderColor: active ? "var(--color-brand-500)" : "var(--color-surface-300)",
                }}
              >
                {l.label}
              </button>
            );
          })}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <select
            value={provider}
            onChange={(e) => onSettingsChange({ provider: e.target.value })}
            className="no-drag"
            style={styles.select}
          >
            {Object.keys(PROVIDER_LABELS).map((p) => (
              <option key={p} value={p}>
                {PROVIDER_LABELS[p]}
              </option>
            ))}
          </select>
          <select
            value={model}
            onChange={(e) => onSettingsChange({ provider, model: e.target.value })}
            className="no-drag"
            style={styles.select}
          >
            {(MODEL_OPTIONS[provider] || []).map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </select>
          <button onClick={() => setShowBackend((v) => !v)} className="no-drag" style={styles.iconBtn} title="AI backend settings">
            <SlidersHorizontal size={15} />
          </button>
        </div>
      </div>
    </div>
  );
}

// Small popover to enter API keys (for the Anthropic / OpenAI backends). Keys are
// sent to the main process and never returned to the renderer; we only show whether
// a key is set. Claude Code needs no key (it uses the local subscription login).
function BackendPanel({ settings, onSettingsChange, onClose }) {
  const [anthropicKey, setAnthropicKey] = useState("");
  const [openAiKey, setOpenAiKey] = useState("");
  return (
    <div
      style={{
        border: "1px solid var(--color-surface-300)",
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-150)",
        padding: 12,
        marginBottom: 10,
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
        <div style={{ fontSize: 12.5, fontWeight: 700, color: "var(--color-text-primary)" }}>AI backend keys</div>
        <button onClick={onClose} className="no-drag" style={styles.iconBtn}>
          <X size={14} />
        </button>
      </div>
      <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginBottom: 10 }}>
        Claude Code uses your local subscription login (no key). Keys below stay in the desktop app, never in the
        web bundle.
      </div>

      <KeyRow
        label="Anthropic API key"
        placeholder="sk-ant-…"
        has={settings?.hasAnthropicKey}
        value={anthropicKey}
        setValue={setAnthropicKey}
        onSave={() => {
          onSettingsChange({ anthropicKey });
          setAnthropicKey("");
        }}
      />
      <KeyRow
        label="OpenAI API key"
        placeholder="sk-…"
        has={settings?.hasOpenAiKey}
        value={openAiKey}
        setValue={setOpenAiKey}
        onSave={() => {
          onSettingsChange({ openAiKey });
          setOpenAiKey("");
        }}
      />
    </div>
  );
}

function KeyRow({ label, placeholder, has, value, setValue, onSave }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
      <div style={{ width: 130, fontSize: 11.5, color: "var(--color-text-secondary)" }}>
        {label}
        {has && <span style={{ color: "var(--color-accent-green)", marginLeft: 6 }}>set ✓</span>}
      </div>
      <input
        type="password"
        placeholder={has ? "•••••••• (replace)" : placeholder}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        style={{ ...styles.input, flex: 1 }}
      />
      <button onClick={onSave} disabled={!value.trim()} className="no-drag" style={{ ...styles.primaryBtn, opacity: value.trim() ? 1 : 0.5 }}>
        Save
      </button>
    </div>
  );
}

/* ---------------------------------------------------------------- empty ----- */

function EmptyState() {
  return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", color: "var(--color-text-muted)", gap: 10 }}>
      <MessagesSquare size={36} style={{ opacity: 0.4 }} />
      <div style={{ fontSize: 14 }}>Pick a client, or add one, to start drafting replies.</div>
    </div>
  );
}

/* ---------------------------------------------------------------- styles ---- */

const styles = {
  iconBtn: {
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    width: 32,
    height: 32,
    border: "1px solid var(--color-surface-300)",
    background: "transparent",
    color: "var(--color-text-secondary)",
    borderRadius: "var(--radius-md)",
    cursor: "pointer",
    flexShrink: 0,
  },
  primaryBtn: {
    padding: "7px 12px",
    borderRadius: "var(--radius-md)",
    border: "none",
    background: "var(--color-brand-500)",
    color: "#fff",
    fontSize: 13,
    fontWeight: 600,
    cursor: "pointer",
  },
  tinyBtn: {
    display: "inline-flex",
    alignItems: "center",
    gap: 4,
    padding: "3px 8px",
    borderRadius: 6,
    border: "1px solid var(--color-surface-300)",
    background: "transparent",
    color: "var(--color-text-secondary)",
    fontSize: 10.5,
    fontWeight: 600,
    cursor: "pointer",
  },
  input: {
    padding: "8px 10px",
    borderRadius: "var(--radius-md)",
    border: "1px solid var(--color-surface-300)",
    background: "var(--color-surface-100)",
    color: "var(--color-text-primary)",
    fontSize: 13,
    outline: "none",
  },
  select: {
    padding: "6px 8px",
    borderRadius: "var(--radius-md)",
    border: "1px solid var(--color-surface-300)",
    background: "var(--color-surface-100)",
    color: "var(--color-text-secondary)",
    fontSize: 11.5,
    outline: "none",
    cursor: "pointer",
  },
  levelBtn: {
    padding: "4px 9px",
    borderRadius: 999,
    border: "1px solid var(--color-surface-300)",
    fontSize: 11,
    fontWeight: 600,
    cursor: "pointer",
  },
  avatar: {
    width: 36,
    height: 36,
    borderRadius: "50%",
    background: "var(--color-surface-300)",
    color: "var(--color-text-secondary)",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    fontSize: 12.5,
    fontWeight: 700,
    flexShrink: 0,
  },
  pill: {
    fontSize: 9,
    textTransform: "uppercase",
    letterSpacing: "0.5px",
    color: "var(--color-brand-200)",
    border: "1px solid var(--color-brand-700)",
    background: "var(--color-brand-900)",
    borderRadius: 4,
    padding: "1px 5px",
    flexShrink: 0,
  },
  onlineDot: {
    width: 7,
    height: 7,
    borderRadius: "50%",
    background: "var(--color-accent-green)",
    boxShadow: "0 0 6px var(--color-accent-green)",
    flexShrink: 0,
  },
  deleteBtn: {
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    width: 26,
    height: 26,
    border: "none",
    background: "transparent",
    color: "var(--color-text-muted)",
    borderRadius: 6,
    cursor: "pointer",
  },
  thumbX: {
    position: "absolute",
    top: -6,
    right: -6,
    width: 18,
    height: 18,
    borderRadius: "50%",
    border: "none",
    background: "var(--color-accent-red)",
    color: "#fff",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    cursor: "pointer",
  },
};
