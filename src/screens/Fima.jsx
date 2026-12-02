/**
 * EluInstnt — FIMA (conversational AI design studio)
 * ====================================================
 * A chat-driven design tool modeled on the Claude design experience: you talk to
 * FIMA on the left, your design renders live on the right. Each turn, FIMA builds
 * or refines the page, then SCREENSHOTS its own render, critiques it, and fixes
 * what it finds before handing back — the thread shows every step (plan, edit,
 * screenshot, critique, fix) as it happens.
 *
 * Screen state (no routing): a runs list, and a single-run chat+preview view.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  Palette,
  Plus,
  Zap,
  Figma as FigmaIcon,
  ArrowLeft,
  RefreshCw,
  Trash2,
  FileCode2,
  FileText,
  X,
  Cpu,
  KeyRound,
  ChevronRight,
  Brain,
  Wand2,
  Camera,
  Eye,
  Globe,
  AlertTriangle,
  Send,
  Paperclip,
  Monitor,
  Smartphone,
  RotateCw,
  Download,
  ClipboardCopy,
  Check,
  Loader2,
  Sparkles,
  Package,
  Github,
  ExternalLink,
  FolderOpen,
  DownloadCloud,
  Image as ImageIcon,
  Link2,
  FileUp,
  FileArchive,
  Play,
  Square,
  Radio,
} from "lucide-react";
import {
  fimaListRuns,
  fimaCreateRun,
  fimaQuickGenerate,
  fimaOpRun,
  fimaOpBundle,
  fimaGetRun,
  fimaPatchRun,
  fimaDeleteRun,
  fimaUploadInputs,
  fimaDeleteInput,
  fimaInputImageUrl,
  fimaGetEngine,
  fimaSetEngine,
  fimaGetPlaybook,
  fimaSavePlaybook,
  fimaResetPlaybook,
  fimaSendChat,
  fimaGetThread,
  fimaMessageShotUrl,
  fimaListFormats,
  fimaGithubStatus,
  fimaExport,
  fimaExportPng,
  fimaListProjects,
  fimaPushProject,
  fimaDeleteProject,
  fimaProjectDownloadUrl,
  fimaImport,
  fimaImportZip,
  fimaFigmaStatus,
  fimaSetFigmaToken,
  fimaFigmaVerify,
  fimaDeleteFigmaToken,
} from "../api/client.js";
import FimaPreview from "../components/FimaPreview.jsx";
import FimaScreenGallery from "../components/FimaScreenGallery.jsx";

// Some imported pages legitimately need external resources to run (e.g. a claude
// .dc.html bundle that loads React from a CDN, or any page referencing remote
// js/css/fonts). Those get the network-allowed preview; self-contained generated
// designs stay on the strict offline preview.
function previewNeedsNetwork(html) {
  if (!html) return false;
  return /__bundler|<x-dc\b|type=["']text\/(?:babel|jsx|x-dc)["']|unpkg\.com|cdn\.jsdelivr|cdnjs\.|fonts\.googleapis|<(?:script|link)[^>]+(?:src|href)=["']https?:/i.test(html);
}

function timeAgo(iso) {
  if (!iso) return "";
  const min = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min}m ago`;
  const hr = Math.round(min / 60);
  if (hr < 24) return `${hr}h ago`;
  return new Date(iso).toLocaleDateString();
}

export default function Fima() {
  const [selectedId, setSelectedId] = useState(null);
  return selectedId ? (
    <RunDetail runId={selectedId} onBack={() => setSelectedId(null)} />
  ) : (
    <RunList onOpen={setSelectedId} />
  );
}

// ============================ RUNS LIST ============================ //

function RunList({ onOpen }) {
  const [runs, setRuns] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  const [quickOpen, setQuickOpen] = useState(false);
  const [fimaOpOpen, setFimaOpOpen] = useState(false);

  const load = useCallback(async () => {
    setError("");
    try {
      setRuns(await fimaListRuns());
    } catch (e) {
      setError(e?.message || "Failed to load runs");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function newRun() {
    try {
      const run = await fimaCreateRun({ title: "Untitled design" });
      onOpen(run.id);
    } catch (e) {
      setError(e?.message || "Failed to create run");
    }
  }

  async function remove(id, e) {
    e.stopPropagation();
    try {
      await fimaDeleteRun(id);
      setRuns((prev) => prev.filter((r) => r.id !== id));
    } catch (err) {
      setError(err?.message || "Failed to delete");
    }
  }

  return (
    <div style={{ padding: "24px 28px", height: "100%", overflowY: "auto" }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 20 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <Palette size={22} color="var(--color-brand-500)" />
          <div>
            <h1 style={{ fontSize: 20, fontWeight: 700, color: "var(--color-text-primary)", margin: 0 }}>
              FIMA
            </h1>
            <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>
              Conversational design studio · chat, and it builds, screenshots, and fixes its own work
            </div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button onClick={load} className="no-drag" style={btnGhost}>
            <RefreshCw size={15} /> Refresh
          </button>
          <button onClick={() => setImportOpen(true)} className="no-drag" style={btnGhost}>
            <DownloadCloud size={15} /> Import
          </button>
          <button onClick={() => setQuickOpen(true)} className="no-drag" style={btnGhost}>
            <Zap size={15} /> Quick generate
          </button>
          <button onClick={() => setFimaOpOpen(true)} className="no-drag" style={btnGhost}>
            <FigmaIcon size={15} /> FimaOP
          </button>
          <button onClick={newRun} className="no-drag" style={btnPrimary}>
            <Plus size={15} /> New design
          </button>
        </div>
      </div>

      {importOpen && (
        <ImportModal onClose={() => setImportOpen(false)} onImported={(id) => onOpen(id)} />
      )}
      {quickOpen && (
        <QuickModal onClose={() => setQuickOpen(false)} onCreated={(id) => onOpen(id)} />
      )}
      {fimaOpOpen && (
        <FimaOpModal onClose={() => setFimaOpOpen(false)} onCreated={(id) => onOpen(id)} />
      )}

      {error && <div style={{ color: "var(--color-danger, #f87171)", marginBottom: 12, fontSize: 13 }}>{error}</div>}

      <DesignKnowledge />

      {loading ? (
        <div style={{ color: "var(--color-text-tertiary)", fontSize: 13 }}>Loading…</div>
      ) : runs.length === 0 ? (
        <div style={{ textAlign: "center", padding: "60px 20px", color: "var(--color-text-muted)" }}>
          <Palette size={32} style={{ opacity: 0.4, marginBottom: 12 }} />
          <div style={{ fontSize: 14 }}>No designs yet. Create one and start chatting.</div>
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          {runs.map((r) => (
            <motion.button
              key={r.id}
              whileTap={{ scale: 0.995 }}
              onClick={() => onOpen(r.id)}
              className="no-drag"
              style={rowStyle}
              onMouseEnter={(e) => (e.currentTarget.style.background = "var(--color-surface-200)")}
              onMouseLeave={(e) => (e.currentTarget.style.background = "transparent")}
            >
              <div style={{ flex: 1, minWidth: 0, textAlign: "left" }}>
                <div style={{ fontSize: 14, fontWeight: 600, color: "var(--color-text-primary)" }}>{r.title}</div>
                <div style={{ fontSize: 12, color: "var(--color-text-muted)", marginTop: 2 }}>
                  {r.input_count} reference{r.input_count === 1 ? "" : "s"} · {timeAgo(r.updated_at)}
                </div>
              </div>
              <span
                role="button"
                onClick={(e) => remove(r.id, e)}
                style={{ ...iconBtn, padding: 6 }}
                title="Delete design"
              >
                <Trash2 size={14} />
              </span>
              <ChevronRight size={16} color="var(--color-text-muted)" />
            </motion.button>
          ))}
        </div>
      )}
    </div>
  );
}

// ============================ RUN DETAIL (chat + preview) ============================ //

const STEP_META = {
  research: { icon: Globe, label: "Researching" },
  plan: { icon: Brain, label: "Planning" },
  edit: { icon: Wand2, label: "Editing" },
  screenshot: { icon: Camera, label: "Screenshot" },
  critique: { icon: Eye, label: "Reviewing" },
  fix: { icon: Wand2, label: "Fixing" },
  reference: { icon: ImageIcon, label: "Original" },
  tokens: { icon: Palette, label: "Tokens" },
  import: { icon: DownloadCloud, label: "Importing" },
  error: { icon: AlertTriangle, label: "Error" },
};

function RunDetail({ runId, onBack }) {
  const [run, setRun] = useState(null);
  const [inputs, setInputs] = useState([]);
  const [engine, setEngine] = useState(null);
  const [error, setError] = useState("");
  const [title, setTitle] = useState("");

  // Chat thread + live status
  const [messages, setMessages] = useState([]);
  const [status, setStatus] = useState("idle");
  const [statusDetail, setStatusDetail] = useState("");
  const [outputs, setOutputs] = useState([]); // newest first

  // Composer
  const [draft, setDraft] = useState("");
  const [matchExactly, setMatchExactly] = useState(false);
  const [sending, setSending] = useState(false);
  const refInputRef = useRef(null);

  // Preview
  const [selectedVersionId, setSelectedVersionId] = useState(null);
  const [followLatest, setFollowLatest] = useState(true);
  const [viewport, setViewport] = useState("desktop"); // desktop | mobile
  const [reloadKey, setReloadKey] = useState(0);
  const [copied, setCopied] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [appRunning, setAppRunning] = useState(false); // FimaOP play/stop state
  const [runConfigOpen, setRunConfigOpen] = useState(false);
  const [runLive, setRunLive] = useState(false); // opened via the Live (iOS simulator) button

  const threadRef = useRef(null);
  const pollRef = useRef(null);

  const running = status === "running" || sending;

  const loadRun = useCallback(async () => {
    try {
      const { run: r, inputs: ins } = await fimaGetRun(runId);
      setRun(r);
      setInputs(ins);
      setTitle(r.title || "");
    } catch (e) {
      setError(e?.message || "Failed to load run");
    }
  }, [runId]);

  const refreshThread = useCallback(async () => {
    try {
      const data = await fimaGetThread(runId);
      setMessages(data.messages || []);
      setStatus(data.status || "idle");
      setStatusDetail(data.status_detail || "");
      setOutputs(data.outputs || []);
      return data;
    } catch {
      return null;
    }
  }, [runId]);

  // Initial load
  useEffect(() => {
    loadRun();
    fimaGetEngine().then(setEngine).catch(() => {});
    refreshThread();
  }, [loadRun, refreshThread]);

  // Poll while a turn is running; stop when it goes idle.
  useEffect(() => {
    if (status !== "running") {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
      return;
    }
    if (pollRef.current) return;
    pollRef.current = setInterval(refreshThread, 1500);
    return () => {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [status, refreshThread]);

  // Follow the newest version into the preview unless the user pinned one.
  useEffect(() => {
    if (followLatest && outputs.length) setSelectedVersionId(outputs[0].id);
  }, [outputs, followLatest]);

  // Keep the thread scrolled to the latest message / step.
  useEffect(() => {
    const el = threadRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, statusDetail]);

  const selected =
    outputs.find((o) => o.id === selectedVersionId) || outputs[0] || null;
  const versionsAsc = [...outputs].sort((a, b) => a.version - b.version);

  async function send() {
    const msg = draft.trim();
    if (!msg || running) return;
    setSending(true);
    setError("");
    // Optimistic: show the user's message + a running state immediately.
    setMessages((prev) => [
      ...prev,
      { id: `tmp-${Date.now()}`, role: "user", content: msg, created_at: new Date().toISOString() },
    ]);
    setDraft("");
    setFollowLatest(true);
    try {
      await fimaSendChat(runId, msg, matchExactly);
      setStatus("running");
      setStatusDetail("Getting started");
      await refreshThread();
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Failed to send");
      setStatus("idle");
    } finally {
      setSending(false);
    }
  }

  async function uploadRefs(fileList) {
    const arr = Array.from(fileList || []);
    if (!arr.length) return;
    setError("");
    try {
      await fimaUploadInputs(runId, arr);
      await loadRun();
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Upload failed");
    }
  }

  function onComposerPaste(e) {
    const imgs = [];
    for (const it of e.clipboardData?.items || []) {
      if (it.type.startsWith("image/")) {
        const b = it.getAsFile();
        if (b) imgs.push(b);
      }
    }
    if (imgs.length) {
      e.preventDefault();
      uploadRefs(imgs);
    }
  }

  async function removeInput(id) {
    try {
      await fimaDeleteInput(id);
      setInputs((prev) => prev.filter((i) => i.id !== id));
    } catch (e) {
      setError(e?.message || "Failed to remove reference");
    }
  }

  async function patch(fields) {
    try {
      setRun(await fimaPatchRun(runId, fields));
    } catch (e) {
      setError(e?.message || "Failed to save");
    }
  }

  async function toggleEngine() {
    if (!engine) return;
    const next = engine.engine === "claude_code" ? "api" : "claude_code";
    try {
      setEngine(await fimaSetEngine(next));
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Failed to switch engine");
    }
  }

  function pickVersion(id) {
    setSelectedVersionId(id);
    setFollowLatest(false);
  }

  function copyHtml() {
    if (!selected?.content) return;
    navigator.clipboard?.writeText(selected.content).then(
      () => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      },
      () => {},
    );
  }

  function exportHtml() {
    if (!selected?.content) return;
    const safe = (run?.title || "fima-design").replace(/[^a-z0-9_-]+/gi, "-").toLowerCase();
    const blob = new Blob([selected.content], { type: "text/html" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${safe}-v${selected.version}.html`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const imageInputs = inputs.filter((i) => i.kind === "image");
  const fileInputs = inputs.filter((i) => i.kind !== "image");

  return (
    <div style={shell}>
      <style>{`.fima-spin{animation:fimaspin 0.9s linear infinite}@keyframes fimaspin{to{transform:rotate(360deg)}}`}</style>

      {/* ===================== LEFT: chat ===================== */}
      <div style={chatPane}>
        {/* Header */}
        <div style={chatHeader}>
          <button onClick={onBack} style={iconBtn} title="Back to designs">
            <ArrowLeft size={18} />
          </button>
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            onBlur={() => title.trim() && title !== run?.title && patch({ title: title.trim() })}
            style={{ ...input, flex: 1, fontSize: 14, fontWeight: 700, border: "none", background: "transparent", padding: "4px 6px" }}
          />
          {engine && (
            <button onClick={toggleEngine} style={enginePill} title="Switch FIMA engine (Convinea = your Claude subscription)">
              {engine.engine === "claude_code" ? <Cpu size={12} /> : <KeyRound size={12} />}
              {engine.engine === "claude_code" ? "Convinea · Opus" : "API · Opus 4.8"}
            </button>
          )}
        </div>

        {error && <div style={{ color: "var(--color-danger, #f87171)", fontSize: 12.5, padding: "0 14px 8px" }}>{error}</div>}

        {/* Thread */}
        <div ref={threadRef} style={thread}>
          {messages.length === 0 && (
            <div style={emptyChat}>
              <Sparkles size={26} color="var(--color-brand-500)" style={{ marginBottom: 10 }} />
              <div style={{ fontSize: 14, fontWeight: 600, color: "var(--color-text-primary)", marginBottom: 6 }}>
                Describe what you want to create
              </div>
              <div style={{ fontSize: 12.5, color: "var(--color-text-muted)", lineHeight: 1.55, maxWidth: 320 }}>
                Tell FIMA what to build (attach a screenshot to match a reference). It plans,
                builds, screenshots its own render, critiques it, and fixes what it finds, then
                shows you the result on the right.
              </div>
            </div>
          )}

          {messages.map((m) => (
            <ChatMessage key={m.id} m={m} onPickOutput={pickVersion} />
          ))}

          {running && (
            <div style={thinkingRow}>
              <Loader2 size={14} className="fima-spin" color="var(--color-brand-500)" />
              <span>{statusDetail || "Working"}…</span>
            </div>
          )}
        </div>

        {/* References (for match-exactly / visual guides) */}
        {(imageInputs.length > 0 || fileInputs.length > 0) && (
          <div style={refStrip}>
            {imageInputs.map((i) => (
              <div key={i.id} style={refThumb}>
                <button onClick={() => removeInput(i.id)} style={removeChip} title="Remove">
                  <X size={10} />
                </button>
                <img src={fimaInputImageUrl(i.id)} alt={i.filename} style={refThumbImg} />
              </div>
            ))}
            {fileInputs.map((i) => (
              <div key={i.id} style={{ ...refThumb, width: 96 }} title={i.filename}>
                <button onClick={() => removeInput(i.id)} style={removeChip} title="Remove">
                  <X size={10} />
                </button>
                <div style={refFileBox}>
                  {i.kind === "text" ? <FileCode2 size={16} /> : <FileText size={16} />}
                  <span style={refFileName}>{i.filename}</span>
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Composer */}
        <div style={composer}>
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onPaste={onComposerPaste}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }}
            placeholder={
              outputs.length
                ? "Describe a change… (Shift+Enter for a new line)"
                : "Describe what you want to create… (Shift+Enter for a new line)"
            }
            rows={3}
            style={composerInput}
          />
          <div style={composerBar}>
            <button
              onClick={() => refInputRef.current?.click()}
              style={composerIconBtn}
              title="Attach a reference screenshot or code file"
            >
              <Paperclip size={15} />
            </button>
            <label style={matchLabel} title="Reproduce an attached screenshot exactly instead of redesigning">
              <input type="checkbox" checked={matchExactly} onChange={(e) => setMatchExactly(e.target.checked)} />
              Match exactly
            </label>
            <span style={{ flex: 1 }} />
            <button
              onClick={send}
              disabled={running || !draft.trim()}
              style={{ ...sendBtn, opacity: running || !draft.trim() ? 0.5 : 1 }}
              title="Send"
            >
              {running ? <Loader2 size={15} className="fima-spin" /> : <Send size={15} />}
            </button>
          </div>
          <input
            ref={refInputRef}
            type="file"
            accept="image/*,.html,.htm,.css,.scss,.less,.js,.jsx,.ts,.tsx,.json,.md,.txt,.svg,.vue,.astro"
            multiple
            style={{ display: "none" }}
            onChange={(e) => {
              uploadRefs(e.target.files);
              e.target.value = "";
            }}
          />
        </div>
      </div>

      {/* ===================== RIGHT: live preview ===================== */}
      <div style={previewPane}>
        <div style={previewToolbar}>
          {versionsAsc.length > 0 ? (
            <div style={{ display: "flex", gap: 4, alignItems: "center", overflowX: "auto" }}>
              {versionsAsc.map((v) => (
                <button
                  key={v.id}
                  onClick={() => pickVersion(v.id)}
                  title={v.feedback ? `Update: ${v.feedback}` : "Generated"}
                  style={selected?.id === v.id ? versionTabActive : versionTab}
                >
                  v{v.version}
                </button>
              ))}
            </div>
          ) : (
            <span style={{ fontSize: 12, color: "var(--color-text-muted)" }}>No design yet</span>
          )}
          <span style={{ flex: 1 }} />
          <button
            onClick={() => setViewport(viewport === "desktop" ? "mobile" : "desktop")}
            style={toolBtn}
            title={viewport === "desktop" ? "Preview mobile width" : "Preview desktop width"}
          >
            {viewport === "desktop" ? <Smartphone size={14} /> : <Monitor size={14} />}
          </button>
          <button
            onClick={() => { setRunLive(false); setRunConfigOpen(true); }}
            style={{ ...toolBtn, color: !appRunning ? "#3ddc84" : "var(--color-text-muted)" }}
            title="Run — generate a React Native app from the uploaded design"
            disabled={appRunning}
          >
            <Play size={14} fill="currentColor" />
          </button>
          <button
            onClick={() => setAppRunning(false)}
            style={{ ...toolBtn, color: appRunning ? "#f04438" : "var(--color-text-muted)" }}
            title="Stop"
            disabled={!selected || !appRunning}
          >
            <Square size={14} fill="currentColor" />
          </button>
          <button
            onClick={() => { setRunLive(true); setRunConfigOpen(true); }}
            style={{ ...toolBtn, color: "#ef4dbf" }}
            title="Live — run on the iOS Simulator"
          >
            <Radio size={14} />
          </button>
          <button onClick={() => setReloadKey((k) => k + 1)} style={toolBtn} title="Reload preview" disabled={!selected}>
            <RotateCw size={14} />
          </button>
          <button onClick={copyHtml} style={toolBtn} title="Copy HTML" disabled={!selected}>
            {copied ? <Check size={14} /> : <ClipboardCopy size={14} />}
          </button>
          <button onClick={exportHtml} style={toolBtn} title="Export .html" disabled={!selected}>
            <Download size={14} />
          </button>
          <button
            onClick={() => setExportOpen(true)}
            style={{ ...exportBtn, opacity: selected ? 1 : 0.5 }}
            title="Export as a real project (HTML, Next.js, full-stack) and push to GitHub"
            disabled={!selected}
          >
            <Package size={14} /> Export
          </button>
        </div>

        <div style={previewStage}>
          {selected ? (
            <div style={viewport === "mobile" ? mobileFrame : desktopFrame}>
              <FimaPreview
                key={`${selected.id}-${reloadKey}`}
                html={selected.content}
                allowNetwork={previewNeedsNetwork(selected.content)}
              />
            </div>
          ) : (
            <div style={previewEmpty}>
              <Palette size={30} style={{ opacity: 0.35, marginBottom: 12 }} />
              <div style={{ fontSize: 13.5 }}>Your design will appear here.</div>
              <div style={{ fontSize: 12, color: "var(--color-text-muted)", marginTop: 4 }}>
                Start by describing it in the chat on the left.
              </div>
            </div>
          )}
        </div>
      </div>

      {exportOpen && (
        <ExportModal
          runId={runId}
          sourceOutputId={selected?.id || null}
          onClose={() => setExportOpen(false)}
        />
      )}

      {runConfigOpen && (
        <RunConfigModal
          live={runLive}
          onClose={() => setRunConfigOpen(false)}
          onRunning={() => setAppRunning(true)}
          onStopped={() => setAppRunning(false)}
        />
      )}
    </div>
  );
}

// One thread entry: user bubble, assistant text, or an agent step row.
function ChatMessage({ m, onPickOutput }) {
  if (m.role === "user") {
    return (
      <div style={{ display: "flex", justifyContent: "flex-end" }}>
        <div style={userBubble}>{m.content}</div>
      </div>
    );
  }

  if (m.role === "assistant") {
    return (
      <div style={{ display: "flex", gap: 8, alignItems: "flex-start" }}>
        <div style={assistantAvatar}>
          <Sparkles size={12} />
        </div>
        <div style={assistantText}>{m.content}</div>
      </div>
    );
  }

  // step
  const meta = STEP_META[m.kind] || { icon: Wand2, label: "Working" };
  const Icon = meta.icon;
  const isError = m.kind === "error";
  return (
    <div style={{ ...stepRow, ...(isError ? { borderColor: "var(--color-danger, #f87171)" } : null) }}>
      <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
        <Icon size={13} color={isError ? "var(--color-danger, #f87171)" : "var(--color-brand-500)"} />
        <span style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: 0.4, color: "var(--color-text-muted)" }}>
          {meta.label}
        </span>
      </div>
      {m.content && <div style={stepText}>{m.content}</div>}
      {m.shot_path && (
        <button
          onClick={() => m.output_id && onPickOutput(m.output_id)}
          style={{ ...shotThumbBtn, cursor: m.output_id ? "pointer" : "default" }}
          title={m.output_id ? "Show this version in the preview" : "Reference image"}
        >
          <img src={fimaMessageShotUrl(m.id)} alt="render" style={shotThumbImg} />
        </button>
      )}
    </div>
  );
}

// ============================ IMPORT (bring an existing design in) ============================ //

const IMPORT_TABS = [
  { id: "html", label: "Paste HTML", icon: FileUp },
  { id: "url", label: "URL", icon: Link2 },
  { id: "zip", label: "ZIP", icon: FileArchive },
  { id: "figma", label: "Figma", icon: ImageIcon },
];

// Quick Generate: an item + a platform makes a finished design in the house
// style. It creates a brand-new run and drops you straight into it, where the
// normal build/screenshot/fix loop runs live. "Full flow" plans the complete
// screen set for the app and assembles them into one artboard; "Single screen"
// builds just one. Common items are offered as one-tap chips, but anything works.
const QUICK_ITEMS = ["Shoe store", "Food delivery", "Banking app", "Checkout", "Profile", "Fitness tracker"];

function QuickModal({ onClose, onCreated }) {
  const [item, setItem] = useState("");
  const [platform, setPlatform] = useState("mobile");
  const [mode, setMode] = useState("flow");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run() {
    const it = item.trim();
    if (!it) {
      setError("Name what to generate (e.g. shoe store, food delivery, checkout).");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const { run: created } = await fimaQuickGenerate(it, platform, mode);
      onCreated(created.id);
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Quick generate failed");
      setBusy(false);
    }
  }

  return (
    <div style={modalOverlay} onClick={onClose}>
      <div style={{ ...modalCard, width: 460 }} onClick={(e) => e.stopPropagation()} className="no-drag">
        <div style={modalHeader}>
          <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
            <Zap size={18} color="var(--color-brand-500)" />
            <div style={{ fontSize: 15, fontWeight: 700, color: "var(--color-text-primary)" }}>Quick generate</div>
          </div>
          <button onClick={onClose} style={iconBtn} title="Close">
            <X size={18} />
          </button>
        </div>

        <div style={modalBody}>
          <div style={sectionLabel}>What to generate</div>
          <input
            autoFocus
            value={item}
            onChange={(e) => setItem(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && !busy && run()}
            placeholder="e.g. shoe store, food delivery, banking app, checkout"
            style={{ ...input, width: "100%", marginBottom: 10 }}
          />
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 16 }}>
            {QUICK_ITEMS.map((q) => (
              <button key={q} onClick={() => setItem(q)} style={item === q ? segActive : segInactive}>
                {q}
              </button>
            ))}
          </div>

          <div style={sectionLabel}>Scope</div>
          <div style={{ display: "flex", gap: 6, marginBottom: 6 }}>
            <button onClick={() => setMode("flow")} style={mode === "flow" ? segActive : segInactive}>
              Full flow
            </button>
            <button onClick={() => setMode("single")} style={mode === "single" ? segActive : segInactive}>
              Single screen
            </button>
          </div>
          <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 16 }}>
            {mode === "flow"
              ? "Plans the complete screen set for the app and builds them into one artboard."
              : "Builds one focused screen in the house style."}
          </div>

          <div style={sectionLabel}>Platform</div>
          <div style={{ display: "flex", gap: 6, marginBottom: 18 }}>
            <button onClick={() => setPlatform("mobile")} style={platform === "mobile" ? segActive : segInactive}>
              <Smartphone size={13} style={{ marginRight: 5, verticalAlign: "-2px" }} />
              Mobile
            </button>
            <button onClick={() => setPlatform("web")} style={platform === "web" ? segActive : segInactive}>
              <Monitor size={13} style={{ marginRight: 5, verticalAlign: "-2px" }} />
              Web
            </button>
          </div>

          {error && <div style={{ color: "var(--color-danger, #f87171)", fontSize: 12.5, marginBottom: 12 }}>{error}</div>}

          <button onClick={run} disabled={busy} className="no-drag" style={{ ...btnPrimary, width: "100%", justifyContent: "center", opacity: busy ? 0.7 : 1 }}>
            {busy ? <Loader2 size={15} className="fima-spin" /> : <Zap size={15} />}
            {busy ? (mode === "flow" ? "Generating flow…" : "Generating…") : "Generate"}
          </button>
        </div>
      </div>
    </div>
  );
}

// FimaOP: Figma link -> production-grade runnable project. Step 1 link (+ token
// if none saved), Step 2 platform, Step 3 framework (conditioned on platform).
const FIMAOP_TARGETS = {
  web: [
    { id: "nextjs", label: "Next.js" },
    { id: "angular", label: "Angular" },
    { id: "react", label: "React (Vite)" },
  ],
  mobile: [
    { id: "react_native", label: "React Native" },
    { id: "flutter", label: "Flutter" },
    { id: "ios_swiftui", label: "iOS (SwiftUI)" },
    { id: "android_compose", label: "Android (Compose)" },
  ],
};
// Faithful mode = deterministic transpiler (no LLM). Limited to targets it emits.
const FAITHFUL_TARGETS = {
  web: [
    { id: "react", label: "React" },
    { id: "html", label: "HTML" },
  ],
  mobile: [{ id: "react_native", label: "React Native" }],
};

function FimaOpModal({ onClose, onCreated }) {
  const [figmaUrl, setFigmaUrl] = useState("");
  const [platform, setPlatform] = useState("web");
  const [target, setTarget] = useState("nextjs");
  const [faithful, setFaithful] = useState(false);
  const [tokenInput, setTokenInput] = useState("");
  const [last4, setLast4] = useState(null);
  const [tokenStatus, setTokenStatus] = useState(null); // {status, handle, email} | null
  const [verifying, setVerifying] = useState(false);
  const [savingTok, setSavingTok] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [rateLimit, setRateLimit] = useState(null); // {limited, until, tier} | null
  const [refresh, setRefresh] = useState(false);     // bypass cache (uses quota)
  const [pixelPerfect, setPixelPerfect] = useState(false); // strict web-build verify
  const [figmaMcp, setFigmaMcp] = useState(false);   // enrich with Figma MCP tokens/components
  const [source, setSource] = useState("link");      // "link" | "upload"
  const [bundle, setBundle] = useState(null);        // decoded/parsed fimaop-export bundle
  const [bundleName, setBundleName] = useState("");
  const [decoding, setDecoding] = useState(false);
  const [selected, setSelected] = useState([]);      // per-screen include flags (.fig)

  const verify = useCallback(async (tok) => {
    setVerifying(true);
    try {
      setTokenStatus(await fimaFigmaVerify(tok || null));
    } catch {
      setTokenStatus({ status: "unreachable" });
    } finally {
      setVerifying(false);
    }
  }, []);

  useEffect(() => {
    fimaFigmaStatus()
      .then((s) => {
        setLast4(s.last4 || null);
        setRateLimit(s.rate_limit || null);
        if (s.connected) verify();
        else setTokenStatus({ status: "none" });
      })
      .catch(() => setTokenStatus({ status: "none" }));
  }, [verify]);

  async function saveToken() {
    const t = tokenInput.trim();
    if (!t) return;
    setSavingTok(true);
    setError("");
    try {
      const s = await fimaSetFigmaToken(t);
      setLast4(s.last4 || null);
      setTokenInput("");
      await verify(); // verify the just-saved token
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Couldn't save the token");
    } finally {
      setSavingTok(false);
    }
  }

  async function removeToken() {
    setSavingTok(true);
    try {
      await fimaDeleteFigmaToken();
    } catch {
      /* ignore */
    }
    setLast4(null);
    setTokenInput("");
    setTokenStatus({ status: "none" });
    setSavingTok(false);
  }

  // Uploads always use the deterministic faithful transpiler.
  const upload = source === "upload";
  const useFaithful = faithful || upload;
  const frameworks = (useFaithful ? FAITHFUL_TARGETS : FIMAOP_TARGETS)[platform];

  function pickPlatform(p) {
    setPlatform(p);
    setTarget((useFaithful ? FAITHFUL_TARGETS : FIMAOP_TARGETS)[p][0].id);
  }
  function toggleFaithful(f) {
    setFaithful(f);
    setTarget((f ? FAITHFUL_TARGETS : FIMAOP_TARGETS)[platform][0].id);
  }
  function pickSource(s) {
    setSource(s);
    const ff = s === "upload" || faithful;
    setTarget((ff ? FAITHFUL_TARGETS : FIMAOP_TARGETS)[platform][0].id);
  }

  async function handleBundleFile(file) {
    if (!file) return;
    setError("");
    setBundle(null);
    setBundleName(file.name);
    setDecoding(true);
    try {
      let b;
      if (/\.fig$/i.test(file.name)) {
        const [{ decodeFig }, { setFigSource }] = await Promise.all([
          import("../lib/figDecode.js"), import("../lib/figStore.js"),
        ]); // lazy: heavy libs
        const ab = await file.arrayBuffer();
        b = await decodeFig(ab);
        setFigSource(ab, file.name); // so the preview Play button can generate code later
      } else {
        b = JSON.parse(await file.text());
      }
      const units = (Array.isArray(b?.screens) && b.screens.length) || (Array.isArray(b?.frames) && b.frames.length);
      if (!b || b.schema !== "fimaop-export-v1" || !units)
        throw new Error("not a fimaop-export-v1 bundle (need schema + frames or screens)");
      setBundle(b);
      setSelected(Array.isArray(b.screens) ? b.screens.map((s) => s.included !== false) : []);
    } catch (e) {
      setError("Couldn't read that file: " + (e?.message || e));
      setBundle(null);
    } finally {
      setDecoding(false);
    }
  }

  // Mobile (Opus path) verifies on a native simulator; without one, screens are
  // honestly "unverified". Faithful mode is deterministic and pixel-exact instead.
  const native = platform === "mobile";

  const trimmedUrl = figmaUrl.trim();
  const urlValid = /figma\.com\/(file|design)\//i.test(trimmedUrl) || /^[A-Za-z0-9]{15,}$/.test(trimmedUrl);
  const tokenOk = tokenStatus?.status === "valid";
  // A fresh build during a known cooldown needs a Figma call; cached re-runs don't.
  const blockedByCooldown = !!rateLimit?.limited && refresh;
  const selCount = selected.filter(Boolean).length;
  const canBuild = upload
    ? (!busy && !decoding && !!bundle && (!bundle.screens || selCount > 0))
    : (!busy && urlValid && tokenOk && !blockedByCooldown);

  async function run() {
    setBusy(true);
    setError("");
    try {
      let created;
      if (upload) {
        if (!bundle) { setError("Upload a .fig or .fimaop.json export first."); setBusy(false); return; }
        let b = bundle;
        if (Array.isArray(bundle.screens)) {
          const chosen = bundle.screens.filter((_, i) => selected[i]);
          if (!chosen.length) { setError("Select at least one screen to build."); setBusy(false); return; }
          // The verified SVG screens embed their images as inline data URIs, so we
          // keep bundle.images intact (no assets/<hash> refs to dedup against) — the
          // export/run-summary still see the real images.
          b = { ...bundle, screens: chosen };
        }
        ({ run: created } = await fimaOpBundle({ bundle: b, platform, target }));
      } else {
        if (!urlValid) { setError("That doesn't look like a Figma file/design link (figma.com/design/… or /file/…)."); setBusy(false); return; }
        if (!tokenOk) { setError("Add a valid Figma token first (the status chip must be green)."); setBusy(false); return; }
        ({ run: created } = await fimaOpRun({
          figmaUrl: trimmedUrl, platform, target,
          figmaToken: null, faithful, refresh,
          pixelPerfect: pixelPerfect && !useFaithful && platform === "web",
          figmaMcp: figmaMcp && !useFaithful,
        }));
      }
      onCreated(created.id);
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "FimaOP failed to start");
      setBusy(false);
    }
  }

  function tokenChip() {
    const s = verifying ? "checking" : tokenStatus?.status || "none";
    const base = { display: "inline-flex", alignItems: "center", gap: 6, fontSize: 11.5, fontWeight: 600,
      padding: "4px 9px", borderRadius: 14, lineHeight: 1.3 };
    if (s === "checking")
      return <span style={{ ...base, background: "var(--color-surface-200)", color: "var(--color-text-muted)" }}><Loader2 size={11} className="fima-spin" /> Checking token…</span>;
    if (s === "valid") {
      const who = tokenStatus?.email || tokenStatus?.handle;
      return <span style={{ ...base, background: "rgba(74,222,128,.14)", color: "#3fbf6f" }}>● Token valid{who ? ` (${who})` : ""}</span>;
    }
    if (s === "invalid")
      return (
        <span style={{ ...base, background: "rgba(248,113,113,.14)", color: "#f87171", flexWrap: "wrap" }}>
          <AlertTriangle size={11} /> Token invalid or expired — generate a new one
          <a href="https://www.figma.com/settings" target="_blank" rel="noreferrer" style={{ color: "#f87171", textDecoration: "underline" }}>
            Figma → Settings → Security <ExternalLink size={9} />
          </a>
        </span>
      );
    if (s === "ratelimited")
      return <span style={{ ...base, background: "rgba(229,183,105,.16)", color: "#e5b769" }}><AlertTriangle size={11} /> Figma rate-limited — can't verify now, try shortly</span>;
    if (s === "unreachable")
      return <span style={{ ...base, background: "rgba(229,183,105,.16)", color: "#e5b769" }}><AlertTriangle size={11} /> Couldn't reach Figma to verify</span>;
    return <span style={{ ...base, background: "var(--color-surface-200)", color: "var(--color-text-muted)" }}>No token saved</span>;
  }

  return (
    <div style={modalOverlay} onClick={onClose}>
      <div
        style={{ ...modalCard, width: upload && bundle?.screens?.length ? 880 : 500, maxWidth: "94vw", transition: "width .15s" }}
        onClick={(e) => e.stopPropagation()}
        className="no-drag"
      >
        <div style={modalHeader}>
          <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
            <FigmaIcon size={18} color="var(--color-brand-500)" />
            <div style={{ fontSize: 15, fontWeight: 700, color: "var(--color-text-primary)" }}>FimaOP</div>
          </div>
          <button onClick={onClose} style={iconBtn} title="Close">
            <X size={18} />
          </button>
        </div>

        <div style={modalBody}>
          <div style={{ fontSize: 12, color: "var(--color-text-muted)", marginBottom: 14, lineHeight: 1.5 }}>
            Turn a Figma design into a real, runnable project. Use a Figma link (API), or upload a
            <b> .fig</b> / plugin <b>.fimaop.json</b> export — the upload path needs no token and makes zero API calls.
          </div>

          <div style={sectionLabel}>Source</div>
          <div style={{ display: "flex", gap: 6, marginBottom: 16 }}>
            <button onClick={() => pickSource("upload")} style={upload ? segActive : segInactive}>
              Upload .fig / export
            </button>
            <button onClick={() => pickSource("link")} style={!upload ? segActive : segInactive}>
              Figma link (API)
            </button>
          </div>

          {upload ? (
            <>
              <div style={sectionLabel}>Export file</div>
              <label style={{ ...dropZoneImport, cursor: "pointer", marginBottom: 8 }}>
                <input
                  type="file"
                  accept=".fig,.fimaop.json,application/json"
                  style={{ display: "none" }}
                  onChange={(e) => { const f = e.target.files?.[0]; if (f) handleBundleFile(f); e.target.value = ""; }}
                />
                {decoding ? (
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12.5, color: "var(--color-text-secondary)" }}>
                    <Loader2 size={14} className="fima-spin" /> Decoding {bundleName}…
                  </span>
                ) : bundle ? (
                  <span style={{ fontSize: 12.5, color: "var(--color-text-primary)" }}>
                    ✓ {bundleName} · {(bundle.screens?.length || bundle.frames?.length || 0)} screen(s), {Object.keys(bundle.images || {}).length} image(s)
                  </span>
                ) : (
                  <>
                    <FileUp size={22} />
                    <div style={{ fontSize: 12.5, marginTop: 4 }}>Drop or choose a <b>.fig</b> or <b>.fimaop.json</b></div>
                    <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 2 }}>No token, no Figma API, works offline</div>
                  </>
                )}
              </label>

              {bundle?.screens && (
                <div style={{ marginBottom: 14 }}>
                  <div style={sectionLabel}>
                    Screens at {bundle.sizeLabel} — preview, then pick which to build
                  </div>
                  <FimaScreenGallery
                    screens={bundle.screens}
                    selected={selected}
                    onToggle={(i) => setSelected((prev) => { const c = [...prev]; c[i] = !c[i]; return c; })}
                    onSetAll={(val) => setSelected(bundle.screens.map(() => val))}
                  />
                  {bundle.vectorTotal > 0 && (
                    <div style={{ fontSize: 11, color: "var(--color-accent, #c47f17)", marginTop: 6, lineHeight: 1.5 }}>
                      This .fig uses {bundle.vectorTotal} vector icon(s). Figma stores their geometry as a binary blob,
                      so the raw .fig draws them as <b>placeholders</b>. For exact icons, run the <b>FimaOP Export plugin</b>
                      {" "}and upload its <b>.fimaop.json</b> — it rasterizes each vector to a real image.
                    </div>
                  )}
                </div>
              )}

              <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 18, lineHeight: 1.5 }}>
                <b>.fig</b> = on-device SVG reconstruction (close, no plugin). For a preview that's
                {" "}<b>pixel-identical to Figma web</b>, run the <b>FimaOP Export plugin</b> and upload its
                {" "}<b>.fimaop.json</b> — it carries Figma's own render of each screen. Either way the export is editable.
              </div>
            </>
          ) : (
            <>
              <div style={sectionLabel}>Figma frame link</div>
              <input
                autoFocus
                value={figmaUrl}
                onChange={(e) => setFigmaUrl(e.target.value)}
                placeholder="https://www.figma.com/design/…?node-id=1-2"
                style={{ ...input, width: "100%", marginBottom: 6 }}
              />
              {trimmedUrl && !urlValid && (
                <div style={{ fontSize: 11.5, color: "var(--color-danger, #f87171)", marginBottom: 10 }}>
                  That doesn't look like a Figma file/design link. Use the frame URL (figma.com/design/… or /file/…).
                </div>
              )}
              <div style={{ height: trimmedUrl && !urlValid ? 6 : 10 }} />

              <div style={sectionLabel}>Figma token</div>
              <div style={{ marginBottom: 8 }}>{tokenChip()}</div>
              <div style={{ display: "flex", gap: 6, marginBottom: 18 }}>
                <input
                  type="password"
                  value={tokenInput}
                  onChange={(e) => setTokenInput(e.target.value)}
                  placeholder={last4 ? `Saved ••••${last4} — paste a new token to replace` : "Paste your Figma personal access token"}
                  style={{ ...input, flex: 1 }}
                />
                <button
                  onClick={saveToken}
                  disabled={!tokenInput.trim() || savingTok}
                  style={{ ...segActive, opacity: !tokenInput.trim() || savingTok ? 0.5 : 1 }}
                >
                  {savingTok ? <Loader2 size={13} className="fima-spin" /> : last4 ? "Update" : "Save"}
                </button>
                {last4 && (
                  <button onClick={removeToken} disabled={savingTok} style={segInactive}>
                    Remove
                  </button>
                )}
              </div>
            </>
          )}

          <div style={sectionLabel}>Platform</div>
          <div style={{ display: "flex", gap: 6, marginBottom: 16 }}>
            <button onClick={() => pickPlatform("web")} style={platform === "web" ? segActive : segInactive}>
              <Monitor size={13} style={{ marginRight: 5, verticalAlign: "-2px" }} />
              Web
            </button>
            <button onClick={() => pickPlatform("mobile")} style={platform === "mobile" ? segActive : segInactive}>
              <Smartphone size={13} style={{ marginRight: 5, verticalAlign: "-2px" }} />
              Mobile
            </button>
          </div>

          {!upload && (
            <>
              <div style={sectionLabel}>Mode</div>
              <div style={{ display: "flex", gap: 6, marginBottom: 6 }}>
                <button onClick={() => toggleFaithful(false)} style={!faithful ? segActive : segInactive}>
                  AI build
                </button>
                <button onClick={() => toggleFaithful(true)} style={faithful ? segActive : segInactive}>
                  Faithful (exact)
                </button>
              </div>
              <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 16, lineHeight: 1.5 }}>
                {faithful
                  ? "Pixel-accurate, absolute layout, not responsive. Direct Figma -> code transcription (no AI interpretation, no diff loop)."
                  : "AI infers the architecture, builds a clean feature-based project, and verifies fidelity."}
              </div>
            </>
          )}

          <div style={sectionLabel}>Framework</div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 8 }}>
            {frameworks.map((f) => (
              <button key={f.id} onClick={() => setTarget(f.id)} style={target === f.id ? segActive : segInactive}>
                {f.label}
              </button>
            ))}
          </div>
          <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 16, lineHeight: 1.5 }}>
            {useFaithful
              ? "Exact transcription of the frame's nodes (positions, styles, real images, gradients, SVGs) into absolute-positioned code."
              : native
                ? "Mobile needs a native simulator to verify. Without one wired up, the project is built but screens are reported 'unverified' (HTML rendering is invalid for native), never a fake score."
                : "Verified by headless render + a true pixel diff against the Figma frame."}
          </div>

          {!upload && rateLimit?.limited && (
            <div style={{ background: "rgba(229,183,105,.14)", color: "#e5b769", fontSize: 11.5, padding: "8px 10px", borderRadius: 8, marginBottom: 10, lineHeight: 1.5 }}>
              Figma rate limit hit{rateLimit.tier ? ` (${rateLimit.tier} plan)` : ""} — locked until {rateLimit.until}.
              Use the <b>Upload .fig / export</b> source to keep working with no API calls.
            </div>
          )}

          {!upload && (
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 12, cursor: "pointer" }}>
              <input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} />
              Refresh from Figma (uses your monthly quota; off = reuse cached data, 0 API calls)
            </label>
          )}

          {!upload && !useFaithful && !native && (
            <label
              style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 12, cursor: "pointer" }}
              title="Stricter verification: tighter pixel-diff threshold, a higher convergence bar (96/100), and a few more repair passes. Slower, and it can't beat the ~95-99 cross-rasterizer ceiling, but it pushes the build closer."
            >
              <input type="checkbox" checked={pixelPerfect} onChange={(e) => setPixelPerfect(e.target.checked)} />
              Pixel-perfect mode (stricter verify, slower)
            </label>
          )}

          {!upload && !useFaithful && (
            <label
              style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 12, cursor: "pointer" }}
              title="Fold real design tokens (get_variable_defs) and code-connected components (get_code_connect_map) from the Figma MCP into the build, so the code uses your real tokens/components instead of re-derived values. Improves code quality, not pixel accuracy. Needs a one-time `claude mcp login figma` and a paid Figma Dev/Full seat; falls back silently to the REST tokens if unavailable."
            >
              <input type="checkbox" checked={figmaMcp} onChange={(e) => setFigmaMcp(e.target.checked)} />
              Enrich with Figma MCP (design tokens + components)
            </label>
          )}

          {error && <div style={{ color: "var(--color-danger, #f87171)", fontSize: 12.5, marginBottom: 12 }}>{error}</div>}

          <button
            onClick={run}
            disabled={!canBuild}
            className="no-drag"
            title={upload ? (!bundle ? "Upload a .fig or .fimaop.json first" : "") : (!tokenOk ? "Add a valid Figma token first" : !urlValid ? "Enter a valid Figma frame link" : "")}
            style={{ ...btnPrimary, width: "100%", justifyContent: "center", opacity: canBuild ? 1 : 0.5 }}
          >
            {busy ? <Loader2 size={15} className="fima-spin" /> : <FigmaIcon size={15} />}
            {busy ? "Starting FimaOP…" : upload ? "Transcribe upload" : useFaithful ? "Transcribe exactly" : "Build project"}
          </button>
        </div>
      </div>
    </div>
  );
}

function ImportModal({ onClose, onImported }) {
  const [tab, setTab] = useState("html");
  const [mode, setMode] = useState("faithful"); // faithful (preserve) | redesign
  const [html, setHtml] = useState("");
  const [url, setUrl] = useState("");
  const [zipFile, setZipFile] = useState(null);
  const [figmaRef, setFigmaRef] = useState("");
  const [figmaNode, setFigmaNode] = useState("");
  const [figmaToken, setFigmaToken] = useState("");
  const [figmaConnected, setFigmaConnected] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const fileRef = useRef(null);
  const zipRef = useRef(null);

  useEffect(() => {
    fimaFigmaStatus().then((s) => setFigmaConnected(s.connected)).catch(() => setFigmaConnected(false));
  }, []);

  async function saveFigmaToken() {
    if (!figmaToken.trim()) return;
    try {
      const s = await fimaSetFigmaToken(figmaToken.trim());
      setFigmaConnected(s.connected);
      setFigmaToken("");
    } catch (e) {
      setError(e?.response?.data?.detail || "Couldn't save the token");
    }
  }

  async function readFile(file) {
    if (!file) return;
    try {
      setHtml(await file.text());
    } catch {
      setError("Couldn't read that file");
    }
  }

  function buildSource() {
    if (tab === "html") {
      if (!html.trim()) return { err: "Paste or upload some HTML first." };
      return { source: { kind: "html", mode, html }, title: "Imported HTML" };
    }
    if (tab === "url") {
      if (!/^https?:\/\//i.test(url.trim())) return { err: "Enter a full URL (https://…)." };
      let host = url;
      try {
        host = new URL(url).hostname.replace(/^www\./, "");
      } catch {
        /* keep raw */
      }
      return { source: { kind: "url", mode, url: url.trim() }, title: host };
    }
    // figma (always reinterpreted - there's no runtime to preserve)
    if (!figmaConnected) return { err: "Add and save your Figma token first." };
    if (!figmaRef.trim()) return { err: "Paste the Figma file key or frame URL." };
    return {
      source: { kind: "figma", mode: "redesign", figma_file_key: figmaRef.trim(), figma_node_id: figmaNode.trim() },
      title: "Imported Figma",
    };
  }

  async function run() {
    // ZIP is a multipart upload, not a JSON source.
    if (tab === "zip") {
      if (!zipFile) {
        setError("Choose a .zip file first.");
        return;
      }
      setBusy(true);
      setError("");
      try {
        const created = await fimaCreateRun({ title: zipFile.name.replace(/\.zip$/i, "") || "Imported ZIP" });
        await fimaImportZip(created.id, zipFile, mode);
        onImported(created.id);
      } catch (e) {
        setError(e?.response?.data?.detail || e?.message || "Import failed");
        setBusy(false);
      }
      return;
    }
    const { source, title, err } = buildSource();
    if (err) {
      setError(err);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const created = await fimaCreateRun({ title });
      await fimaImport(created.id, source);
      onImported(created.id);
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Import failed");
      setBusy(false);
    }
  }

  return (
    <div style={modalOverlay} onClick={onClose}>
      <div style={modalCard} onClick={(e) => e.stopPropagation()} className="no-drag">
        <div style={modalHeader}>
          <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
            <DownloadCloud size={18} color="var(--color-brand-500)" />
            <div style={{ fontSize: 15, fontWeight: 700, color: "var(--color-text-primary)" }}>Import a design</div>
          </div>
          <button onClick={onClose} style={iconBtn} title="Close">
            <X size={18} />
          </button>
        </div>

        <div style={modalBody}>
          <div style={{ display: "flex", gap: 6, marginBottom: 12 }}>
            {IMPORT_TABS.map((t) => {
              const Icon = t.icon;
              return (
                <button key={t.id} onClick={() => setTab(t.id)} style={tab === t.id ? segActive : segInactive}>
                  <Icon size={13} style={{ marginRight: 5, verticalAlign: "-2px" }} />
                  {t.label}
                </button>
              );
            })}
          </div>

          {/* Faithful (preserve) vs Redesign (reinterpret). Figma always reinterprets. */}
          {tab !== "figma" && (
            <div style={{ marginBottom: 14 }}>
              <div style={{ display: "flex", gap: 6 }}>
                <button onClick={() => setMode("faithful")} style={mode === "faithful" ? segActive : segInactive}>
                  Faithful copy
                </button>
                <button onClick={() => setMode("redesign")} style={mode === "redesign" ? segActive : segInactive}>
                  Redesign
                </button>
              </div>
              <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 6, lineHeight: 1.5 }}>
                {mode === "faithful"
                  ? "Preserves the real page exactly - its content, every page/state, and its JavaScript (counters, carousels, tabs, forms) all kept working. No regeneration."
                  : "Reinterprets the design into a clean, tokenized FIMA rebuild (approximate; content may be redrawn). Use when you want to restyle, not copy."}
              </div>
            </div>
          )}

          {tab === "html" && (
            <>
              <textarea
                value={html}
                onChange={(e) => setHtml(e.target.value)}
                placeholder="Paste your HTML/CSS here…"
                rows={9}
                style={{ ...input, width: "100%", resize: "vertical", fontFamily: "var(--font-mono, monospace)", fontSize: 12 }}
              />
              <div style={{ marginTop: 8 }}>
                <button onClick={() => fileRef.current?.click()} style={btnGhost}>
                  <FileUp size={14} /> Upload .html file
                </button>
                <input
                  ref={fileRef}
                  type="file"
                  accept=".html,.htm,.txt"
                  style={{ display: "none" }}
                  onChange={(e) => {
                    readFile(e.target.files?.[0]);
                    e.target.value = "";
                  }}
                />
              </div>
            </>
          )}

          {tab === "url" && (
            <>
              <div style={sectionLabel}>Page URL</div>
              <input
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://example.com"
                style={{ ...input, width: "100%" }}
              />
              <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", marginTop: 6, lineHeight: 1.5 }}>
                FIMA loads the page in a headless browser, screenshots the rendered result, and rebuilds it as a clean,
                tokenized design.
              </div>
            </>
          )}

          {tab === "zip" && (
            <>
              <div
                onClick={() => zipRef.current?.click()}
                style={{ ...dropZoneImport, cursor: "pointer" }}
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault();
                  const f = e.dataTransfer.files?.[0];
                  if (f && /\.zip$/i.test(f.name)) setZipFile(f);
                }}
              >
                <FileArchive size={22} color="var(--color-text-muted)" />
                <div style={{ fontSize: 13, color: "var(--color-text-secondary)", marginTop: 8 }}>
                  {zipFile ? zipFile.name : "Drop a .zip here, or click to choose"}
                </div>
                {zipFile && (
                  <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 3 }}>
                    {(zipFile.size / 1024 / 1024).toFixed(1)} MB
                  </div>
                )}
              </div>
              <input
                ref={zipRef}
                type="file"
                accept=".zip,application/zip"
                style={{ display: "none" }}
                onChange={(e) => {
                  setZipFile(e.target.files?.[0] || null);
                  e.target.value = "";
                }}
              />
              <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 8, lineHeight: 1.5 }}>
                FIMA unpacks it safely (zip-slip / zip-bomb guarded, nothing is executed), detects whether it's a static
                site, a frontend project, or a design/asset bundle, and rebuilds it as a clean FIMA design. Unsafe or
                unneeded files are dropped and reported.
              </div>
            </>
          )}

          {tab === "figma" && (
            <>
              <div style={ghRow}>
                <ImageIcon size={15} color="var(--color-text-secondary)" />
                {figmaConnected == null ? (
                  <span style={{ fontSize: 12.5, color: "var(--color-text-muted)" }}>Checking Figma…</span>
                ) : figmaConnected ? (
                  <span style={{ fontSize: 12.5, color: "var(--color-text-secondary)" }}>Figma token saved</span>
                ) : (
                  <span style={{ fontSize: 12.5, color: "var(--color-text-muted)" }}>No Figma token yet</span>
                )}
              </div>
              {!figmaConnected && (
                <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
                  <input
                    value={figmaToken}
                    onChange={(e) => setFigmaToken(e.target.value)}
                    placeholder="Figma personal access token"
                    type="password"
                    style={{ ...input, flex: 1 }}
                  />
                  <button onClick={saveFigmaToken} disabled={!figmaToken.trim()} style={{ ...btnPrimary, opacity: figmaToken.trim() ? 1 : 0.5 }}>
                    Save
                  </button>
                </div>
              )}
              <div style={sectionLabel}>File key or frame URL</div>
              <input
                value={figmaRef}
                onChange={(e) => setFigmaRef(e.target.value)}
                placeholder="https://figma.com/design/KEY/…?node-id=1-2  (or the file key)"
                style={{ ...input, width: "100%", marginBottom: 8 }}
              />
              <div style={sectionLabel}>Node id (frame to import)</div>
              <input
                value={figmaNode}
                onChange={(e) => setFigmaNode(e.target.value)}
                placeholder="1:2  (optional if the URL already has node-id)"
                style={{ ...input, width: "100%" }}
              />
              <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 8, lineHeight: 1.5 }}>
                Uses the Figma REST API (read-only). For highest fidelity, the Figma Dev Mode MCP path is planned but needs a
                paid Dev seat and the local Figma MCP server.
              </div>
            </>
          )}

          {error && <div style={{ color: "var(--color-danger, #f87171)", fontSize: 12.5, marginTop: 10 }}>{error}</div>}

          <button onClick={run} disabled={busy} style={{ ...btnPrimary, marginTop: 14, opacity: busy ? 0.6 : 1 }}>
            {busy ? <Loader2 size={14} className="fima-spin" /> : <DownloadCloud size={14} />}
            Import design
          </button>
          <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 6, lineHeight: 1.5 }}>
            FIMA rebuilds the source into a clean, chat-editable design. From there, refine it or Export it like any FIMA project.
          </div>
        </div>
      </div>
    </div>
  );
}

// ============================ EXPORT (real projects + GitHub) ============================ //

const PROJECT_STATUS = {
  pending: { label: "Queued", color: "var(--color-text-muted)" },
  generating: { label: "Generating", color: "var(--color-brand-500)" },
  pushing: { label: "Pushing", color: "var(--color-brand-500)" },
  ready: { label: "Ready", color: "#34d399" },
  error: { label: "Error", color: "var(--color-danger, #f87171)" },
};

// Android-Studio-style "Run config": pick a stack, then either download a real
// pixel-perfect project, or (Live) build & launch it on the iOS Simulator.
function RunConfigModal({ live, onClose, onRunning, onStopped }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const [logs, setLogs] = useState([]);
  const [simRunning, setSimRunning] = useState(false);
  const logRef = useRef(null);
  const api = typeof window !== "undefined" ? window.electronAPI : null;
  const canSim = !!(api && api.fimaopRunIOS);

  useEffect(() => {
    if (!api || !api.onFimaopLog) return undefined;
    return api.onFimaopLog((m) => setLogs((L) => [...L.slice(-500), m]));
  }, []);
  useEffect(() => { if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight; }, [logs]);

  async function genFiles() {
    const { getFigSource, getFigName } = await import("../lib/figStore.js");
    const ab = getFigSource();
    if (!ab) throw new Error("No design source. Upload a .fig in FimaOP first — generation reads the original design.");
    const [{ loadDotFig }, { genRNNativeProject }] = await Promise.all([
      import("../lib/figDecode.js"), import("../lib/figToRNNative.js"),
    ]);
    const { doc, screens, designWidth } = loadDotFig(ab);
    if (!screens.length) throw new Error("No screens detected in the design.");
    const appName = ((getFigName() || "Faithful").replace(/\.fig$/i, "").replace(/[^A-Za-z0-9]/g, "")) || "FaithfulApp";
    const { files, screens: out } = genRNNativeProject(doc, screens, { designWidth, appName });
    return { files, appName, count: out.length };
  }

  async function downloadZip() {
    setBusy(true); setError(""); setDone("");
    try {
      const { makeZip } = await import("../lib/zipWriter.js");
      const { files, appName, count } = await genFiles();
      const zip = makeZip(files);
      const blob = new Blob([zip], { type: "application/zip" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a"); a.href = url; a.download = `${appName}-react-native.zip`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
      setDone(`Generated ${count} screen${count === 1 ? "" : "s"} → ${appName}-react-native.zip`);
    } catch (e) { setError(e?.message || String(e)); } finally { setBusy(false); }
  }

  const NEEDS_RESTART = "iOS run isn't active yet — fully quit and restart the FimaOP desktop app (Electron registers native handlers only on a full restart, not on a window reload).";
  const friendly = (e) => (/No handler registered/i.test(e?.message || String(e)) ? NEEDS_RESTART : (e?.message || String(e)));

  async function runOnSimulator() {
    if (!canSim) { setError("Running on the iOS Simulator is only available in the FimaOP desktop app on macOS."); return; }
    setBusy(true); setError(""); setDone(""); setLogs([]);
    try {
      if (api.fimaopPreflight) {
        let pre;
        try { pre = await api.fimaopPreflight(); }
        catch (e) { setError(friendly(e)); setBusy(false); return; }
        if (pre && !pre.ok) { setError(`Missing toolchain: ${pre.missing.join(", ")}. Install Xcode + CocoaPods + Node, then retry.`); setBusy(false); return; }
      }
      const { files, appName, count } = await genFiles();
      setLogs([{ level: "info", line: `Building ${appName} (${count} screen${count === 1 ? "" : "s"}) for the iOS Simulator…` }]);
      const res = await api.fimaopRunIOS({ files, appName });
      if (!res || !res.ok) { setError((res && res.error) || "Failed to start the run."); setBusy(false); return; }
      setSimRunning(true); onRunning && onRunning();
    } catch (e) { setError(friendly(e)); } finally { setBusy(false); }
  }

  async function stopSimulator() {
    try { if (api && api.fimaopStop) await api.fimaopStop(); } catch (e) { /* ignore */ }
    setSimRunning(false); onStopped && onStopped();
    setLogs((L) => [...L, { level: "info", line: "Stopped." }]);
  }

  return (
    <div style={modalOverlay} onClick={onClose}>
      <div style={{ ...modalCard, width: 520, maxWidth: "100%", padding: 20 }} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
          {live ? <Radio size={16} color="#ef4dbf" /> : <Play size={16} color="#3ddc84" fill="#3ddc84" />}
          <h3 style={{ margin: 0, fontSize: 15 }}>{live ? "Live — run on iOS Simulator" : "Run configuration"}</h3>
        </div>
        <div style={{ fontSize: 12.5, color: "var(--color-text-muted)", marginBottom: 16, lineHeight: 1.5 }}>
          Real, pixel-faithful React Native (bare CLI) from the uploaded design.
        </div>

        <div style={sectionLabel}>Stack</div>
        <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
          <button style={segActive}>React Native (CLI)</button>
          <button style={{ ...segInactive, opacity: 0.5, cursor: "not-allowed" }} disabled title="Coming soon">Flutter (soon)</button>
        </div>

        <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", marginBottom: 14, lineHeight: 1.6 }}>
          React Navigation native-stack · real <b>View/Text/Image/Svg/LinearGradient</b> · exact
          colors, padding, margins, radius, shadows · responsive scaling from the design width.
          {live && " Live scaffolds a native project, installs deps + pods, and launches the Simulator (first run takes a few minutes; needs Xcode + CocoaPods)."}
        </div>

        {(live || logs.length > 0) && (
          <div ref={logRef} style={{ height: 180, overflowY: "auto", background: "#0c0d12", color: "#cdd3e0", fontFamily: "ui-monospace,Menlo,monospace", fontSize: 11, lineHeight: 1.45, borderRadius: 8, padding: 10, marginBottom: 12, whiteSpace: "pre-wrap" }}>
            {logs.length === 0 ? <span style={{ color: "#6b7280" }}>Logs will stream here…</span>
              : logs.map((m, i) => <div key={i} style={{ color: m.level === "error" ? "#f87171" : m.level === "done" ? "#3ddc84" : m.level === "info" ? "#7aa2ff" : "#cdd3e0" }}>{m.line}</div>)}
          </div>
        )}

        {error && <div style={{ color: "var(--color-danger, #f87171)", fontSize: 12.5, marginBottom: 12 }}>{error}</div>}
        {done && <div style={{ color: "#3ddc84", fontSize: 12.5, marginBottom: 12 }}>{done}</div>}

        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", alignItems: "center" }}>
          <button onClick={onClose} style={btnGhost}>Close</button>
          <button onClick={downloadZip} disabled={busy} style={{ ...btnGhost, opacity: busy ? 0.6 : 1 }} title="Download a runnable project (.zip)">
            <Download size={14} /> Download .zip
          </button>
          {simRunning ? (
            <button onClick={stopSimulator} style={{ ...btnPrimary, background: "#b42318" }}>
              <Square size={14} fill="currentColor" /> Stop
            </button>
          ) : (
            <button onClick={runOnSimulator} disabled={busy || !canSim} title={canSim ? "Build & launch on the iOS Simulator" : "Desktop app (macOS) only"}
              style={{ ...btnPrimary, background: "#2e7d4f", opacity: (busy || !canSim) ? 0.5 : 1 }}>
              {busy ? <Loader2 size={14} className="fima-spin" /> : <Radio size={14} />}
              {busy ? "Starting…" : "Run on iOS Simulator"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function ExportModal({ runId, sourceOutputId, onClose }) {
  const [formats, setFormats] = useState([]);
  const [gh, setGh] = useState(null);
  const [projects, setProjects] = useState([]);
  const [fmt, setFmt] = useState("html");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [pngMode, setPngMode] = useState("artboard"); // 'artboard' | 'screens'
  const [pngBusy, setPngBusy] = useState(false);
  const pollRef = useRef(null);

  async function downloadPng() {
    setPngBusy(true);
    setError("");
    try {
      await fimaExportPng(runId, pngMode);
    } catch (e) {
      setError(e?.message || "PNG export failed");
    } finally {
      setPngBusy(false);
    }
  }

  const refresh = useCallback(async () => {
    try {
      setProjects(await fimaListProjects(runId));
    } catch {
      /* keep last */
    }
  }, [runId]);

  useEffect(() => {
    fimaListFormats().then(setFormats).catch(() => {});
    fimaGithubStatus().then(setGh).catch(() => {});
    refresh();
  }, [refresh]);

  const anyBusy = projects.some((p) => ["pending", "generating", "pushing"].includes(p.status));
  useEffect(() => {
    if (!anyBusy) {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
      return;
    }
    if (pollRef.current) return;
    pollRef.current = setInterval(refresh, 2000);
    return () => {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [anyBusy, refresh]);

  async function generate() {
    setBusy(true);
    setError("");
    try {
      await fimaExport(runId, fmt, sourceOutputId);
      await refresh();
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Export failed");
    } finally {
      setBusy(false);
    }
  }

  async function push(id) {
    setError("");
    try {
      await fimaPushProject(id);
      await refresh();
    } catch (e) {
      setError(e?.response?.data?.detail || e?.message || "Push failed");
    }
  }

  async function remove(id) {
    try {
      await fimaDeleteProject(id);
      await refresh();
    } catch {
      /* ignore */
    }
  }

  return (
    <div style={modalOverlay} onClick={onClose}>
      <div style={modalCard} onClick={(e) => e.stopPropagation()} className="no-drag">
        <div style={modalHeader}>
          <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
            <Package size={18} color="var(--color-brand-500)" />
            <div style={{ fontSize: 15, fontWeight: 700, color: "var(--color-text-primary)" }}>
              Export project
            </div>
          </div>
          <button onClick={onClose} style={iconBtn} title="Close">
            <X size={18} />
          </button>
        </div>

        <div style={modalBody}>
          {/* GitHub status */}
          <div style={ghRow}>
            <Github size={15} color="var(--color-text-secondary)" />
            {gh == null ? (
              <span style={{ fontSize: 12.5, color: "var(--color-text-muted)" }}>Checking GitHub…</span>
            ) : gh.connected ? (
              <span style={{ fontSize: 12.5, color: "var(--color-text-secondary)" }}>
                Connected as <b>{gh.user}</b> · projects can be pushed to a repo
              </span>
            ) : (
              <span style={{ fontSize: 12.5, color: "var(--color-text-muted)" }}>
                {gh.error || "Not connected"} {gh.gh_available ? "" : "(install the gh CLI)"}
              </span>
            )}
          </div>

          {/* Format picker */}
          <div style={{ ...sectionLabel, marginTop: 4 }}>Format</div>
          <div style={formatGrid}>
            {[{ id: "png", label: "PNG", stack: "Image / screens (.png / .zip)", available: true }, ...formats].map((f) => {
              const active = fmt === f.id;
              const disabled = !f.available;
              return (
                <button
                  key={f.id}
                  onClick={() => !disabled && setFmt(f.id)}
                  disabled={disabled}
                  style={{
                    ...formatCard,
                    ...(active ? formatCardActive : null),
                    opacity: disabled ? 0.5 : 1,
                    cursor: disabled ? "not-allowed" : "pointer",
                  }}
                  title={disabled ? "Needs the html.to.design service" : f.stack}
                >
                  <div style={{ fontSize: 13, fontWeight: 700, color: "var(--color-text-primary)" }}>
                    {f.label}
                    {disabled && <span style={soonBadge}>soon</span>}
                  </div>
                  <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 3, lineHeight: 1.4 }}>
                    {f.stack}
                  </div>
                </button>
              );
            })}
          </div>

          {fmt === "png" ? (
            <>
              <div style={{ display: "flex", gap: 6, marginTop: 12 }}>
                <button
                  onClick={() => setPngMode("artboard")}
                  style={pngMode === "artboard" ? segActive : segInactive}
                >
                  Full artboard
                </button>
                <button
                  onClick={() => setPngMode("screens")}
                  style={pngMode === "screens" ? segActive : segInactive}
                >
                  Per screen (zip)
                </button>
              </div>
              <button
                onClick={downloadPng}
                disabled={pngBusy}
                style={{ ...btnPrimary, marginTop: 12, opacity: pngBusy ? 0.6 : 1 }}
              >
                {pngBusy ? <Loader2 size={14} className="fima-spin" /> : <Download size={14} />}
                Download PNG
              </button>
              <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 6, lineHeight: 1.5 }}>
                {pngMode === "artboard"
                  ? "One full 2x PNG of the whole artboard. Downloads instantly."
                  : "A .zip with one cropped 2x PNG per screen, named from each frame. Downloads instantly."}
              </div>
            </>
          ) : (
            <>
              <button
                onClick={generate}
                disabled={busy || anyBusy}
                style={{ ...btnPrimary, marginTop: 12, opacity: busy || anyBusy ? 0.6 : 1 }}
              >
                {busy ? <Loader2 size={14} className="fima-spin" /> : <Package size={14} />}
                Generate project
              </button>
              <div style={{ fontSize: 11, color: "var(--color-text-muted)", marginTop: 6, lineHeight: 1.5 }}>
                FIMA scaffolds a real, runnable project from this design (Convinea / Opus writes the files).
                Full-stack builds can take several minutes.
              </div>
            </>
          )}

          {error && <div style={{ color: "var(--color-danger, #f87171)", fontSize: 12.5, marginTop: 10 }}>{error}</div>}

          {/* Projects */}
          {projects.length > 0 && (
            <>
              <div style={{ ...sectionLabel, marginTop: 18 }}>Generated</div>
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {projects.map((p) => (
                  <ProjectCard key={p.id} p={p} gh={gh} onPush={() => push(p.id)} onRemove={() => remove(p.id)} />
                ))}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

function ProjectCard({ p, gh, onPush, onRemove }) {
  const meta = PROJECT_STATUS[p.status] || PROJECT_STATUS.pending;
  const s = p.summary || {};
  const busy = ["pending", "generating", "pushing"].includes(p.status);
  const canPush = p.status === "ready" && gh?.connected;
  const pushLabel = p.repo_url ? "Save update (PR)" : "Save to repo";

  return (
    <div style={projectCard}>
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <span style={{ fontSize: 13, fontWeight: 700, color: "var(--color-text-primary)" }}>
          {s.label || p.format}
        </span>
        <span style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11, fontWeight: 600, color: meta.color }}>
          {busy && <Loader2 size={11} className="fima-spin" />}
          {meta.label}
        </span>
        <span style={{ flex: 1 }} />
        {p.status === "ready" && s.local_path && window.electronAPI?.revealPath && (
          <button
            onClick={() => window.electronAPI.revealPath(s.local_path)}
            style={{ ...smallLink, background: "transparent" }}
            title={`Open folder: ${s.local_path}`}
          >
            <FolderOpen size={12} /> Open
          </button>
        )}
        {p.status === "ready" && (
          <a href={fimaProjectDownloadUrl(p.id)} style={smallLink} title="Download .zip">
            <Download size={12} /> Zip
          </a>
        )}
        <button onClick={onRemove} style={{ ...iconBtn, padding: 4 }} title="Delete project">
          <Trash2 size={12} />
        </button>
      </div>

      {p.status === "ready" && <FidelityBadge summary={s} />}

      {p.detail && (
        <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", marginTop: 4, lineHeight: 1.5 }}>{p.detail}</div>
      )}

      {p.status === "ready" && Array.isArray(s.assets?.fonts_substituted) && s.assets.fonts_substituted.length > 0 && (
        <div
          title="These fonts aren't on Google Fonts, so they couldn't be embedded. The render falls back to a system font with different letter metrics, which can shift text slightly and lower the score. Install the font locally (headless Chromium will then use it), or accept the substitution."
          style={{ fontSize: 11, color: "#e5b769", lineHeight: 1.5, marginTop: 6, cursor: "help" }}
        >
          ⚠ Fonts substituted: {s.assets.fonts_substituted.join(", ")}
        </div>
      )}

      {p.status === "ready" && (
        <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 5 }}>
          {s.stack && summaryRow("Stack", s.stack)}
          {s.file_count != null &&
            summaryRow("Files", String(s.file_count) + (s.build_passes > 1 ? ` · ${s.build_passes} build passes` : ""))}
          {s.run_cmd && summaryRow("Run", s.run_cmd, true)}
          {s.docker_cmd && summaryRow("Run (Docker)", s.docker_cmd, true)}
          {Array.isArray(s.local_cmds) && s.local_cmds.length > 0 &&
            summaryRow("Run (local)", s.local_cmds.join("\n"), true)}
          {s.gateway_url && summaryRow("Gateway", s.gateway_url)}
          {s.frontend_url && summaryRow("Site", s.frontend_url)}
          {s.service_map && summaryRow("Services", s.service_map)}
          {s.admin_url && summaryRow("Admin", s.admin_url)}
          {s.admin_login && summaryRow("Admin login", s.admin_login)}
          {s.api_docs_url && summaryRow("API docs", s.api_docs_url)}
          {s.ci && summaryRow("CI/CD", s.ci)}
          {p.repo_url && (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 2 }}>
              <a href={p.repo_url} target="_blank" rel="noreferrer" style={smallLink}>
                <Github size={12} /> Repo <ExternalLink size={10} />
              </a>
              {s.pr_url && (
                <a href={s.pr_url} target="_blank" rel="noreferrer" style={smallLink}>
                  Pull request <ExternalLink size={10} />
                </a>
              )}
              {p.last_commit && (
                <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
                  {p.branch || "main"} · {p.last_commit}
                </span>
              )}
            </div>
          )}

          <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
            <button
              onClick={onPush}
              disabled={!canPush}
              style={{ ...btnGhost, opacity: canPush ? 1 : 0.5 }}
              title={gh?.connected ? "" : "Connect GitHub (gh auth login) to enable"}
            >
              <Github size={13} /> {pushLabel}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

// Honest fidelity badge — the two paths report DIFFERENT, separately-labeled scores,
// never a single "pixel-perfect" number:
//  • faithful (fixed layout): objective pixel diff vs the Figma frame, "at frame width".
//  • responsive build: verified confidence — lower by design, since it adapts across sizes.
// The tooltip is explicit that a true 100 is impossible (two rasterizers).
function FidelityBadge({ summary }) {
  const faithful = !!summary?.faithful;
  const val = faithful ? summary?.fidelity : summary?.confidence;
  if (val == null) return null;
  const color = val >= 95 ? "#34d399" : val >= 85 ? "#fbbf24" : "#f87171";
  const n = summary.fidelity_screens || 0;
  const value = faithful ? `${val}/100` : `${val}%`;
  const label = faithful
    ? `pixel fidelity at frame width${n ? ` · ${n} screen${n === 1 ? "" : "s"}` : ""}`
    : "fidelity · responsive build";
  const tip = faithful
    ? "Objective pixel diff of the FIXED-LAYOUT faithful transcription against the Figma " +
      "frame. A true 100 is impossible: Figma and the browser are different rasterizers, so " +
      "text and anti-aliasing never match byte-for-byte (~95-99 is the realistic ceiling). " +
      "This is the closest path to pixel-perfect, but it does not adapt across screen sizes."
    : "Fidelity of the RESPONSIVE build, verified by rendering each screen and pixel-diffing " +
      "it against the Figma frame. Lower than the fixed-layout path BY DESIGN: responsive code " +
      "reflows across screen sizes, so it can't reproduce one frame pixel-for-pixel.";
  return (
    <div
      title={tip}
      style={{
        display: "inline-flex", alignItems: "center", gap: 8, marginTop: 6, width: "fit-content",
        padding: "4px 10px", borderRadius: 999,
        background: "var(--color-surface-200)", border: "1px solid var(--color-surface-300)", cursor: "help",
      }}
    >
      <span style={{ width: 7, height: 7, borderRadius: "50%", background: color, flexShrink: 0 }} />
      <span style={{ fontSize: 12, fontWeight: 700, color }}>{value}</span>
      <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>{label}</span>
    </div>
  );
}

function summaryRow(label, value, mono = false) {
  return (
    <div style={{ display: "flex", gap: 8, fontSize: 11.5, lineHeight: 1.5 }}>
      <span style={{ flexShrink: 0, minWidth: 64, color: "var(--color-text-muted)", fontWeight: 600 }}>{label}</span>
      <span
        style={{
          color: "var(--color-text-secondary)",
          fontFamily: mono ? "var(--font-mono, monospace)" : "inherit",
          wordBreak: "break-word",
          whiteSpace: "pre-wrap",
        }}
      >
        {value}
      </span>
    </div>
  );
}

// ============================ DESIGN KNOWLEDGE ============================ //
// FIMA's editable playbook, injected into every generation. Edit to "train" it.

function DesignKnowledge() {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [customized, setCustomized] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");

  async function ensureLoaded() {
    if (loaded) return;
    try {
      const d = await fimaGetPlaybook();
      setText(d.playbook);
      setCustomized(d.customized);
      setLoaded(true);
    } catch {
      /* non-critical */
    }
  }

  function toggle() {
    const next = !open;
    setOpen(next);
    if (next) ensureLoaded();
  }

  async function save() {
    setSaving(true);
    setStatusMsg("");
    try {
      const d = await fimaSavePlaybook(text);
      setCustomized(d.customized);
      setStatusMsg("Saved");
      setTimeout(() => setStatusMsg(""), 1500);
    } catch (e) {
      setStatusMsg(e?.response?.data?.detail || "Save failed");
    } finally {
      setSaving(false);
    }
  }

  async function resetPb() {
    setSaving(true);
    try {
      const d = await fimaResetPlaybook();
      setText(d.playbook);
      setCustomized(false);
      setStatusMsg("Reset to default");
      setTimeout(() => setStatusMsg(""), 1500);
    } catch {
      setStatusMsg("Reset failed");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div style={knowledgeCard}>
      <button onClick={toggle} className="no-drag" style={knowledgeHead}>
        <Brain size={16} color="var(--color-brand-500)" />
        <span style={{ fontWeight: 600, fontSize: 13, color: "var(--color-text-primary)" }}>
          Design knowledge
        </span>
        {customized && <span style={pbBadge}>customized</span>}
        <span style={{ flex: 1 }} />
        <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
          {open ? "Hide" : "What FIMA applies to every design"}
        </span>
      </button>
      {open && (
        <div style={{ padding: "0 12px 12px" }}>
          <div style={{ fontSize: 11.5, color: "var(--color-text-muted)", margin: "0 0 8px", lineHeight: 1.5 }}>
            FIMA injects this into every generation. Edit it to train FIMA's taste over time.
          </div>
          {!loaded ? (
            <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>Loading…</div>
          ) : (
            <>
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                rows={16}
                style={{
                  ...input,
                  width: "100%",
                  resize: "vertical",
                  fontFamily: "var(--font-mono, monospace)",
                  fontSize: 12,
                  lineHeight: 1.5,
                }}
              />
              <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 8 }}>
                <button onClick={save} disabled={saving || !text.trim()} style={{ ...btnPrimary, opacity: saving || !text.trim() ? 0.5 : 1 }}>
                  Save
                </button>
                <button onClick={resetPb} disabled={saving} style={btnGhost}>
                  Reset to default
                </button>
                {statusMsg && <span style={{ fontSize: 12, color: "var(--color-text-muted)" }}>{statusMsg}</span>}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// =========================== style tokens =========================== //
const shell = {
  display: "flex",
  height: "100%",
  minHeight: 0,
  overflow: "hidden",
};
const chatPane = {
  width: 430,
  minWidth: 360,
  display: "flex",
  flexDirection: "column",
  minHeight: 0,
  borderRight: "1px solid var(--color-surface-300)",
  background: "var(--color-surface-100)",
};
const chatHeader = {
  display: "flex",
  alignItems: "center",
  gap: 8,
  padding: "12px 14px",
  borderBottom: "1px solid var(--color-surface-300)",
};
const thread = {
  flex: 1,
  minHeight: 0,
  overflowY: "auto",
  padding: "16px 14px",
  display: "flex",
  flexDirection: "column",
  gap: 10,
};
const emptyChat = {
  margin: "auto",
  textAlign: "center",
  display: "flex",
  flexDirection: "column",
  alignItems: "center",
  padding: "20px 10px",
};
const userBubble = {
  maxWidth: "82%",
  background: "var(--color-brand-500)",
  color: "white",
  padding: "9px 12px",
  borderRadius: "14px 14px 4px 14px",
  fontSize: 13,
  lineHeight: 1.5,
  whiteSpace: "pre-wrap",
  wordBreak: "break-word",
};
const assistantAvatar = {
  flexShrink: 0,
  width: 22,
  height: 22,
  borderRadius: "50%",
  background: "var(--color-brand-500)",
  color: "white",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  marginTop: 1,
};
const assistantText = {
  flex: 1,
  fontSize: 13,
  lineHeight: 1.55,
  color: "var(--color-text-primary)",
  whiteSpace: "pre-wrap",
  wordBreak: "break-word",
  paddingTop: 2,
};
const stepRow = {
  border: "1px solid var(--color-surface-300)",
  borderRadius: 10,
  background: "var(--color-surface-200)",
  padding: "8px 10px",
  display: "flex",
  flexDirection: "column",
  gap: 6,
};
const stepText = {
  fontSize: 12.5,
  lineHeight: 1.5,
  color: "var(--color-text-secondary)",
  whiteSpace: "pre-wrap",
  wordBreak: "break-word",
};
const shotThumbBtn = {
  border: "1px solid var(--color-surface-300)",
  borderRadius: 8,
  padding: 0,
  overflow: "hidden",
  cursor: "pointer",
  background: "white",
  alignSelf: "flex-start",
  maxWidth: "100%",
};
const shotThumbImg = {
  display: "block",
  width: "100%",
  maxHeight: 150,
  objectFit: "cover",
  objectPosition: "top",
};
const thinkingRow = {
  display: "flex",
  alignItems: "center",
  gap: 8,
  fontSize: 12.5,
  color: "var(--color-text-muted)",
  padding: "2px 2px",
};
const refStrip = {
  display: "flex",
  gap: 8,
  flexWrap: "wrap",
  padding: "10px 14px 0",
  borderTop: "1px solid var(--color-surface-300)",
};
const refThumb = { position: "relative", width: 64 };
const refThumbImg = {
  width: 64,
  height: 48,
  objectFit: "cover",
  borderRadius: 8,
  display: "block",
  border: "1px solid var(--color-surface-300)",
};
const refFileBox = {
  height: 48,
  display: "flex",
  alignItems: "center",
  gap: 5,
  padding: "0 8px",
  borderRadius: 8,
  background: "var(--color-surface-200)",
  color: "var(--color-text-secondary)",
};
const refFileName = {
  fontSize: 10,
  whiteSpace: "nowrap",
  overflow: "hidden",
  textOverflow: "ellipsis",
};
const composer = {
  padding: 12,
  borderTop: "1px solid var(--color-surface-300)",
};
const composerInput = {
  width: "100%",
  resize: "none",
  border: "1px solid var(--color-surface-300)",
  borderRadius: "var(--radius-md)",
  background: "var(--color-surface-100)",
  color: "var(--color-text-primary)",
  fontSize: 13,
  lineHeight: 1.5,
  padding: "10px 12px",
  outline: "none",
  fontFamily: "var(--font-sans)",
};
const composerBar = {
  display: "flex",
  alignItems: "center",
  gap: 10,
  marginTop: 8,
};
const composerIconBtn = {
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  width: 30,
  height: 30,
  borderRadius: 8,
  border: "1px solid var(--color-surface-300)",
  background: "transparent",
  color: "var(--color-text-secondary)",
  cursor: "pointer",
};
const sendBtn = {
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  width: 34,
  height: 30,
  borderRadius: 8,
  border: "none",
  background: "var(--color-brand-500)",
  color: "white",
  cursor: "pointer",
};
const previewPane = {
  flex: 1,
  minWidth: 0,
  display: "flex",
  flexDirection: "column",
  minHeight: 0,
  background: "var(--color-surface-200)",
};
const previewToolbar = {
  display: "flex",
  alignItems: "center",
  gap: 6,
  padding: "8px 12px",
  borderBottom: "1px solid var(--color-surface-300)",
  background: "var(--color-surface-100)",
  minHeight: 44,
};
const previewStage = {
  flex: 1,
  minHeight: 0,
  overflow: "auto",
  padding: 16,
  display: "flex",
  justifyContent: "center",
  alignItems: "flex-start",
};
const desktopFrame = {
  width: "100%",
  height: "100%",
  borderRadius: 10,
  overflow: "hidden",
  border: "1px solid var(--color-surface-300)",
  background: "white",
  boxShadow: "0 8px 30px rgba(0,0,0,0.18)",
};
const mobileFrame = {
  width: 390,
  height: "100%",
  borderRadius: 18,
  overflow: "hidden",
  border: "8px solid #111",
  background: "white",
  boxShadow: "0 8px 30px rgba(0,0,0,0.3)",
};
const previewEmpty = {
  margin: "auto",
  textAlign: "center",
  color: "var(--color-text-secondary)",
};
const versionTab = {
  padding: "4px 11px",
  borderRadius: 7,
  border: "1px solid var(--color-surface-300)",
  background: "transparent",
  color: "var(--color-text-secondary)",
  fontSize: 12,
  fontWeight: 600,
  cursor: "pointer",
  whiteSpace: "nowrap",
};
const versionTabActive = {
  ...versionTab,
  border: "1px solid var(--color-brand-500)",
  background: "var(--color-brand-500)",
  color: "white",
};
const toolBtn = {
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  width: 30,
  height: 30,
  borderRadius: 7,
  border: "1px solid var(--color-surface-300)",
  background: "transparent",
  color: "var(--color-text-secondary)",
  cursor: "pointer",
};
const knowledgeCard = {
  border: "1px solid var(--color-surface-300)",
  borderRadius: "var(--radius-md)",
  marginBottom: 16,
  overflow: "hidden",
};
const knowledgeHead = {
  display: "flex",
  alignItems: "center",
  gap: 8,
  width: "100%",
  padding: "10px 12px",
  border: "none",
  background: "var(--color-surface-200)",
  cursor: "pointer",
};
const pbBadge = {
  fontSize: 9.5,
  textTransform: "uppercase",
  letterSpacing: 0.4,
  color: "var(--color-brand-500)",
  border: "1px solid var(--color-brand-500)",
  borderRadius: 4,
  padding: "1px 5px",
};
const btnPrimary = {
  display: "flex", alignItems: "center", gap: 6, padding: "7px 12px",
  borderRadius: "var(--radius-md)", border: "none", background: "var(--color-brand-500)",
  color: "white", fontSize: 13, fontWeight: 600, cursor: "pointer",
};
const btnGhost = {
  display: "flex", alignItems: "center", gap: 6, padding: "7px 12px",
  borderRadius: "var(--radius-md)", border: "1px solid var(--color-surface-300)",
  background: "transparent", color: "var(--color-text-secondary)", fontSize: 13, cursor: "pointer",
};
const iconBtn = {
  display: "flex", alignItems: "center", justifyContent: "center", padding: 6,
  borderRadius: "var(--radius-md)", border: "none", background: "transparent",
  color: "var(--color-text-secondary)", cursor: "pointer",
};
const input = {
  padding: "8px 10px", borderRadius: "var(--radius-md)", border: "1px solid var(--color-surface-300)",
  background: "var(--color-surface-100)", color: "var(--color-text-primary)", fontSize: 13,
  outline: "none", fontFamily: "var(--font-sans)",
};
const rowStyle = {
  display: "flex", alignItems: "center", gap: 12, width: "100%", padding: "10px 12px",
  border: "none", borderRadius: "var(--radius-md)", background: "transparent", cursor: "pointer",
  transition: "background 0.12s ease",
};
const enginePill = {
  display: "flex", alignItems: "center", gap: 5, padding: "5px 9px", borderRadius: 6,
  border: "1px solid var(--color-surface-300)", background: "transparent",
  color: "var(--color-text-secondary)", fontSize: 11, fontWeight: 600, cursor: "pointer", whiteSpace: "nowrap",
};
const removeChip = {
  position: "absolute", top: -6, right: -6, width: 18, height: 18, borderRadius: "50%",
  border: "none", background: "var(--color-surface-400, #333)", color: "white",
  display: "flex", alignItems: "center", justifyContent: "center", cursor: "pointer", zIndex: 1,
};
const matchLabel = {
  display: "flex", alignItems: "center", gap: 5, fontSize: 11.5, fontWeight: 400,
  color: "var(--color-text-secondary)", cursor: "pointer",
};
const sectionLabel = {
  fontSize: 10.5, fontWeight: 700, textTransform: "uppercase", letterSpacing: 0.5,
  color: "var(--color-text-muted)", marginBottom: 7,
};
const segActive = {
  padding: "6px 12px", borderRadius: "var(--radius-md)", border: "1px solid var(--color-brand-500)",
  background: "var(--color-brand-500)", color: "white", fontSize: 12.5, fontWeight: 600, cursor: "pointer",
};
const segInactive = {
  padding: "6px 12px", borderRadius: "var(--radius-md)", border: "1px solid var(--color-surface-300)",
  background: "transparent", color: "var(--color-text-secondary)", fontSize: 12.5, cursor: "pointer",
};
const exportBtn = {
  display: "flex", alignItems: "center", gap: 6, padding: "0 12px", height: 30,
  borderRadius: 7, border: "none", background: "var(--color-brand-500)",
  color: "white", fontSize: 12.5, fontWeight: 600, cursor: "pointer",
};
const modalOverlay = {
  position: "fixed", inset: 0, background: "rgba(0,0,0,0.5)", zIndex: 50,
  display: "flex", alignItems: "center", justifyContent: "center", padding: 24,
};
const modalCard = {
  width: 560, maxWidth: "100%", maxHeight: "86vh", display: "flex", flexDirection: "column",
  background: "var(--color-surface-100)", border: "1px solid var(--color-surface-300)",
  borderRadius: 14, overflow: "hidden", boxShadow: "0 20px 60px rgba(0,0,0,0.4)",
};
const modalHeader = {
  display: "flex", alignItems: "center", justifyContent: "space-between",
  padding: "14px 16px", borderBottom: "1px solid var(--color-surface-300)",
};
const modalBody = { padding: 16, overflowY: "auto" };
const ghRow = {
  display: "flex", alignItems: "center", gap: 8, padding: "9px 11px",
  borderRadius: 8, background: "var(--color-surface-200)", marginBottom: 14,
};
const dropZoneImport = {
  display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center",
  padding: "28px 16px", borderRadius: 10, textAlign: "center",
  border: "1px dashed var(--color-surface-300)", background: "var(--color-surface-200)",
};
const formatGrid = { display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 };
const formatCard = {
  textAlign: "left", padding: "10px 12px", borderRadius: 10,
  border: "1px solid var(--color-surface-300)", background: "transparent",
};
const formatCardActive = {
  border: "1px solid var(--color-brand-500)", background: "var(--color-surface-200)",
};
const soonBadge = {
  marginLeft: 6, fontSize: 9, textTransform: "uppercase", letterSpacing: 0.4,
  color: "var(--color-text-muted)", border: "1px solid var(--color-surface-300)",
  borderRadius: 4, padding: "1px 4px", verticalAlign: "middle",
};
const projectCard = {
  border: "1px solid var(--color-surface-300)", borderRadius: 10, padding: "10px 12px",
  background: "var(--color-surface-200)",
};
const smallLink = {
  display: "inline-flex", alignItems: "center", gap: 4, fontSize: 11, fontWeight: 600,
  color: "var(--color-brand-500)", textDecoration: "none", cursor: "pointer",
  border: "1px solid var(--color-surface-300)", borderRadius: 6, padding: "3px 7px",
};
