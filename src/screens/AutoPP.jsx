/**
 * AutoPP — daily client-attracting social-post engine
 * ====================================================
 * Three tabs (in-screen tab bar, mirrors Quirlbot):
 *   1. Dashboard — stat tiles (Leads-screen style), recent posts, and Setup /
 *                  Connections summaries with shortcuts into Settings
 *   2. Compose   — post preview card + Generate (Run now / Dry run / Preview
 *                  week) and the current setup beside it
 *   3. Settings  — section menu like the app's Settings screen: Schedule,
 *                  Content engine (+ API keys), LinkedIn & Facebook, Make &
 *                  Zapier, Post library — one section at a time, paired
 *                  panels side by side
 *
 * Talks to /api/autopp/* via the thin wrappers in api/client.js. Text generation
 * runs server-side through the shared llm_client (cost-tracked, budget-aware).
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  Megaphone,
  LayoutDashboard,
  PenLine,
  Settings as SettingsIcon,
  Play,
  FlaskConical,
  CalendarRange,
  Copy,
  CheckCircle,
  AlertCircle,
  RefreshCw,
  Clock,
  KeyRound,
  Plug,
  Upload,
  Library,
  Webhook,
  Trash2,
  Linkedin,
  Facebook,
  Link2,
  Link2Off,
  ExternalLink,
  ChevronDown,
  ChevronRight,
  Zap,
  Send,
} from "lucide-react";
import {
  getAutoPPStats,
  getAutoPPPosts,
  getAutoPPSettings,
  updateAutoPPSettings,
  testAutoPPWebhook,
  runAutoPPNow,
  previewAutoPPWeek,
  setAutoPPApiKey,
  getAutoPPConnection,
  getAutoPPLibrary,
  uploadAutoPPLibrary,
  getAutoPPConnections,
  saveLinkedInConfig,
  getLinkedInTargets,
  setLinkedInTarget,
  disconnectLinkedIn,
  saveFacebookConfig,
  getFacebookPages,
  setFacebookPage,
  disconnectFacebook,
  autoPPConnectStartUrl,
} from "../api/client.js";
import SegmentedControl from "../components/Segmented.jsx";

const API_BASE = "http://127.0.0.1:8000";

const TABS = [
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
  { id: "compose", label: "Compose", icon: PenLine },
  { id: "settings", label: "Settings", icon: SettingsIcon },
];

const POST_MODES = ["draft", "make", "zapier", "ayrshare", "official"];
const CONTENT_MODES = ["trending", "pillars"];
const GEN_MODES = ["auto", "manual"];
const PROVIDERS = ["ollama", "claude", "gemini"];

// Known cloud models for the dropdowns. Most capable first; the field still
// accepts a custom id the backend can route.
const CLAUDE_MODELS = [
  { id: "claude-opus-4-8", label: "Opus 4.8 — most capable" },
  { id: "claude-sonnet-4-6", label: "Sonnet 4.6 — balanced" },
  { id: "claude-haiku-4-5-20251001", label: "Haiku 4.5 — fast & cheap" },
];
const GEMINI_MODELS = [
  { id: "gemini-2.5-pro", label: "2.5 Pro — most capable" },
  { id: "gemini-2.5-flash", label: "2.5 Flash — balanced" },
  { id: "gemini-2.0-flash", label: "2.0 Flash — fast & cheap" },
];
const MODEL_OPTIONS = { claude: CLAUDE_MODELS, gemini: GEMINI_MODELS };

// --- shared helpers -------------------------------------------------------

function ErrorStrip({ message }) {
  if (!message) return null;
  return (
    <div
      style={{
        marginTop: "12px",
        padding: "12px 14px",
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-200)",
        border: "1px solid var(--color-surface-300)",
        fontSize: "13px",
        color: "var(--color-accent-amber)",
        display: "flex",
        alignItems: "flex-start",
        gap: "8px",
      }}
    >
      <AlertCircle size={18} style={{ flexShrink: 0, marginTop: "1px" }} />
      <span style={{ whiteSpace: "pre-wrap" }}>{message}</span>
    </div>
  );
}

const STATUS_COLORS = {
  sent: "var(--color-accent-green)",
  draft: "var(--color-accent-blue)",
  failed: "var(--color-accent-red)",
  dry_run: "var(--color-text-muted)",
};

function StatusBadge({ status }) {
  const color = STATUS_COLORS[status] || "var(--color-text-muted)";
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "5px",
        padding: "2px 9px",
        borderRadius: "999px",
        fontSize: "11px",
        fontWeight: 600,
        color,
        background: "var(--color-surface-200)",
        border: "1px solid var(--color-surface-300)",
        textTransform: "uppercase",
        letterSpacing: "0.4px",
      }}
    >
      <span
        style={{
          width: 6,
          height: 6,
          borderRadius: "50%",
          background: color,
        }}
      />
      {status || "—"}
    </span>
  );
}

function Toggle({ checked, onChange, disabled }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      style={{
        width: 42,
        height: 24,
        borderRadius: "999px",
        border: "none",
        cursor: disabled ? "default" : "pointer",
        padding: 2,
        background: checked
          ? "var(--color-brand-500)"
          : "var(--color-surface-300)",
        transition: "background 0.15s ease",
        flexShrink: 0,
        opacity: disabled ? 0.6 : 1,
      }}
    >
      <motion.span
        layout
        style={{
          display: "block",
          width: 20,
          height: 20,
          borderRadius: "50%",
          background: "white",
          marginLeft: checked ? 18 : 0,
          boxShadow: "var(--shadow-sm)",
          transition: "margin-left 0.15s ease",
        }}
      />
    </button>
  );
}

function fmtTime(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return String(iso).slice(0, 16).replace("T", " ");
  }
}

// --- layout building blocks (match the rest of the app) ---------------------

// Stat tile in the Leads screen's style: tinted icon square + value + label.
function StatTile({ icon: Icon, color, value, label, children }) {
  return (
    <div className="glass-card" style={{ display: "flex", alignItems: "center", gap: "12px", padding: "14px 16px", minWidth: 0 }}>
      <div
        style={{
          width: 38,
          height: 38,
          borderRadius: "var(--radius-md)",
          background: `color-mix(in srgb, ${color} 14%, transparent)`,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color,
          flexShrink: 0,
        }}
      >
        <Icon size={18} />
      </div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div
          style={{
            fontSize: "20px",
            fontWeight: 700,
            color: "var(--color-text-primary)",
            lineHeight: 1.2,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          {value}
        </div>
        <div style={{ fontSize: "11.5px", color: "var(--color-text-tertiary)" }}>{label}</div>
      </div>
      {children}
    </div>
  );
}

// Card with the Settings-style header (icon + title + actions).
function Panel({ icon: Icon, title, actions, children, style }) {
  return (
    <section className="glass-card" style={{ minWidth: 0, display: "flex", flexDirection: "column", ...style }}>
      <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "14px" }}>
        <Icon size={16} style={{ color: "var(--color-brand-500)", flexShrink: 0 }} />
        <span style={{ flex: 1, fontSize: "14px", fontWeight: 600, color: "var(--color-text-primary)" }}>{title}</span>
        {actions}
      </div>
      <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: "12px" }}>{children}</div>
    </section>
  );
}

// "Label ........ value" line with an optional status dot (ok / warn / off).
const TONE_COLOR = {
  ok: "var(--color-accent-green)",
  warn: "var(--color-accent-amber)",
  off: "var(--color-text-muted)",
};

function SummaryRow({ label, value, tone }) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "10px",
        paddingBottom: "10px",
        borderBottom: "1px solid var(--color-surface-200)",
        fontSize: "12.5px",
      }}
    >
      <span style={{ color: "var(--color-text-tertiary)", width: 92, flexShrink: 0 }}>{label}</span>
      {tone && (
        <span style={{ width: 7, height: 7, borderRadius: "50%", background: TONE_COLOR[tone], flexShrink: 0 }} />
      )}
      <span
        style={{
          flex: 1,
          minWidth: 0,
          color: "var(--color-text-primary)",
          fontWeight: 500,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
        }}
        title={typeof value === "string" ? value : undefined}
      >
        {value}
      </span>
    </div>
  );
}

function EmptyState({ icon: Icon, title, text, spin = false, children }) {
  return (
    <div
      style={{
        flex: 1,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: "8px",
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
          background: "var(--color-surface-200)",
          color: "var(--color-text-tertiary)",
        }}
      >
        <Icon size={20} className={spin ? "animate-spin" : undefined} />
      </div>
      {title && <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--color-text-primary)" }}>{title}</div>}
      {text && (
        <div style={{ fontSize: "12.5px", color: "var(--color-text-tertiary)", maxWidth: 380, lineHeight: 1.5 }}>{text}</div>
      )}
      {children}
    </div>
  );
}

const POST_MODE_INFO = {
  draft: { label: "Draft only", note: "Saved for review — nothing is published" },
  make: { label: "Make.com", note: "Published through your Make webhook" },
  zapier: { label: "Zapier", note: "Published through your Zapier webhook" },
  ayrshare: { label: "Ayrshare", note: "Published through Ayrshare" },
  official: { label: "LinkedIn / Facebook", note: "Published to your connected accounts" },
};

const capitalize = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : "");

// "09:00" → "9:00 AM" in the user's locale.
function fmtClock(hhmm) {
  if (!hhmm) return "";
  const d = new Date(`1970-01-01T${hhmm}:00`);
  return Number.isNaN(d.getTime()) ? hhmm : d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

// --- DASHBOARD tab --------------------------------------------------------

function DashboardTab({ onGoTo }) {
  const [stats, setStats] = useState(null);
  const [posts, setPosts] = useState([]);
  const [settings, setSettings] = useState(null);
  const [connections, setConnections] = useState(null);
  const [library, setLibrary] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [s, p] = await Promise.all([getAutoPPStats(), getAutoPPPosts(20)]);
      setStats(s);
      setPosts(Array.isArray(p.posts) ? p.posts : []);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to load AutoPP data");
    } finally {
      setLoading(false);
    }
    // Setup summaries are extras: a failure here never blocks the dashboard.
    const [st, conn, lib] = await Promise.allSettled([
      getAutoPPSettings(),
      getAutoPPConnections(),
      getAutoPPLibrary(),
    ]);
    if (st.status === "fulfilled") setSettings(st.value);
    if (conn.status === "fulfilled") setConnections(conn.value);
    if (lib.status === "fulfilled") setLibrary(lib.value);
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const toggleEnabled = async (next) => {
    setBusy(true);
    try {
      const updated = await updateAutoPPSettings({ enabled: next });
      setStats((prev) =>
        prev ? { ...prev, enabled: updated.enabled, next_run: updated.enabled ? updated.post_time : null } : prev,
      );
      setSettings(updated);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to update");
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return <EmptyState icon={RefreshCw} spin text="Loading dashboard…" />;
  }

  const enabled = !!stats?.enabled;
  const postTime = settings?.post_time || stats?.next_run;
  const mode = POST_MODE_INFO[settings?.post_mode] || null;
  const li = connections?.linkedin;
  const fb = connections?.facebook;
  const manual = settings?.gen_mode === "manual";

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: "12px" }}>
        <StatTile icon={Megaphone} color="var(--color-brand-500)" value={stats?.today ?? 0} label="Posts today" />
        <StatTile icon={Library} color="var(--color-accent-blue)" value={stats?.total ?? 0} label="Total posts" />
        <StatTile
          icon={Clock}
          color="var(--color-accent-amber)"
          value={enabled ? fmtClock(postTime) || "Scheduled" : "Off"}
          label={enabled ? "Daily auto-post" : "Daily auto-post is off"}
        >
          <Toggle checked={enabled} onChange={toggleEnabled} disabled={busy} />
        </StatTile>
        <StatTile icon={Send} color="var(--color-accent-green)" value={mode?.label || "—"} label="Post mode" />
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1.7fr) minmax(300px, 1fr)", gap: "16px", alignItems: "stretch" }}>
        <Panel
          icon={LayoutDashboard}
          title="Recent posts"
          actions={
            <button type="button" className="icon-btn" onClick={refresh} title="Reload" aria-label="Reload">
              <RefreshCw size={14} />
            </button>
          }
        >
          {posts.length === 0 ? (
            <EmptyState icon={PenLine} title="No posts yet" text="Generate your first post — it shows up here.">
              <button type="button" className="btn btn-primary" style={{ marginTop: "8px" }} onClick={() => onGoTo("compose")}>
                <Play size={14} /> Go to Compose
              </button>
            </EmptyState>
          ) : (
            <div style={{ display: "flex", flexDirection: "column" }}>
              {posts.map((p, i) => (
                <div
                  key={p.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: "12px",
                    padding: "12px 0",
                    borderTop: i ? "1px solid var(--color-surface-200)" : "none",
                  }}
                >
                  <StatusBadge status={p.status} />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div
                      style={{
                        fontSize: "13px",
                        fontWeight: 600,
                        color: "var(--color-text-primary)",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {p.topic || "(untitled post)"}
                    </div>
                    <div
                      style={{
                        fontSize: "12px",
                        color: "var(--color-text-tertiary)",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                        marginTop: "2px",
                      }}
                    >
                      {p.preview || "(no preview)"}
                    </div>
                  </div>
                  <div style={{ textAlign: "right", flexShrink: 0 }}>
                    <div style={{ fontSize: "11.5px", color: "var(--color-text-secondary)" }}>{fmtTime(p.created_at)}</div>
                    {p.mode && (
                      <div style={{ fontSize: "11px", color: "var(--color-text-muted)" }}>
                        via {POST_MODE_INFO[p.mode]?.label || p.mode}
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </Panel>

        <div style={{ display: "flex", flexDirection: "column", gap: "16px", minWidth: 0 }}>
          <Panel
            icon={SettingsIcon}
            title="Setup"
            actions={
              <button type="button" className="btn btn-ghost" style={{ padding: "4px 10px" }} onClick={() => onGoTo("settings")}>
                Edit
              </button>
            }
          >
            <SummaryRow
              label="Auto-post"
              tone={enabled ? "ok" : "off"}
              value={enabled ? `Every day at ${fmtClock(postTime)}` : "Off"}
            />
            <SummaryRow label="Publishing" value={mode?.note || "—"} />
            <SummaryRow
              label="Source"
              value={manual ? "Your post library" : `AI writer · ${capitalize(settings?.content_mode) || "—"} topics`}
            />
            {!manual && (
              <SummaryRow
                label="Writer"
                value={settings?.writer ? `${capitalize(settings.writer.provider)} · ${settings.writer.model || "default"}` : "—"}
              />
            )}
          </Panel>

          <Panel
            icon={Plug}
            title="Connections"
            actions={
              <button type="button" className="btn btn-ghost" style={{ padding: "4px 10px" }} onClick={() => onGoTo("settings")}>
                Manage
              </button>
            }
          >
            <SummaryRow
              label="LinkedIn"
              tone={li?.connected ? "ok" : "off"}
              value={li?.connected ? li.org_name || li.member_name || "Connected" : "Not connected"}
            />
            <SummaryRow
              label="Facebook"
              tone={fb?.connected ? "ok" : "off"}
              value={fb?.connected ? fb.page_name || "Connected" : "Not connected"}
            />
            <SummaryRow
              label="Make.com"
              tone={settings?.make_webhook_set ? "ok" : "off"}
              value={settings?.make_webhook_set ? "Webhook set" : "Not set"}
            />
            <SummaryRow
              label="Zapier"
              tone={settings?.zapier_webhook_set ? "ok" : "off"}
              value={settings?.zapier_webhook_set ? "Webhook set" : "Not set"}
            />
            <SummaryRow
              label="Library"
              tone={library?.remaining ? "ok" : manual ? "warn" : "off"}
              value={library ? `${library.remaining} of ${library.total} posts unused` : "—"}
            />
          </Panel>
        </div>
      </div>

      <ErrorStrip message={error} />
    </div>
  );
}

// --- COMPOSE tab ----------------------------------------------------------

// One generate action: icon, title and what it does, as a full-width tile.
function ActionTile({ icon: Icon, title, text, primary, busy, disabled, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: "12px",
        width: "100%",
        padding: "12px 14px",
        textAlign: "left",
        borderRadius: "var(--radius-md)",
        border: `1px solid ${primary ? "var(--color-brand-500)" : "var(--color-surface-300)"}`,
        background: primary ? "rgba(109, 40, 217, 0.10)" : "var(--color-surface-200)",
        cursor: disabled ? "not-allowed" : "pointer",
        opacity: disabled && !busy ? 0.55 : 1,
        fontFamily: "var(--font-sans)",
        transition: "border-color 0.15s ease, background 0.15s ease",
      }}
    >
      <div
        style={{
          width: 30,
          height: 30,
          borderRadius: "var(--radius-sm)",
          display: "grid",
          placeItems: "center",
          flexShrink: 0,
          background: primary ? "var(--color-brand-500)" : "var(--color-surface-300)",
          color: primary ? "#fff" : "var(--color-text-secondary)",
        }}
      >
        {busy ? <RefreshCw size={15} className="animate-spin" /> : <Icon size={15} />}
      </div>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>{title}</div>
        <div style={{ fontSize: "12px", color: "var(--color-text-tertiary)", marginTop: "2px", lineHeight: 1.45 }}>{text}</div>
      </div>
    </button>
  );
}

function ComposeTab({ onGoTo }) {
  const [loading, setLoading] = useState(false);
  const [mode, setMode] = useState(null); // "run" | "dry" | "preview"
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null); // single post result
  const [samples, setSamples] = useState(null); // preview week list
  const [copied, setCopied] = useState(false);
  const [imgKey, setImgKey] = useState(0); // cache-bust the image after each run
  const [settings, setSettings] = useState(null);

  useEffect(() => {
    getAutoPPSettings().then(setSettings).catch(() => {});
  }, []);

  const runOne = async (dryRun) => {
    setLoading(true);
    setMode(dryRun ? "dry" : "run");
    setError(null);
    setResult(null);
    setSamples(null);
    try {
      const r = await runAutoPPNow(dryRun);
      setResult(r);
      setImgKey((k) => k + 1);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Run failed");
    } finally {
      setLoading(false);
    }
  };

  const runPreview = async () => {
    setLoading(true);
    setMode("preview");
    setError(null);
    setResult(null);
    setSamples(null);
    try {
      const r = await previewAutoPPWeek(7);
      setSamples(Array.isArray(r.posts) ? r.posts : []);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Preview failed");
    } finally {
      setLoading(false);
    }
  };

  const copyBody = async () => {
    if (!result?.body) return;
    try {
      await navigator.clipboard.writeText(result.body);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("Could not copy to clipboard.");
    }
  };

  const busyLabel =
    mode === "dry" ? "Writing a post (dry run)…" : mode === "preview" ? "Writing a week of sample posts…" : "Writing & publishing a post…";
  const modeInfo = POST_MODE_INFO[settings?.post_mode];
  const manual = settings?.gen_mode === "manual";

  let main;
  if (samples) {
    main = (
      <Panel
        icon={CalendarRange}
        title={`Week preview · ${samples.length} sample${samples.length === 1 ? "" : "s"}`}
        style={{ flex: 1 }}
      >
        {samples.length === 0 ? (
          <EmptyState icon={CalendarRange} title="No samples generated" text="Try again, or check the writer in Settings." />
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(300px, 1fr))", gap: "12px" }}>
            {samples.map((s, i) => (
              <div
                key={i}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: "8px",
                  padding: "14px",
                  borderRadius: "var(--radius-md)",
                  background: "var(--color-surface-200)",
                  border: "1px solid var(--color-surface-300)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
                  <span
                    style={{
                      fontSize: "11px",
                      fontWeight: 700,
                      color: "var(--color-brand-300)",
                      background: "rgba(109, 40, 217, 0.15)",
                      border: "1px solid var(--color-brand-700)",
                      padding: "2px 8px",
                      borderRadius: "999px",
                      flexShrink: 0,
                    }}
                  >
                    DAY {i + 1}
                  </span>
                  {s.topic && (
                    <span
                      style={{
                        fontSize: "12px",
                        fontWeight: 600,
                        color: "var(--color-text-secondary)",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {s.topic}
                    </span>
                  )}
                </div>
                <pre
                  style={{
                    margin: 0,
                    fontFamily: "var(--font-sans)",
                    fontSize: "12.5px",
                    lineHeight: 1.55,
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-word",
                    color: "var(--color-text-primary)",
                  }}
                >
                  {s.body}
                </pre>
              </div>
            ))}
          </div>
        )}
      </Panel>
    );
  } else {
    main = (
      <Panel
        icon={PenLine}
        title="Post preview"
        style={{ flex: 1 }}
        actions={
          result && (
            <button type="button" className="btn btn-secondary" onClick={copyBody} disabled={!result.body}>
              {copied ? (
                <>
                  <CheckCircle size={14} /> Copied
                </>
              ) : (
                <>
                  <Copy size={14} /> Copy
                </>
              )}
            </button>
          )
        }
      >
        {loading ? (
          <EmptyState icon={RefreshCw} spin title={busyLabel} text="This usually takes under a minute." />
        ) : result ? (
          <>
            <div style={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
              <StatusBadge status={result.status} />
              {result.topic && (
                <span style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>{result.topic}</span>
              )}
              {result.engine && (
                <span style={{ fontSize: "11px", color: "var(--color-text-muted)", marginLeft: "auto" }}>{result.engine}</span>
              )}
            </div>
            {result.detail && (
              <div style={{ fontSize: "12px", color: "var(--color-text-secondary)" }}>{result.detail}</div>
            )}
            <div style={{ display: "flex", gap: "16px", flexWrap: "wrap", alignItems: "flex-start" }}>
              <pre
                style={{
                  flex: "1 1 360px",
                  margin: 0,
                  padding: "14px 16px",
                  background: "var(--color-surface-200)",
                  border: "1px solid var(--color-surface-300)",
                  borderRadius: "var(--radius-md)",
                  fontFamily: "var(--font-sans)",
                  fontSize: "13.5px",
                  lineHeight: 1.6,
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                  color: "var(--color-text-primary)",
                }}
              >
                {result.body}
              </pre>
              {result.image_path && (
                <img
                  src={`${API_BASE}/api/autopp/image?t=${imgKey}`}
                  alt="Generated post"
                  style={{
                    width: 280,
                    height: 280,
                    objectFit: "cover",
                    borderRadius: "var(--radius-md)",
                    border: "1px solid var(--color-surface-300)",
                    flexShrink: 0,
                  }}
                  onError={(e) => {
                    e.currentTarget.style.display = "none";
                  }}
                />
              )}
            </div>
          </>
        ) : (
          <EmptyState
            icon={PenLine}
            title="No post yet"
            text="Use Dry run to write a post you can review here, or Run now to write and publish one."
          />
        )}
      </Panel>
    );
  }

  return (
    <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) 330px", gap: "16px", alignItems: "stretch" }}>
      <div style={{ display: "flex", flexDirection: "column", gap: "16px", minWidth: 0 }}>
        {main}
        <ErrorStrip message={error} />
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: "16px", minWidth: 0 }}>
        <Panel icon={Zap} title="Generate">
          <ActionTile
            icon={Play}
            primary
            title="Run now"
            text={
              settings?.post_mode === "draft"
                ? "Write a post and save it as a draft to review (Post mode is Draft only)."
                : `Write a post and publish it via ${modeInfo?.label || "your post mode"}.`
            }
            busy={loading && mode === "run"}
            disabled={loading}
            onClick={() => runOne(false)}
          />
          <ActionTile
            icon={FlaskConical}
            title="Dry run"
            text="Write a post to review here. Nothing is published."
            busy={loading && mode === "dry"}
            disabled={loading}
            onClick={() => runOne(true)}
          />
          <ActionTile
            icon={CalendarRange}
            title="Preview week"
            text="Write 7 sample posts to check the mix of topics."
            busy={loading && mode === "preview"}
            disabled={loading}
            onClick={runPreview}
          />
        </Panel>

        <Panel
          icon={SettingsIcon}
          title="Current setup"
          actions={
            <button type="button" className="btn btn-ghost" style={{ padding: "4px 10px" }} onClick={() => onGoTo("settings")}>
              Edit
            </button>
          }
        >
          <SummaryRow label="Publishing" value={modeInfo?.label || "—"} />
          <SummaryRow label="Source" value={manual ? "Your post library" : "AI writer"} />
          {!manual && <SummaryRow label="Topics" value={capitalize(settings?.content_mode) || "—"} />}
          {!manual && (
            <SummaryRow
              label="Writer"
              value={settings?.writer ? `${capitalize(settings.writer.provider)} · ${settings.writer.model || "default"}` : "—"}
            />
          )}
        </Panel>
      </div>
    </div>
  );
}

// --- SETTINGS tab ---------------------------------------------------------

function Field({ label, hint, children }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px", minWidth: 0 }}>
      <label style={{ fontSize: "12px", fontWeight: 500, color: "var(--color-text-secondary)" }}>{label}</label>
      {children}
      {hint && <span style={{ fontSize: "11px", color: "var(--color-text-muted)", lineHeight: 1.45 }}>{hint}</span>}
    </div>
  );
}

const OPTION_LABELS = {
  auto: "Auto (AI)",
  manual: "Manual (library)",
  draft: "Draft",
  make: "Make",
  zapier: "Zapier",
  ayrshare: "Ayrshare",
  official: "Official",
  trending: "Trending",
  pillars: "Pillars",
  ollama: "Ollama",
  claude: "Claude",
  gemini: "Gemini",
};

// The app's shared pill switch, fed the plain option strings used here.
function Segmented({ options, value, onChange }) {
  return (
    <div style={{ display: "flex" }}>
      <SegmentedControl
        options={options.map((v) => ({ value: v, label: OPTION_LABELS[v] || v }))}
        value={value}
        onChange={onChange}
      />
    </div>
  );
}

// --- Make.com / Zapier connect (guided setup + webhook + test) -------------

// Open a URL in the user's SYSTEM browser. Electron denies window.open, so use
// the IPC bridge when present; fall back to window.open elsewhere.
function openExternalUrl(url) {
  if (typeof window !== "undefined" && window.electronAPI?.openExternal) {
    Promise.resolve(window.electronAPI.openExternal(url)).catch(() => {});
    return;
  }
  if (typeof window !== "undefined") window.open(url, "_blank", "noreferrer");
}

// Make and Zapier are wired identically (we POST the same {text, imageUrl, imageBase64} JSON
// to a webhook they mint); only labels, the paste hint, and the cost note differ.
const WEBHOOK_PROVIDERS = {
  make: {
    title: "Make.com",
    Icon: Webhook,
    modeName: "make",
    setKey: "make_webhook_set",
    previewKey: "make_webhook_preview",
    patchKey: "make_webhook_url",
    placeholder: "https://hook.eu1.make.com/xxxxxxxxxxxx",
    hostHint: "hook.*.make.com",
    openUrl: "https://www.make.com/en/login",
    openLabel: "Open Make.com",
    unit: "scenario",
    triggerLabel: "Webhooks → Custom webhook",
    actionLabel: "LinkedIn → Create a Company Update",
    turnOn: "turn the scenario ON",
    cost: { tone: "good", text: "Free plan works. Make includes about 1,000 webhook operations per month at no cost." },
  },
  zapier: {
    title: "Zapier",
    Icon: Zap,
    modeName: "zapier",
    setKey: "zapier_webhook_set",
    previewKey: "zapier_webhook_preview",
    patchKey: "zapier_webhook_url",
    placeholder: "https://hooks.zapier.com/hooks/catch/000000/xxxxxx/",
    hostHint: "hooks.zapier.com",
    openUrl: "https://zapier.com/app/zaps",
    openLabel: "Open Zapier",
    unit: "Zap",
    triggerLabel: "Webhooks by Zapier → Catch Hook",
    actionLabel: "LinkedIn → Create Company Update",
    turnOn: "publish the Zap",
    cost: { tone: "warn", text: "Needs a paid Zapier plan (Professional, from about $20/mo). Webhooks are not on Zapier's Free plan. If you want a free option, use Make.com above." },
  },
};

function WebhookConnectPanel({ provider }) {
  const meta = WEBHOOK_PROVIDERS[provider];
  const Icon = meta.Icon;
  const [info, setInfo] = useState(null); // { set, preview }
  const [url, setUrl] = useState("");
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState(null);
  const [msg, setMsg] = useState(null);

  const refresh = useCallback(async () => {
    try {
      const s = await getAutoPPSettings();
      setInfo({ set: !!s[meta.setKey], preview: s[meta.previewKey] });
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to load webhook");
    }
  }, [meta.setKey, meta.previewKey]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const save = async () => {
    const v = url.trim();
    if (!v) {
      setError("Enter a webhook URL, or use Delete to clear it.");
      return;
    }
    setSaving(true);
    setError(null);
    setMsg(null);
    try {
      await updateAutoPPSettings({ [meta.patchKey]: v });
      setUrl("");
      setMsg(info?.set ? "Webhook replaced." : "Webhook saved.");
      await refresh();
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to save webhook");
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(`Delete the ${meta.title} webhook? AutoPP will stop publishing via ${meta.title} until you set a new one.`)) return;
    setDeleting(true);
    setError(null);
    setMsg(null);
    try {
      await updateAutoPPSettings({ [meta.patchKey]: "" });
      setMsg("Webhook deleted.");
      await refresh();
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to delete webhook");
    } finally {
      setDeleting(false);
    }
  };

  const sendTest = async () => {
    setTesting(true);
    setError(null);
    setMsg(null);
    try {
      const r = await testAutoPPWebhook(provider);
      if (r.status === "sent") {
        setMsg(`Test sent. Open your ${meta.title} run history to confirm it fired and the text/imageUrl fields parsed.`);
      } else {
        setError(r.error || r.detail || "Test failed.");
      }
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Test failed");
    } finally {
      setTesting(false);
    }
  };

  const badgeColor = info?.set ? "var(--color-accent-green)" : "var(--color-text-muted)";
  const badgeText = info?.set ? "Connected" : "Not set";
  const costColor = meta.cost.tone === "warn" ? "var(--color-accent-amber)" : "var(--color-accent-green)";

  const steps = [
    `Click "${meta.openLabel}" and create a new ${meta.unit}.`,
    `Add the trigger "${meta.triggerLabel}", then copy the webhook URL it gives you.`,
    "Paste that URL in the box below and click Save.",
    `Add the action "${meta.actionLabel}", connect your LinkedIn (you authorize once), and pick your Company Page.`,
    "Map the post text to the webhook's text field. For the image, use imageUrl when it's a public link, or the imageBase64 field the app sends for generated hook-card images.",
    `Finally ${meta.turnOn}, then click "Send test" here to confirm posts flow.`,
  ];

  return (
    <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
      <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
        <Icon size={16} style={{ color: "var(--color-brand-500)" }} />
        <span style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>{meta.title}</span>
        <span
          style={{
            marginLeft: "auto",
            display: "inline-flex",
            alignItems: "center",
            gap: "5px",
            padding: "2px 10px",
            borderRadius: "999px",
            fontSize: "11px",
            fontWeight: 600,
            color: badgeColor,
            background: "var(--color-surface-200)",
            border: "1px solid var(--color-surface-300)",
            textTransform: "uppercase",
            letterSpacing: "0.4px",
          }}
        >
          <span style={{ width: 6, height: 6, borderRadius: "50%", background: badgeColor }} />
          {badgeText}
        </span>
      </div>

      <p style={{ fontSize: "12px", color: costColor, margin: 0, lineHeight: 1.6, fontWeight: 500 }}>
        {meta.cost.text}
      </p>

      <ol style={{ margin: 0, paddingLeft: "18px", display: "flex", flexDirection: "column", gap: "5px", fontSize: "12px", color: "var(--color-text-secondary)", lineHeight: 1.5 }}>
        {steps.map((s, i) => (
          <li key={i}>{s}</li>
        ))}
      </ol>

      <div>
        <button type="button" className="btn btn-secondary" onClick={() => openExternalUrl(meta.openUrl)}>
          <ExternalLink size={14} /> {meta.openLabel}
        </button>
      </div>

      <Field
        label={info?.set ? "Replace webhook URL" : "Webhook URL"}
        hint={
          info?.set && info?.preview
            ? `Current: ${info.preview}`
            : `Paste the ${meta.hostHint} URL the trigger gave you.`
        }
      >
        <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
          <input
            className="input"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder={meta.placeholder}
            style={{ flex: 1, minWidth: "260px" }}
          />
          <button type="button" className="btn btn-primary" onClick={save} disabled={saving || deleting}>
            {saving ? "Saving…" : info?.set ? "Replace" : "Save"}
          </button>
          {info?.set && (
            <button type="button" className="btn btn-secondary" onClick={remove} disabled={saving || deleting}>
              <Trash2 size={14} /> {deleting ? "Deleting…" : "Delete"}
            </button>
          )}
        </div>
      </Field>

      {info?.set && (
        <div>
          <button type="button" className="btn btn-secondary" onClick={sendTest} disabled={testing}>
            <Send size={14} /> {testing ? "Sending…" : "Send test"}
          </button>
        </div>
      )}

      {msg && (
        <span style={{ fontSize: "12px", color: "var(--color-accent-green)", display: "inline-flex", gap: "5px", alignItems: "center" }}>
          <CheckCircle size={14} /> {msg}
        </span>
      )}
      <ErrorStrip message={error} />
    </div>
  );
}

// --- Claude API key + connection check ------------------------------------

function ConnectionPanel({ provider, title, placeholder }) {
  const [status, setStatus] = useState(null); // { has_key, connected, detail, model }
  const [keyInput, setKeyInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await getAutoPPConnection(false, provider));
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to read connection status");
    }
  }, [provider]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const saveKey = async () => {
    setSaving(true);
    setError(null);
    try {
      await setAutoPPApiKey(keyInput.trim(), provider);
      setKeyInput("");
      await refresh();
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to save key");
    } finally {
      setSaving(false);
    }
  };

  const testConnection = async () => {
    setTesting(true);
    setError(null);
    try {
      setStatus(await getAutoPPConnection(true, provider)); // live ping
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Connection test failed");
    } finally {
      setTesting(false);
    }
  };

  const connected = !!status?.connected;
  const badgeColor = connected
    ? "var(--color-accent-green)"
    : status?.has_key
      ? "var(--color-accent-amber)"
      : "var(--color-text-muted)";
  const badgeText = connected ? "Connected" : status?.has_key ? "Key set" : "No key";

  return (
    <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
      <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
        <KeyRound size={16} style={{ color: "var(--color-brand-500)" }} />
        <span style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>
          {title}
        </span>
        <span
          style={{
            marginLeft: "auto",
            display: "inline-flex",
            alignItems: "center",
            gap: "5px",
            padding: "2px 10px",
            borderRadius: "999px",
            fontSize: "11px",
            fontWeight: 600,
            color: badgeColor,
            background: "var(--color-surface-200)",
            border: "1px solid var(--color-surface-300)",
            textTransform: "uppercase",
            letterSpacing: "0.4px",
          }}
        >
          <span style={{ width: 6, height: 6, borderRadius: "50%", background: badgeColor }} />
          {badgeText}
        </span>
      </div>

      <Field label="API key" hint="Stored securely in the app database; used app-wide and survives restarts. Leave blank and save to clear (falls back to .env).">
        <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
          <input
            className="input"
            type="password"
            value={keyInput}
            onChange={(e) => setKeyInput(e.target.value)}
            placeholder={status?.has_key ? "•••••••••• (a key is set — type to replace)" : placeholder}
            style={{ flex: 1, minWidth: "260px" }}
          />
          <button type="button" className="btn btn-primary" onClick={saveKey} disabled={saving}>
            {saving ? "Saving…" : "Save key"}
          </button>
        </div>
      </Field>

      <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
        <button type="button" className="btn btn-secondary" onClick={testConnection} disabled={testing || !status?.has_key}>
          <Plug size={14} /> {testing ? "Testing…" : "Test connection"}
        </button>
        {status?.detail && (
          <span
            style={{
              fontSize: "12px",
              color: connected ? "var(--color-accent-green)" : "var(--color-text-secondary)",
              display: "inline-flex",
              alignItems: "center",
              gap: "5px",
            }}
          >
            {connected && <CheckCircle size={14} />}
            {status.detail}
          </span>
        )}
      </div>

      <ErrorStrip message={error} />
    </div>
  );
}

// --- Social connections (LinkedIn + Facebook OAuth login) -----------------
// Powers the "official" post mode: connect an account once and AutoPP publishes
// straight to it. The actual login happens in a popup pointed at the backend's
// /start endpoint (which 302s to the provider's consent screen); when the popup
// closes we re-read status and load the user's targets/pages.

const SOCIAL_META = {
  linkedin: {
    title: "LinkedIn",
    Icon: Linkedin,
    idLabel: "Client ID",
    secretLabel: "Client Secret",
    idPlaceholder: "86xxxxxxxxxxxxxx",
    portal: "LinkedIn Developer Portal",
    portalUrl: "https://www.linkedin.com/developers/apps",
  },
  facebook: {
    title: "Facebook",
    Icon: Facebook,
    idLabel: "App ID",
    secretLabel: "App Secret",
    idPlaceholder: "1234567890123456",
    portal: "Meta for Developers",
    portalUrl: "https://developers.facebook.com/apps",
  },
};

// Current (2026) step-by-step setup, shown inline in the connect wizard. The
// whole point: you can post to your OWN profile / Page for FREE with no app
// review if you follow these exact steps.
const PORTAL_GUIDE = {
  linkedin: {
    steps: [
      'Click "Create app". LinkedIn makes you attach it to a company Page you admin — pick yours, or create a free Page first.',
      'Open the "Products" tab and add "Share on LinkedIn" and "Sign In with LinkedIn using OpenID Connect". Both are self-serve (no review) and let you post to your profile.',
      'Open the "Auth" tab: under "Authorized redirect URLs" paste the Redirect URL below, then copy your Client ID and Primary Client Secret.',
    ],
    orgNote:
      'Posting as a company Page also needs the "Community Management API" product, which LinkedIn reviews (often a few days). Profile posting works immediately.',
  },
  facebook: {
    steps: [
      'Click "Create app" and choose the "Business" type. Name it anything.',
      'Add the "Facebook Login for Business" product. In its Settings, paste the Redirect URL below into "Valid OAuth Redirect URIs".',
      "Open Settings → Basic and copy your App ID and App Secret.",
    ],
    freeNote:
      'Free, no App Review: keep the app in "Development" mode and make sure you are listed under App roles → Roles (you are, as creator). App admins/testers can publish to Pages they manage right away. App Review + Business Verification are only needed to post to other people’s Pages.',
  },
};

// LinkedIn OAuth scope. Company-Page posting needs the two extra org scopes
// (which require the Community Management API product on the app).
const LINKEDIN_BASE_SCOPE = "openid profile email w_member_social";
const LINKEDIN_SCOPE = (withOrg) =>
  withOrg
    ? `${LINKEDIN_BASE_SCOPE} r_organization_admin w_organization_social`
    : LINKEDIN_BASE_SCOPE;

// One collapsible step in the connect wizard, with a done/number badge.
function StepBlock({ step, open, onToggle, children }) {
  return (
    <div style={{ border: "1px solid var(--color-surface-300)", borderRadius: "var(--radius-md)", overflow: "hidden" }}>
      <button
        type="button"
        onClick={onToggle}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          gap: "10px",
          padding: "10px 12px",
          background: "transparent",
          border: "none",
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span
          style={{
            width: 22,
            height: 22,
            borderRadius: "50%",
            display: "inline-flex",
            alignItems: "center",
            justifyContent: "center",
            flexShrink: 0,
            fontSize: "11px",
            fontWeight: 700,
            color: step.done ? "white" : "var(--color-text-secondary)",
            background: step.done ? "var(--color-accent-green)" : "var(--color-surface-300)",
          }}
        >
          {step.done ? <CheckCircle size={14} /> : step.n}
        </span>
        <span style={{ flex: 1, fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>
          {step.title}
        </span>
        {open ? (
          <ChevronDown size={16} style={{ color: "var(--color-text-muted)" }} />
        ) : (
          <ChevronRight size={16} style={{ color: "var(--color-text-muted)" }} />
        )}
      </button>
      {open && (
        <div style={{ padding: "0 14px 14px 44px", display: "flex", flexDirection: "column", gap: "12px" }}>
          {children}
        </div>
      )}
    </div>
  );
}

function openOAuthPopup(provider, onDone, onError) {
  const url = autoPPConnectStartUrl(provider);
  // In Electron the login must run in the user's SYSTEM browser — LinkedIn (and
  // Facebook) refuse embedded webviews. Open it via a dedicated IPC bridge
  // (shell.openExternal in the main process) rather than window.open: window.open
  // is denied here and only reaches the browser IF setWindowOpenHandler happens
  // to intercept it, which is exactly why the button used to do nothing. There's
  // no popup handle to watch, so poll the connection status until it connects.
  if (typeof window !== "undefined" && window.electronAPI) {
    if (typeof window.electronAPI.openExternal === "function") {
      // The IPC handler resolves { ok, error } instead of throwing, so a failed
      // launch would otherwise be a silent 5-min no-op — surface it instead.
      Promise.resolve(window.electronAPI.openExternal(url))
        .then((res) => {
          if (res && res.ok === false && onError) {
            onError(res.error || "Couldn't open the browser to sign in.");
          }
        })
        .catch(() => {
          if (onError) onError("Couldn't open the browser to sign in.");
        });
    } else {
      window.open(url, "_blank"); // older preload: fall back to the intercept path
    }
    let tries = 0;
    const timer = setInterval(async () => {
      tries += 1;
      try {
        const all = await getAutoPPConnections();
        if (all?.[provider]?.connected) {
          clearInterval(timer);
          onDone();
          return;
        }
      } catch {
        /* transient — keep polling */
      }
      if (tries >= 150) {
        clearInterval(timer); // ~5 min safety stop
        onDone();
      }
    }, 2000);
    return;
  }
  // Plain browser (dev in Chrome): a real popup window we can watch for close.
  const w = 620;
  const h = 760;
  const left = window.screenX + Math.max(0, (window.outerWidth - w) / 2);
  const top = window.screenY + Math.max(0, (window.outerHeight - h) / 2);
  const popup = window.open(url, `${provider}_oauth`, `width=${w},height=${h},left=${left},top=${top}`);
  const timer = setInterval(() => {
    if (!popup || popup.closed) {
      clearInterval(timer);
      onDone();
    }
  }, 800);
}

function SocialConnectPanel({ provider }) {
  const meta = SOCIAL_META[provider];
  const Icon = meta.Icon;
  const [conn, setConn] = useState(null); // this provider's status slice
  const [idInput, setIdInput] = useState("");
  const [secretInput, setSecretInput] = useState("");
  const [wantOrg, setWantOrg] = useState(false); // LinkedIn: also request company-Page scopes
  const [openStep, setOpenStep] = useState(null); // which wizard step is expanded (null = auto)
  const [savingCfg, setSavingCfg] = useState(false);
  const [choices, setChoices] = useState([]); // LinkedIn targets OR FB pages
  const [loadingChoices, setLoadingChoices] = useState(false);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState(null);
  const [msg, setMsg] = useState(null);

  const refresh = useCallback(async () => {
    try {
      const all = await getAutoPPConnections();
      setConn(all[provider]);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to load connection");
    }
  }, [provider]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const loadChoices = useCallback(async () => {
    setLoadingChoices(true);
    try {
      if (provider === "linkedin") {
        const { targets } = await getLinkedInTargets();
        setChoices(targets || []);
      } else {
        const { pages } = await getFacebookPages();
        setChoices(pages || []);
      }
    } catch (e) {
      // Non-fatal — the user can still post if a default target is set.
      setChoices([]);
    } finally {
      setLoadingChoices(false);
    }
  }, [provider]);

  useEffect(() => {
    if (conn?.connected) loadChoices();
  }, [conn?.connected, loadChoices]);

  // Reflect the saved LinkedIn scope in the company-Page toggle.
  useEffect(() => {
    if (provider === "linkedin" && typeof conn?.scope === "string") {
      setWantOrg(conn.scope.includes("organization"));
    }
  }, [provider, conn?.scope]);

  const saveConfig = async () => {
    setSavingCfg(true);
    setError(null);
    setMsg(null);
    try {
      const id = idInput.trim();
      const secret = secretInput.trim();
      // Only send fields the user actually typed, so saving (e.g. to change a
      // scope) never blanks an already-stored Client ID / Secret.
      const patch =
        provider === "linkedin"
          ? {
              ...(id ? { client_id: id } : {}),
              ...(secret ? { client_secret: secret } : {}),
              scope: LINKEDIN_SCOPE(wantOrg),
            }
          : {
              ...(id ? { app_id: id } : {}),
              ...(secret ? { app_secret: secret } : {}),
            };
      const fn = provider === "linkedin" ? saveLinkedInConfig : saveFacebookConfig;
      const updated = await fn(patch);
      setConn(updated[provider]);
      setIdInput("");
      setSecretInput("");
      setMsg(connected ? "Saved. Reconnect to apply any scope change." : "Saved — now connect in step 2.");
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to save credentials");
    } finally {
      setSavingCfg(false);
    }
  };

  // LinkedIn company-Page scope, app-managed mode: there's no Step-1 Save button
  // here, so the toggle persists the scope change on its own. The next Reconnect
  // then re-consents with (or without) the org scopes.
  const toggleOrgScope = async (next) => {
    setWantOrg(next);
    setError(null);
    setMsg(null);
    try {
      await saveLinkedInConfig({ scope: LINKEDIN_SCOPE(next) });
      await refresh();
      setMsg(
        next
          ? "Company-Page access requested. Click Reconnect below, then approve the extra permission on LinkedIn."
          : "Company-Page access turned off. Reconnect to apply.",
      );
    } catch (e) {
      setWantOrg(!next); // revert the switch if the save didn't stick
      setError(e.response?.data?.detail || e.message || "Failed to update scope");
    }
  };

  const connect = () => {
    setError(null);
    setMsg(null);
    openOAuthPopup(
      provider,
      async () => {
        await refresh();
      },
      (message) => setError(message),
    );
  };

  const disconnect = async () => {
    if (!window.confirm(`Disconnect ${meta.title}? AutoPP will stop publishing there until you reconnect.`)) return;
    setBusy(true);
    setError(null);
    setMsg(null);
    try {
      const fn = provider === "linkedin" ? disconnectLinkedIn : disconnectFacebook;
      const updated = await fn();
      setConn(updated[provider]);
      setChoices([]);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to disconnect");
    } finally {
      setBusy(false);
    }
  };

  const chooseLinkedIn = async (value) => {
    const t = choices.find((c) => `${c.type}:${c.org_id || ""}` === value);
    if (!t) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await setLinkedInTarget({ type: t.type, org_id: t.org_id, urn: t.urn, name: t.name });
      setConn(updated[provider]);
      setMsg(`Posting as: ${t.name}`);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to set target");
    } finally {
      setBusy(false);
    }
  };

  const chooseFacebookPage = async (pageId) => {
    if (!pageId) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await setFacebookPage(pageId);
      setConn(updated[provider]);
      const p = choices.find((c) => String(c.id) === String(pageId));
      setMsg(`Posting to Page: ${p?.name || pageId}`);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to select Page");
    } finally {
      setBusy(false);
    }
  };

  const copyRedirect = async () => {
    if (!conn?.redirect_uri) return;
    try {
      await navigator.clipboard.writeText(conn.redirect_uri);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard blocked — ignore */
    }
  };

  const connected = !!conn?.connected;
  const configured = !!conn?.configured;
  // When the app itself supplies the LinkedIn credentials (LINKEDIN_CLIENT_ID
  // in .env), connecting is a single login popup — no credential entry. We hide
  // the "set up your app" credential form and show a one-click flow instead.
  const appManaged = !!conn?.app_managed;
  const expiresInDays = conn?.expires_in_days;
  const tokenExpired = !!conn?.token_expired;
  const badgeColor = connected
    ? "var(--color-accent-green)"
    : configured
      ? "var(--color-accent-amber)"
      : "var(--color-text-muted)";
  const badgeText = connected ? "Connected" : configured ? "Not connected" : "Setup needed";

  // The "currently posting as" summary line.
  const liSelected = conn?.target_type === "organization" ? conn?.org_name : conn?.member_name;
  const liSelectedValue =
    conn?.target_type === "organization"
      ? `organization:${choices.find((c) => c.type === "organization" && c.name === conn?.org_name)?.org_id || ""}`
      : "person:";

  // Wizard: step 1 = app credentials saved, 2 = OAuth connected, 3 = target chosen.
  const targetChosen = provider === "linkedin" ? connected : !!conn?.page_id;
  const steps = [
    { n: 1, title: "Set up your app", done: configured },
    { n: 2, title: "Connect your account", done: connected },
    {
      n: 3,
      title: provider === "linkedin" ? "Choose where to post" : "Pick your Page",
      done: connected && targetChosen,
    },
  ];
  const firstIncomplete = (steps.find((s) => !s.done) || steps[2]).n;
  const activeStep = openStep == null ? firstIncomplete : openStep;
  const guide = PORTAL_GUIDE[provider];

  return (
    <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
      {/* Header */}
      <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
        <Icon size={16} style={{ color: "var(--color-brand-500)" }} />
        <span style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>{meta.title}</span>
        <span
          style={{
            marginLeft: "auto",
            display: "inline-flex",
            alignItems: "center",
            gap: "5px",
            padding: "2px 10px",
            borderRadius: "999px",
            fontSize: "11px",
            fontWeight: 600,
            color: badgeColor,
            background: "var(--color-surface-200)",
            border: "1px solid var(--color-surface-300)",
            textTransform: "uppercase",
            letterSpacing: "0.4px",
          }}
        >
          <span style={{ width: 6, height: 6, borderRadius: "50%", background: badgeColor }} />
          {badgeText}
        </span>
      </div>
      <p style={{ fontSize: "12px", color: "var(--color-text-secondary)", margin: 0, lineHeight: 1.6 }}>
        {appManaged ? (
          <>
            Just click <strong>Connect</strong> below — a {meta.title} login window opens,
            you approve, and it’s done. No app setup or credentials needed; this app
            handles that for you.
          </>
        ) : (
          <>
            Connect once and the <strong>official</strong> post mode publishes straight to {meta.title}. It’s free — make a quick app on the{" "}
            <a
              href={meta.portalUrl}
              target="_blank"
              rel="noreferrer"
              style={{ color: "var(--color-brand-500)", display: "inline-flex", alignItems: "center", gap: "3px" }}
            >
              {meta.portal} <ExternalLink size={11} />
            </a>{" "}
            and follow the 3 steps.
          </>
        )}
      </p>

      {/* STEP 1 — set up the app (hidden when the app manages credentials) */}
      {!appManaged && (
      <StepBlock step={steps[0]} open={activeStep === 1} onToggle={() => setOpenStep(activeStep === 1 ? -1 : 1)}>
        <ol
          style={{
            margin: 0,
            paddingLeft: "18px",
            display: "flex",
            flexDirection: "column",
            gap: "6px",
            fontSize: "12px",
            color: "var(--color-text-secondary)",
            lineHeight: 1.5,
          }}
        >
          {guide.steps.map((s, i) => (
            <li key={i}>{s}</li>
          ))}
        </ol>

        {/* Redirect URL — the bit people get wrong, so it’s front and center */}
        <Field label="Redirect URL — paste this into your app, exactly" hint="Character-for-character match required.">
          <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
            <code
              style={{
                flex: 1,
                minWidth: "240px",
                fontSize: "12px",
                padding: "8px 10px",
                borderRadius: "8px",
                background: "var(--color-surface-200)",
                border: "1px solid var(--color-surface-300)",
                color: "var(--color-text-secondary)",
                wordBreak: "break-all",
              }}
            >
              {conn?.redirect_uri || "—"}
            </code>
            <button type="button" className="btn btn-secondary" onClick={copyRedirect}>
              <Copy size={14} /> {copied ? "Copied" : "Copy"}
            </button>
          </div>
        </Field>

        {/* LinkedIn: optional company-Page scope */}
        {provider === "linkedin" && (
          <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
              <Toggle checked={wantOrg} onChange={setWantOrg} />
              <span style={{ fontSize: "12px", color: "var(--color-text-secondary)" }}>Also let me post as a company Page</span>
            </div>
            {wantOrg && (
              <span style={{ fontSize: "11px", color: "var(--color-text-muted)", lineHeight: 1.5 }}>{guide.orgNote}</span>
            )}
          </div>
        )}

        {/* Facebook: the free, no-review path */}
        {provider === "facebook" && (
          <div
            style={{
              fontSize: "11px",
              color: "var(--color-text-secondary)",
              lineHeight: 1.55,
              padding: "10px 12px",
              borderRadius: "8px",
              background: "var(--color-surface-200)",
              border: "1px solid var(--color-surface-300)",
            }}
          >
            {guide.freeNote}
          </div>
        )}

        {/* Credentials */}
        <div style={{ display: "flex", gap: "12px", flexWrap: "wrap", alignItems: "flex-end" }}>
          <Field label={meta.idLabel}>
            <input
              className="input"
              value={idInput}
              onChange={(e) => setIdInput(e.target.value)}
              placeholder={conn?.has_client_id || conn?.has_app_id ? "•••••• (set — type to replace)" : meta.idPlaceholder}
              style={{ minWidth: "200px" }}
            />
          </Field>
          <Field label={meta.secretLabel}>
            <input
              className="input"
              type="password"
              value={secretInput}
              onChange={(e) => setSecretInput(e.target.value)}
              placeholder={configured ? "•••••••••• (set — type to replace)" : "app secret"}
              style={{ minWidth: "200px" }}
            />
          </Field>
          <button type="button" className="btn btn-primary" onClick={saveConfig} disabled={savingCfg}>
            {savingCfg ? "Saving…" : configured ? "Update" : "Save & next"}
          </button>
        </div>
      </StepBlock>
      )}

      {/* STEP 2 — connect */}
      <StepBlock step={steps[1]} open={activeStep === 2} onToggle={() => setOpenStep(activeStep === 2 ? -1 : 2)}>
        {!configured ? (
          <span style={{ fontSize: "12px", color: "var(--color-text-muted)" }}>
            Finish step 1 (save your app credentials) first.
          </span>
        ) : (
          <>
            <span style={{ fontSize: "12px", color: "var(--color-text-secondary)", lineHeight: 1.5 }}>
              {connected
                ? `Connected${conn?.member_name ? ` as ${conn.member_name}` : ""}. Reconnect if you changed scopes or it stopped working.`
                : `Opens ${meta.title} login in your browser. Approve access, then come back here — this panel flips to Connected on its own. You can close the browser tab once it does.`}
            </span>
            {/* App-managed setup note: the #1 silent-failure cause is the app's
                redirect URL not being registered — surface it here since Step 1
                (where it normally lives) is hidden in app-managed mode. */}
            {appManaged && !connected && (
              <span style={{ fontSize: "11px", color: "var(--color-text-muted)", lineHeight: 1.5 }}>
                Not connecting? Make sure this exact redirect URL is on your LinkedIn app’s Auth tab:{" "}
                <code style={{ wordBreak: "break-all", color: "var(--color-text-secondary)" }}>
                  {conn?.redirect_uri || "—"}
                </code>
              </span>
            )}
            {/* LinkedIn tokens last ~60 days and self-serve apps get no silent
                refresh, so nudge a reconnect before/after it dies. */}
            {connected && provider === "linkedin" && (tokenExpired || (expiresInDays != null && expiresInDays <= 14)) && (
              <span
                style={{
                  fontSize: "12px",
                  fontWeight: 600,
                  color: tokenExpired ? "var(--color-accent-red)" : "var(--color-accent-amber)",
                  lineHeight: 1.5,
                }}
              >
                {tokenExpired
                  ? "Your LinkedIn access expired. Click Reconnect to refresh it (one login, no re-setup)."
                  : expiresInDays === 0
                    ? "Heads up: your LinkedIn access expires within a day. Reconnect anytime to refresh it."
                    : `Heads up: your LinkedIn access expires in ${expiresInDays} day${expiresInDays === 1 ? "" : "s"}. Reconnect anytime to refresh it.`}
              </span>
            )}
            {/* LinkedIn company-Page scope. In app-managed mode Step 1 (with its
                copy of this toggle) is hidden, so surface it here — otherwise
                there's no way to opt into posting as a Page. */}
            {provider === "linkedin" && appManaged && (
              <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                  <Toggle checked={wantOrg} onChange={toggleOrgScope} />
                  <span style={{ fontSize: "12px", color: "var(--color-text-secondary)" }}>Also let me post as a company Page</span>
                </div>
                {wantOrg && (
                  <span style={{ fontSize: "11px", color: "var(--color-text-muted)", lineHeight: 1.5 }}>{guide.orgNote}</span>
                )}
              </div>
            )}
            <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
              <button type="button" className="btn btn-primary" onClick={connect} disabled={!configured || busy}>
                <Link2 size={14} /> {connected ? "Reconnect" : "Connect"}
              </button>
              {connected && (
                <button type="button" className="btn btn-secondary" onClick={disconnect} disabled={busy}>
                  <Link2Off size={14} /> Disconnect
                </button>
              )}
            </div>
          </>
        )}
      </StepBlock>

      {/* STEP 3 — choose target / Page */}
      <StepBlock step={steps[2]} open={activeStep === 3} onToggle={() => setOpenStep(activeStep === 3 ? -1 : 3)}>
        {!connected ? (
          <span style={{ fontSize: "12px", color: "var(--color-text-muted)" }}>
            Connect in step 2 first, then choose where posts go.
          </span>
        ) : provider === "linkedin" ? (
          <Field
            label="Post as"
            hint="Your profile, or a company Page you admin (enable the company-Page option in step 1, approved by LinkedIn)."
          >
            <select
              className="input"
              value={liSelectedValue}
              onChange={(e) => chooseLinkedIn(e.target.value)}
              disabled={busy || loadingChoices}
              style={{ minWidth: "260px" }}
            >
              {loadingChoices && <option>Loading…</option>}
              {choices.map((c) => (
                <option key={`${c.type}:${c.org_id || ""}`} value={`${c.type}:${c.org_id || ""}`}>
                  {c.type === "person" ? `${c.name} (profile)` : `${c.name} (company page)`}
                </option>
              ))}
              {!loadingChoices && choices.length === 0 && <option>{liSelected || "Connected"}</option>}
            </select>
            {/* Explain a profile-only list instead of leaving the missing Page a mystery. */}
            {!loadingChoices &&
              !(conn?.scope || "").includes("organization") &&
              !choices.some((c) => c.type === "organization") && (
                <span style={{ display: "block", marginTop: "6px", fontSize: "11px", color: "var(--color-text-muted)", lineHeight: 1.5 }}>
                  Only your profile is available. To post as a company Page, turn on{" "}
                  <strong>“Also let me post as a company Page”</strong> in step 2, click <strong>Reconnect</strong>, and
                  approve the extra permission. (Your LinkedIn app also needs the Community Management API approved.)
                </span>
              )}
          </Field>
        ) : (
          <Field label="Post to Page" hint="Meta only allows publishing to Pages you manage (not personal profiles).">
            <select
              className="input"
              value={conn?.page_id || ""}
              onChange={(e) => chooseFacebookPage(e.target.value)}
              disabled={busy || loadingChoices}
              style={{ minWidth: "260px" }}
            >
              <option value="" disabled>
                {loadingChoices ? "Loading Pages…" : "Choose a Page…"}
              </option>
              {choices.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </Field>
        )}

        {connected && (
          <span style={{ fontSize: "12px", color: "var(--color-text-secondary)" }}>
            {provider === "linkedin"
              ? `Posting target: ${liSelected || "your profile"}.`
              : conn?.page_name
                ? `Posting to Page: ${conn.page_name}.`
                : "Pick a Page above to finish."}
          </span>
        )}
      </StepBlock>

      {msg && (
        <span style={{ fontSize: "12px", color: "var(--color-accent-green)", display: "inline-flex", gap: "5px", alignItems: "center" }}>
          <CheckCircle size={14} /> {msg}
        </span>
      )}
      <ErrorStrip message={error} />
    </div>
  );
}

// --- Manual post library (upload + stats) ---------------------------------

function LibraryPanel() {
  const [lib, setLib] = useState(null); // { total, posted, remaining }
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      setLib(await getAutoPPLibrary());
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to load library");
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const onFile = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow re-uploading the same file
    if (!file) return;
    setBusy(true);
    setMsg(null);
    setError(null);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const posts = Array.isArray(parsed) ? parsed : parsed.posts;
      if (!Array.isArray(posts) || posts.length === 0) {
        throw new Error("JSON must be an array of posts (or { posts: [...] }).");
      }
      const result = await uploadAutoPPLibrary(posts);
      setLib({ total: result.total, posted: result.posted, remaining: result.remaining });
      setMsg(`Added ${result.added} new post${result.added === 1 ? "" : "s"}${result.skipped ? `, skipped ${result.skipped} duplicate/empty` : ""}.`);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Upload failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
      <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
        <Library size={16} style={{ color: "var(--color-brand-500)" }} />
        <span style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>
          Manual post library
        </span>
        <button type="button" className="btn btn-secondary" onClick={refresh} style={{ marginLeft: "auto" }}>
          <RefreshCw size={14} /> Reload
        </button>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: "12px" }}>
        <StatTile icon={Library} color="var(--color-accent-blue)" value={lib?.total ?? 0} label="Posts in library" />
        <StatTile icon={CheckCircle} color="var(--color-brand-500)" value={lib?.posted ?? 0} label="Already posted" />
        <StatTile icon={PenLine} color="var(--color-accent-green)" value={lib?.remaining ?? 0} label="Still unused" />
      </div>

      <Field label="Upload posts (JSON)" hint='An array like the BoltFusion file: [{ "content": "...", "category": "...", "posted": "no" }]. Duplicates are skipped.'>
        <label className="btn btn-primary" style={{ cursor: busy ? "default" : "pointer", opacity: busy ? 0.6 : 1, width: "fit-content" }}>
          <Upload size={14} /> {busy ? "Uploading…" : "Choose JSON file"}
          <input type="file" accept="application/json,.json" onChange={onFile} disabled={busy} style={{ display: "none" }} />
        </label>
      </Field>

      {msg && (
        <span style={{ fontSize: "12px", color: "var(--color-accent-green)", display: "inline-flex", gap: "5px", alignItems: "center" }}>
          <CheckCircle size={14} /> {msg}
        </span>
      )}
      <ErrorStrip message={error} />
    </div>
  );
}

// Sections of the Settings tab, shown one at a time beside a menu (like the
// app's Settings screen) instead of one 4000px column.
const SETTINGS_SECTIONS = [
  {
    group: "Posting",
    items: [
      { id: "schedule", label: "Schedule", icon: Clock },
      { id: "engine", label: "Content engine", icon: KeyRound },
    ],
  },
  {
    group: "Publish to",
    items: [
      { id: "social", label: "LinkedIn & Facebook", icon: Link2 },
      { id: "webhooks", label: "Make & Zapier", icon: Webhook },
    ],
  },
  {
    group: "Content",
    items: [{ id: "library", label: "Post library", icon: Library }],
  },
];

function SettingsTab() {
  const [section, setSection] = useState("schedule");
  const [s, setS] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getAutoPPSettings();
      setS(data);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to load settings");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const patch = (p) => setS((prev) => ({ ...prev, ...p }));
  const patchWriter = (p) => setS((prev) => ({ ...prev, writer: { ...prev.writer, ...p } }));

  const save = async () => {
    if (!s) return;
    setSaving(true);
    setError(null);
    try {
      const updated = await updateAutoPPSettings({
        enabled: s.enabled,
        post_time: s.post_time,
        post_mode: s.post_mode,
        content_mode: s.content_mode,
        gen_mode: s.gen_mode,
        writer: { provider: s.writer?.provider, model: s.writer?.model },
      });
      setS(updated);
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to save settings");
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return <EmptyState icon={RefreshCw} spin text="Loading settings…" />;
  }

  // Load failed (no settings) — show the error + a retry instead of hanging
  // forever on "Loading settings…".
  if (!s) {
    return (
      <div style={{ padding: "24px", textAlign: "center" }}>
        <ErrorStrip message={error || "Could not load AutoPP settings. Is the backend running?"} />
        <button type="button" className="btn btn-secondary" style={{ marginTop: "16px" }} onClick={refresh}>
          <RefreshCw size={14} /> Retry
        </button>
      </div>
    );
  }

  // Schedule + Content engine edit the same settings record; both save it all.
  const saveBar = (
    <div
      style={{
        display: "flex",
        gap: "8px",
        alignItems: "center",
        paddingTop: "14px",
        marginTop: "4px",
        borderTop: "1px solid var(--color-surface-300)",
      }}
    >
      <button type="button" className="btn btn-primary" onClick={save} disabled={saving}>
        {saving ? "Saving…" : "Save settings"}
      </button>
      <button type="button" className="btn btn-secondary" onClick={refresh} disabled={saving}>
        <RefreshCw size={14} /> Reload
      </button>
      {saved && (
        <span style={{ fontSize: "12px", color: "var(--color-accent-green)", display: "inline-flex", gap: "4px", alignItems: "center" }}>
          <CheckCircle size={14} /> Saved
        </span>
      )}
    </div>
  );

  const twoUp = {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fit, minmax(380px, 1fr))",
    gap: "16px",
    alignItems: "start",
  };

  let body;
  if (section === "schedule") {
    body = (
      <Panel icon={Clock} title="Schedule & posting">
        <div className="settings-grid" style={{ gap: "20px 24px" }}>
          <Field label="Daily auto-post" hint="Fires once a day at the post time.">
            <div style={{ display: "flex", alignItems: "center", gap: "10px", minHeight: 36 }}>
              <Toggle checked={!!s.enabled} onChange={(v) => patch({ enabled: v })} />
              <span style={{ fontSize: "13px", color: "var(--color-text-secondary)" }}>
                {s.enabled ? "Enabled" : "Disabled"}
              </span>
            </div>
          </Field>
          <Field label="Daily post time" hint="Local time. The scheduler posts at or after this each day.">
            <input
              type="time"
              className="input"
              value={s.post_time || "09:00"}
              onChange={(e) => patch({ post_time: e.target.value })}
              style={{ maxWidth: "180px" }}
            />
          </Field>
          <Field
            label="Generation source"
            hint="Auto writes a fresh post with the AI writer + live research; Manual serves an unused post from your library."
          >
            <Segmented options={GEN_MODES} value={s.gen_mode} onChange={(v) => patch({ gen_mode: v })} />
          </Field>
          {s.gen_mode !== "manual" && (
            <Field label="Content mode" hint="Trending rides Hacker News topics; Pillars uses your fixed topic list.">
              <Segmented options={CONTENT_MODES} value={s.content_mode} onChange={(v) => patch({ content_mode: v })} />
            </Field>
          )}
          <div style={{ gridColumn: "span 2" }}>
            <Field
              label="Post mode"
              hint="Draft saves a file to review; Make and Zapier publish through a webhook; Official publishes to your connected LinkedIn / Facebook."
            >
              <Segmented options={POST_MODES} value={s.post_mode} onChange={(v) => patch({ post_mode: v })} />
            </Field>
          </div>
        </div>
        {saveBar}
      </Panel>
    );
  } else if (section === "engine") {
    body = (
      <>
        <Panel icon={KeyRound} title="Content writer">
          {s.gen_mode === "manual" && (
            <div style={{ fontSize: "12px", color: "var(--color-accent-amber)" }}>
              Generation source is Manual, so the writer is only used once you switch back to Auto.
            </div>
          )}
          <div className="settings-grid" style={{ gap: "20px 24px" }}>
            <Field label="Provider" hint="Runs as the autopp_writer task in the shared LLM client.">
              <Segmented
                options={PROVIDERS}
                value={s.writer?.provider}
                onChange={(v) => patchWriter({ provider: v })}
              />
            </Field>
            {MODEL_OPTIONS[s.writer?.provider] ? (
              <Field label="Model" hint="Billed per token — spend shows in Settings → AI Usage and respects the monthly budget.">
                <select
                  className="select"
                  value={s.writer?.model || ""}
                  onChange={(e) => patchWriter({ model: e.target.value })}
                >
                  {!MODEL_OPTIONS[s.writer.provider].some((m) => m.id === s.writer?.model) && s.writer?.model && (
                    <option value={s.writer.model}>{s.writer.model} (custom)</option>
                  )}
                  {MODEL_OPTIONS[s.writer.provider].map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </Field>
            ) : (
              <Field label="Model" hint="Your local Ollama model, e.g. qwen2.5:7b.">
                <input
                  className="input"
                  value={s.writer?.model || ""}
                  onChange={(e) => patchWriter({ model: e.target.value })}
                  placeholder="qwen2.5:7b"
                />
              </Field>
            )}
          </div>
          {saveBar}
        </Panel>
        <div style={twoUp}>
          <ConnectionPanel provider="claude" title="Claude API" placeholder="sk-ant-..." />
          <ConnectionPanel provider="gemini" title="Gemini API" placeholder="AIza..." />
        </div>
      </>
    );
  } else if (section === "social") {
    body = (
      <>
        <p style={{ margin: 0, fontSize: "12.5px", color: "var(--color-text-secondary)", lineHeight: 1.6 }}>
          Connect an account, then choose <strong>official</strong> as the Post mode in Schedule to publish
          straight to it.
        </p>
        <div style={twoUp}>
          <SocialConnectPanel provider="linkedin" />
          <SocialConnectPanel provider="facebook" />
        </div>
      </>
    );
  } else if (section === "webhooks") {
    body = (
      <>
        <p style={{ margin: 0, fontSize: "12.5px", color: "var(--color-text-secondary)", lineHeight: 1.6 }}>
          The easiest way to post to a LinkedIn <strong>Company Page</strong>: let Make or Zapier do it. They already
          have LinkedIn approval, so you skip the developer-app review. Set one up, then choose{" "}
          <strong>make</strong> or <strong>zapier</strong> as the Post mode in Schedule.
        </p>
        <div style={twoUp}>
          <WebhookConnectPanel provider="make" />
          <WebhookConnectPanel provider="zapier" />
        </div>
      </>
    );
  } else {
    body = <LibraryPanel />;
  }

  return (
    <div style={{ display: "grid", gridTemplateColumns: "200px minmax(0, 1fr)", gap: "24px", alignItems: "start" }}>
      <nav
        aria-label="AutoPP settings sections"
        style={{ position: "sticky", top: 0, display: "flex", flexDirection: "column", gap: "18px" }}
      >
        {SETTINGS_SECTIONS.map((group) => (
          <div key={group.group}>
            <div className="settings-nav-group">{group.group}</div>
            {group.items.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                className={`settings-nav-item${section === id ? " is-active" : ""}`}
                aria-current={section === id ? "true" : undefined}
                onClick={() => setSection(id)}
              >
                <Icon size={14} />
                {label}
              </button>
            ))}
          </div>
        ))}
      </nav>

      <div style={{ display: "flex", flexDirection: "column", gap: "16px", minWidth: 0 }}>
        {body}
        <ErrorStrip message={error} />
      </div>
    </div>
  );
}

// --- main screen ----------------------------------------------------------

export default function AutoPP() {
  const [tab, setTab] = useState("dashboard");

  const content = useMemo(() => {
    if (tab === "compose") return <ComposeTab onGoTo={setTab} />;
    if (tab === "settings") return <SettingsTab />;
    return <DashboardTab onGoTo={setTab} />;
  }, [tab]);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{ height: "100%", overflow: "auto", padding: "24px" }}
    >
      <div style={{ marginBottom: "16px" }}>
        <h1
          style={{
            fontSize: "22px",
            fontWeight: 700,
            color: "var(--color-text-primary)",
            display: "flex",
            alignItems: "center",
            gap: "10px",
          }}
        >
          <Megaphone size={24} style={{ color: "var(--color-brand-500)" }} />
          AutoPP
          <span
            style={{
              fontSize: "11px",
              fontWeight: 600,
              letterSpacing: "0.5px",
              textTransform: "uppercase",
              color: "var(--color-brand-300)",
              background: "rgba(109, 40, 217, 0.15)",
              border: "1px solid var(--color-brand-700)",
              padding: "3px 8px",
              borderRadius: "999px",
            }}
          >
            Bolt Fusion
          </span>
        </h1>
        <p style={{ fontSize: "13px", color: "var(--color-text-secondary)", marginTop: "8px", maxWidth: "760px" }}>
          A daily client-attracting social-post engine. Generate one on-brand post (text + optional image), review or
          publish it, and let the scheduler keep your feed fresh. Text runs on your configured LLM from{" "}
          <span style={{ color: "var(--color-text-tertiary)" }}>Settings → AI Configuration</span>.
        </p>
      </div>

      <div
        style={{
          display: "flex",
          gap: "4px",
          marginBottom: "16px",
          borderBottom: "1px solid var(--color-surface-300)",
        }}
      >
        {TABS.map((t) => {
          const Icon = t.icon;
          const active = tab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setTab(t.id)}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
                padding: "10px 14px",
                background: "transparent",
                border: "none",
                borderBottom: active ? "2px solid var(--color-brand-500)" : "2px solid transparent",
                marginBottom: "-1px",
                cursor: "pointer",
                fontFamily: "var(--font-sans)",
                fontSize: "13px",
                fontWeight: active ? 600 : 500,
                color: active ? "var(--color-text-primary)" : "var(--color-text-secondary)",
                transition: "color 0.15s ease, border-color 0.15s ease",
              }}
            >
              <Icon size={14} />
              {t.label}
            </button>
          );
        })}
      </div>

      {content}
    </motion.div>
  );
}
