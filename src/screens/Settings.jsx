/**
 * EluInstnt — Settings Screen
 * Email credentials, daily limits, delays, Email Writer LLM picker,
 * Ollama config, AI Usage dashboard, Winning Examples memory, DB test.
 */

import { useState, useEffect, useCallback } from "react";
import { motion } from "framer-motion";
import {
  Settings as SettingsIcon,
  Mail,
  Clock,
  Brain,
  Database,
  Save,
  CheckCircle,
  AlertCircle,
  Trophy,
  Trash2,
  RefreshCw,
  Activity,
  DollarSign,
  Zap,
  Sparkles,
  HardDriveDownload,
  HardDriveUpload,
  ShieldCheck,
  KeyRound,
  Sheet,
  Link2,
  Repeat,
} from "lucide-react";
import {
  getSettings,
  updateSetting,
  testDatabase,
  getWinningExamples,
  deleteWinningExample,
  getAiUsage,
  resetAiUsage,
  getAITaskConfig,
  updateAITaskConfig,
  getBackupStatus,
  exportDatabaseBackup,
  importDatabaseBackup,
  getEncryptionKeyStatus,
  exportEncryptionKey,
  importEncryptionKey,
  setProviderApiKey,
  getProviderConnection,
  getCrmConfig,
  updateCrmConfig,
  testCrmConnection,
  runCrmSync,
  checkDomainAuth,
  spamCheck,
  getInboxHealth,
  getSuppressions,
  addSuppression,
  removeSuppression,
} from "../api/client.js";

// Compact API-key + connection-test panel for a cloud provider (claude|gemini).
// Reuses the app-wide, encrypted key endpoints — the key set here is the key
// every task using that provider will use.
function ProviderKeyPanel({ provider }) {
  const label = provider === "gemini" ? "Gemini API key" : "Claude API key";
  const placeholder = provider === "gemini" ? "AIza..." : "sk-ant-...";
  const [status, setStatus] = useState(null);
  const [keyInput, setKeyInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await getProviderConnection(provider, false));
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to read status");
    }
  }, [provider]);

  useEffect(() => {
    setKeyInput("");
    refresh();
  }, [refresh]);

  const saveKey = async () => {
    setSaving(true);
    setError(null);
    try {
      await setProviderApiKey(provider, keyInput.trim());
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
      setStatus(await getProviderConnection(provider, true));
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
    <div
      style={{
        marginTop: 10,
        padding: "12px",
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-100)",
        border: "1px solid var(--color-surface-300)",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <KeyRound size={14} style={{ color: "var(--color-brand-500)" }} />
        <span style={{ fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)" }}>
          {label}
        </span>
        <span
          style={{
            marginLeft: "auto",
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
            padding: "2px 10px",
            borderRadius: 999,
            fontSize: 11,
            fontWeight: 600,
            color: badgeColor,
            background: "var(--color-surface-200)",
            border: "1px solid var(--color-surface-300)",
          }}
        >
          <span style={{ width: 6, height: 6, borderRadius: "50%", background: badgeColor }} />
          {badgeText}
        </span>
      </div>

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <input
          className="input"
          type="password"
          value={keyInput}
          onChange={(e) => setKeyInput(e.target.value)}
          placeholder={status?.has_key ? "•••••••••• (set — type to replace)" : placeholder}
          style={{ flex: 1, minWidth: 220 }}
        />
        <button type="button" className="btn btn-primary" onClick={saveKey} disabled={saving}>
          {saving ? "Saving…" : "Save key"}
        </button>
        <button type="button" className="btn btn-secondary" onClick={testConnection} disabled={testing || !status?.has_key}>
          {testing ? "Testing…" : "Test connection"}
        </button>
      </div>

      {status?.detail && (
        <span
          style={{
            fontSize: 12,
            color: connected ? "var(--color-accent-green)" : "var(--color-text-secondary)",
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
          }}
        >
          {connected && <CheckCircle size={14} />}
          {status.detail}
        </span>
      )}
      {error && (
        <span style={{ fontSize: 12, color: "var(--color-accent-red)", display: "inline-flex", gap: 5, alignItems: "center" }}>
          <AlertCircle size={14} /> {error}
        </span>
      )}
      <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
        Stored encrypted in the app database, used app-wide. Leave blank and save to clear.
      </span>
    </div>
  );
}

// Inbox Health (Deliverability) — self-contained section. Domain auth check,
// bounce/suppression health, safe-volume advice, and a draft spam checker.
function HealthCard({ children }) {
  return (
    <div className="glass-card" style={{ marginBottom: "16px" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          marginBottom: "16px",
          fontSize: "14px",
          fontWeight: 600,
          color: "var(--color-text-primary)",
        }}
      >
        <ShieldCheck size={16} style={{ color: "var(--color-brand-500)" }} />
        Inbox Health (Deliverability)
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
        {children}
      </div>
    </div>
  );
}

const STATE_COLOR = { pass: "#22c55e", warn: "#eab308", fail: "#ef4444" };

function InboxHealthSection() {
  const [health, setHealth] = useState(null);
  const [auth, setAuth] = useState(null);
  const [authBusy, setAuthBusy] = useState(false);
  const [emailOverride, setEmailOverride] = useState("");

  const [spamSubject, setSpamSubject] = useState("");
  const [spamBody, setSpamBody] = useState("");
  const [spam, setSpam] = useState(null);
  const [spamBusy, setSpamBusy] = useState(false);

  const [sups, setSups] = useState([]);
  const [newSup, setNewSup] = useState("");

  const loadHealth = async () => {
    try {
      setHealth(await getInboxHealth());
    } catch {
      /* ignore */
    }
  };
  const loadSups = async () => {
    try {
      const r = await getSuppressions(100);
      setSups(r.suppressions || []);
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    loadHealth();
    loadSups();
  }, []);

  const runAuthCheck = async () => {
    setAuthBusy(true);
    setAuth(null);
    try {
      setAuth(await checkDomainAuth(emailOverride.trim() || undefined));
    } catch (e) {
      setAuth({ error: e?.response?.data?.detail || "Check failed." });
    }
    setAuthBusy(false);
  };

  const runSpamCheck = async () => {
    setSpamBusy(true);
    try {
      setSpam(await spamCheck({ subject: spamSubject, body: spamBody }));
    } catch {
      setSpam(null);
    }
    setSpamBusy(false);
  };

  const doAddSup = async () => {
    const e = newSup.trim();
    if (!e) return;
    try {
      await addSuppression(e, "manual");
      setNewSup("");
      loadSups();
      loadHealth();
    } catch {
      /* ignore */
    }
  };

  const doRemoveSup = async (email) => {
    try {
      await removeSuppression(email);
      loadSups();
      loadHealth();
    } catch {
      /* ignore */
    }
  };

  const muted = { fontSize: "11px", color: "var(--color-text-muted)" };
  const ratingColor =
    spam?.rating === "great" ? "#22c55e" : spam?.rating === "ok" ? "#eab308" : "#ef4444";

  return (
    <HealthCard>
      <p style={{ ...muted, margin: 0 }}>
        Landing in the inbox matters more than the words. Fixing email
        authentication and list hygiene is the single biggest lever on replies.
      </p>

      {/* 1. Domain authentication */}
      <div>
        <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)", marginBottom: "6px" }}>
          1. Email authentication (SPF · DKIM · DMARC)
        </div>
        <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
          <input
            className="input"
            style={{ flex: 1, minWidth: "180px" }}
            placeholder="sending email (blank = your configured one)"
            value={emailOverride}
            onChange={(e) => setEmailOverride(e.target.value)}
          />
          <button className="btn" onClick={runAuthCheck} disabled={authBusy}>
            {authBusy ? "Checking…" : "Check domain"}
          </button>
        </div>
        {auth?.error && (
          <div style={{ ...muted, color: "#ef4444", marginTop: "8px" }}>{auth.error}</div>
        )}
        {auth?.checks && (
          <div style={{ marginTop: "10px", display: "flex", flexDirection: "column", gap: "8px" }}>
            <div style={muted}>Checked: {auth.checked}</div>
            {auth.checks.map((c) => (
              <div
                key={c.title}
                style={{
                  padding: "8px 10px",
                  borderRadius: "var(--radius-md)",
                  border: "1px solid var(--color-surface-300)",
                  borderLeft: `3px solid ${STATE_COLOR[c.state] || "#888"}`,
                }}
              >
                <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>
                  <span style={{ color: STATE_COLOR[c.state] }}>
                    {c.state === "pass" ? "✓" : c.state === "warn" ? "!" : "✕"}
                  </span>{" "}
                  {c.title} — {c.detail}
                </div>
                {c.fix && <div style={{ ...muted, marginTop: "3px" }}>Fix: {c.fix}</div>}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 2. Bounce / suppression health */}
      <div>
        <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)", marginBottom: "6px" }}>
          2. Sending health
        </div>
        {health && (
          <>
            <div style={{ display: "flex", gap: "10px", flexWrap: "wrap" }}>
              <HealthStat
                label="Bounce rate (30d)"
                value={`${health.bounce_rate_pct}%`}
                color={health.danger ? "#ef4444" : health.warn ? "#eab308" : "#22c55e"}
              />
              <HealthStat label="Suppressed" value={health.suppressed} />
              <HealthStat label="Sent (30d)" value={health.sent_30d} />
            </div>
            {health.danger && (
              <div style={{ ...muted, color: "#ef4444", marginTop: "8px" }}>
                ⚠ Bounce rate is above the 2% danger line. Stop sending and clean your
                list — Gmail is likely throttling you.
              </div>
            )}
            <div style={{ ...muted, marginTop: "8px", color: health.over_volume ? "#eab308" : undefined }}>
              {health.volume_advice}
            </div>
          </>
        )}
      </div>

      {/* 3. Draft spam checker */}
      <div>
        <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)", marginBottom: "6px" }}>
          3. Check a draft before sending
        </div>
        <input
          className="input"
          placeholder="Subject"
          value={spamSubject}
          onChange={(e) => setSpamSubject(e.target.value)}
        />
        <textarea
          className="input"
          style={{ marginTop: "8px", minHeight: "80px", resize: "vertical" }}
          placeholder="Paste the email body…"
          value={spamBody}
          onChange={(e) => setSpamBody(e.target.value)}
        />
        <button className="btn" style={{ marginTop: "8px" }} onClick={runSpamCheck} disabled={spamBusy}>
          {spamBusy ? "Scoring…" : "Score inbox-friendliness"}
        </button>
        {spam && (
          <div style={{ marginTop: "10px" }}>
            <div style={{ fontSize: "13px", fontWeight: 700, color: ratingColor }}>
              {spam.score}/100 — {spam.rating}
            </div>
            {spam.issues.length === 0 ? (
              <div style={{ ...muted, marginTop: "4px" }}>No issues found. Looks clean!</div>
            ) : (
              <div style={{ marginTop: "6px", display: "flex", flexDirection: "column", gap: "5px" }}>
                {spam.issues.map((it, i) => (
                  <div key={i} style={{ fontSize: "12px", color: "var(--color-text-secondary)" }}>
                    <strong style={{ color: it.severity === "high" ? "#ef4444" : it.severity === "med" ? "#eab308" : "var(--color-text-secondary)" }}>
                      {it.title}
                    </strong>{" "}
                    — {it.fix}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 4. Suppression list */}
      <div>
        <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)", marginBottom: "6px" }}>
          4. Suppression list (never emailed)
        </div>
        <div style={{ display: "flex", gap: "8px" }}>
          <input
            className="input"
            style={{ flex: 1 }}
            placeholder="add an email to never contact"
            value={newSup}
            onChange={(e) => setNewSup(e.target.value)}
          />
          <button className="btn" onClick={doAddSup}>Add</button>
        </div>
        {sups.length > 0 ? (
          <div style={{ marginTop: "8px", display: "flex", flexDirection: "column", gap: "4px", maxHeight: "160px", overflowY: "auto" }}>
            {sups.map((s) => (
              <div key={s.email} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", fontSize: "12px" }}>
                <span style={{ color: "var(--color-text-secondary)" }}>
                  {s.email} <span style={muted}>({s.reason})</span>
                </span>
                <button
                  onClick={() => doRemoveSup(s.email)}
                  style={{ background: "none", border: "none", color: "#ef4444", cursor: "pointer", fontSize: "12px" }}
                >
                  remove
                </button>
              </div>
            ))}
          </div>
        ) : (
          <div style={{ ...muted, marginTop: "6px" }}>No suppressed addresses yet.</div>
        )}
      </div>
    </HealthCard>
  );
}

function HealthStat({ label, value, color }) {
  return (
    <div style={{ textAlign: "center", minWidth: "84px", flex: 1 }}>
      <div style={{ fontSize: "20px", fontWeight: 800, color: color || "var(--color-text-primary)" }}>
        {value}
      </div>
      <div style={{ fontSize: "10px", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--color-text-muted)" }}>
        {label}
      </div>
    </div>
  );
}

export default function Settings() {
  const [settings, setSettings] = useState({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [dbStatus, setDbStatus] = useState(null);

  // Local form state
  const [form, setForm] = useState({
    gmail_email: "",
    gmail_app_password: "",
    daily_send_limit: 100,
    min_send_delay_sec: 60,
    max_send_delay_sec: 120,
    min_scrape_delay_sec: 2,
    max_scrape_delay_sec: 5,
    brave_api_key: "",
    ollama_model: "llama3.2:latest",
    ollama_preferred_model: "qwen2.5:7b",
    ollama_model_fallback: "llama3.2:latest",
    referral_commission_rate: 15,
    tracking_enabled: true,
    auto_send_enabled: false,
    // Follow-up sequences (multi-touch outreach)
    followups_enabled: true,
    followup_max_steps: 4,
    followup_gap_days: [3, 4, 7],
    followup_window_start_hour: 9,
    followup_window_end_hour: 12,
  });

  // Winning examples state
  const [winners, setWinners] = useState([]);
  const [winnerFilter, setWinnerFilter] = useState("");
  const [winnersLoading, setWinnersLoading] = useState(false);

  // Email Writer LLM (Phase 1: per-task provider routing)
  // Reads/writes the row in ai_task_config where task_name='email_writer'.
  const [writerLLM, setWriterLLM] = useState({
    provider: "claude",
    model: "claude-sonnet-4-6",
  });
  const [writerLLMSaving, setWriterLLMSaving] = useState(false);
  // Per-lead live web research for the strategist (Claude Code). Saved
  // instantly on toggle, like the engine picker.
  const [deepResearch, setDeepResearch] = useState(false);

  // Catalog of pickable models per provider. Claude options are static (we
  // know the canonical IDs); Ollama options are local — keep a small list
  // of common picks so users have something even if `ollama list` fails.
  const CLAUDE_MODELS = [
    {
      id: "claude-haiku-4-5",
      label: "Haiku 4.5 — fast & cheap",
      hint: "~$5/mo at 100/day · best for testing",
    },
    {
      id: "claude-sonnet-4-6",
      label: "Sonnet 4.6 — balanced ⭐",
      hint: "~$13/mo at 100/day · recommended",
    },
    {
      id: "claude-opus-4-8",
      label: "Opus 4.8 — best quality",
      hint: "~$30/mo at 100/day · most capable",
    },
  ];
  const GEMINI_MODELS = [
    {
      id: "gemini-2.5-flash",
      label: "2.5 Flash — balanced ⭐",
      hint: "Cheap & fast · recommended",
    },
    {
      id: "gemini-2.5-pro",
      label: "2.5 Pro — best quality",
      hint: "Higher cost · slower",
    },
    {
      id: "gemini-2.0-flash",
      label: "2.0 Flash — fastest & cheapest",
      hint: "Lowest cost",
    },
  ];
  const OLLAMA_MODELS = [
    {
      id: "qwen2.5:7b",
      label: "qwen2.5:7b — recommended",
      hint: "Free · run: ollama pull qwen2.5:7b",
    },
    {
      id: "llama3.2:latest",
      label: "llama3.2:latest — small & fast",
      hint: "Free · works on 8GB Macs",
    },
    {
      id: "mistral:7b",
      label: "mistral:7b",
      hint: "Free · alternative 7B model",
    },
  ];
  // Claude Code drives the local `claude` CLI on your Claude subscription —
  // Opus quality with no API key and no per-email cost.
  const CLAUDE_CODE_MODELS = [
    {
      id: "claude-opus-4-8",
      label: "Opus 4.8 — best quality ⭐",
      hint: "Uses your Claude subscription · no API key · $0 per email",
    },
    {
      id: "claude-sonnet-4-6",
      label: "Sonnet 4.6 — faster",
      hint: "Uses your Claude subscription · no API key · $0 per email",
    },
  ];
  const MODELS_BY_PROVIDER = {
    claude: CLAUDE_MODELS,
    claude_code: CLAUDE_CODE_MODELS,
    gemini: GEMINI_MODELS,
    ollama: OLLAMA_MODELS,
  };
  const DEFAULT_MODEL_BY_PROVIDER = {
    claude: "claude-sonnet-4-6",
    claude_code: "claude-opus-4-8",
    gemini: "gemini-2.5-flash",
    ollama: "qwen2.5:7b",
  };

  useEffect(() => {
    (async () => {
      try {
        const data = await getSettings();
        const s = data.settings || {};
        setSettings(s);
        setDeepResearch(s.outreach_deep_research ?? false);
        setForm((prev) => ({
          ...prev,
          daily_send_limit: s.daily_send_limit ?? 100,
          min_send_delay_sec: s.min_send_delay_sec ?? 60,
          max_send_delay_sec: s.max_send_delay_sec ?? 120,
          min_scrape_delay_sec: s.min_scrape_delay_sec ?? 2,
          max_scrape_delay_sec: s.max_scrape_delay_sec ?? 5,
          brave_api_key: s.brave_api_key ?? "",
          ollama_model: s.ollama_model ?? "llama3.2:latest",
          ollama_preferred_model: s.ollama_preferred_model ?? "qwen2.5:7b",
          ollama_model_fallback: s.ollama_model_fallback ?? "llama3.2:latest",
          referral_commission_rate: s.referral_commission_rate ?? 15,
          tracking_enabled: s.tracking_enabled ?? true,
          auto_send_enabled: s.auto_send_enabled ?? false,
          followups_enabled: s.followups_enabled ?? true,
          followup_max_steps: s.followup_max_steps ?? 4,
          followup_gap_days: Array.isArray(s.followup_gap_days)
            ? s.followup_gap_days
            : [3, 4, 7],
          followup_window_start_hour: s.followup_window_start_hour ?? 9,
          followup_window_end_hour: s.followup_window_end_hour ?? 12,
        }));
      } catch {
        /* ignore */
      }
      setLoading(false);
    })();
    loadWinners();
    loadWriterLLM();
  }, []);

  async function loadWriterLLM() {
    try {
      const cfg = await getAITaskConfig("email_writer");
      setWriterLLM({ provider: cfg.provider, model: cfg.model });
    } catch {
      /* ignore — defaults stay */
    }
  }

  async function saveWriterLLM(patch) {
    // Optimistic update — UI feels instant, revert on error.
    const prev = writerLLM;
    const next = { ...writerLLM, ...patch };
    setWriterLLM(next);
    setWriterLLMSaving(true);
    try {
      await updateAITaskConfig("email_writer", patch);
      // Keep the outreach strategist on the SAME engine — the AI that writes
      // your emails also decides what email each lead needs. One control,
      // both steps. Best-effort: a failure here doesn't block the writer save.
      try {
        await updateAITaskConfig("outreach_strategist", patch);
      } catch {
        /* strategist sync is best-effort */
      }
    } catch {
      // Roll back on failure
      setWriterLLM(prev);
    }
    setWriterLLMSaving(false);
  }

  async function loadWinners() {
    setWinnersLoading(true);
    try {
      const res = await getWinningExamples({
        businessType: winnerFilter || undefined,
        limit: 25,
      });
      setWinners(res.winning_examples || []);
    } catch {
      /* ignore */
    }
    setWinnersLoading(false);
  }

  async function handleDeleteWinner(id) {
    if (
      !window.confirm("Remove this winning example from the writer's memory?")
    )
      return;
    try {
      await deleteWinningExample(id);
      setWinners((prev) => prev.filter((w) => w.id !== id));
    } catch {
      /* ignore */
    }
  }

  const handleSave = async () => {
    setSaving(true);
    try {
      for (const [key, value] of Object.entries(form)) {
        if (key === "gmail_email" || key === "gmail_app_password") continue;
        await updateSetting(key, value);
      }
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch {
      /* ignore */
    }
    setSaving(false);
  };

  const handleDbTest = async () => {
    setDbStatus("testing");
    try {
      const result = await testDatabase();
      setDbStatus(result.status === "connected" ? "connected" : "error");
    } catch {
      setDbStatus("error");
    }
  };

  // ----- Backup & Restore -----
  const [backupTools, setBackupTools] = useState(null); // { pg_dump, pg_restore, target }
  const [backupBusy, setBackupBusy] = useState(false);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const [backupMsg, setBackupMsg] = useState(null); // { kind: "ok"|"err", text }

  useEffect(() => {
    getBackupStatus()
      .then(setBackupTools)
      .catch(() => setBackupTools({ pg_dump: false, pg_restore: false }));
  }, []);

  const handleExportBackup = async () => {
    setBackupBusy(true);
    setBackupMsg(null);
    try {
      const { filename, size } = await exportDatabaseBackup();
      setBackupMsg({ kind: "ok", text: `Saved ${filename} (${(size / 1024).toFixed(0)} KB).` });
    } catch (e) {
      setBackupMsg({ kind: "err", text: e.message || "Backup failed." });
    } finally {
      setBackupBusy(false);
    }
  };

  const handleImportBackup = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (
      !window.confirm(
        `Restore from "${file.name}"?\n\nThis REPLACES all current data in the database. ` +
          `This cannot be undone. Export a backup first if unsure.`,
      )
    )
      return;
    setRestoreBusy(true);
    setBackupMsg(null);
    try {
      const r = await importDatabaseBackup(file);
      setBackupMsg({ kind: "ok", text: r.detail || "Database restored. Restart the app." });
    } catch (e) {
      setBackupMsg({ kind: "err", text: e.response?.data?.detail || e.message || "Restore failed." });
    } finally {
      setRestoreBusy(false);
    }
  };

  // ----- Encryption master key -----
  const [keyStatus, setKeyStatus] = useState(null); // { has_key, source }
  const [keyBusy, setKeyBusy] = useState(false);

  const refreshKeyStatus = () =>
    getEncryptionKeyStatus()
      .then(setKeyStatus)
      .catch(() => setKeyStatus(null));

  useEffect(() => {
    refreshKeyStatus();
  }, []);

  const handleExportKey = async () => {
    setKeyBusy(true);
    setBackupMsg(null);
    try {
      await exportEncryptionKey();
      setBackupMsg({ kind: "ok", text: "Encryption key downloaded. Store it somewhere safe (a password manager)." });
    } catch (e) {
      setBackupMsg({ kind: "err", text: e.message || "Key export failed." });
    } finally {
      setKeyBusy(false);
    }
  };

  const handleImportKey = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (
      !window.confirm(
        `Import encryption key from "${file.name}"?\n\nThis replaces the current key on this machine. ` +
          `Use this when restoring a backup made on another machine.`,
      )
    )
      return;
    setKeyBusy(true);
    setBackupMsg(null);
    try {
      const r = await importEncryptionKey(file);
      setBackupMsg({ kind: "ok", text: r.detail || "Encryption key imported." });
      await refreshKeyStatus();
    } catch (e) {
      setBackupMsg({ kind: "err", text: e.response?.data?.detail || e.message || "Key import failed." });
    } finally {
      setKeyBusy(false);
    }
  };

  const update = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));

  const Section = ({ icon: Icon, title, children }) => (
    <div className="glass-card" style={{ marginBottom: "16px" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          marginBottom: "16px",
          fontSize: "14px",
          fontWeight: 600,
          color: "var(--color-text-primary)",
        }}
      >
        <Icon size={16} style={{ color: "var(--color-brand-500)" }} />
        {title}
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
        {children}
      </div>
    </div>
  );

  // ----- AI Usage section (self-contained, manages its own polling) -----
  function AiUsageSection() {
    const [usage, setUsage] = useState(null);
    const [usageLoading, setUsageLoading] = useState(true);
    const [resetting, setResetting] = useState(false);
    const [err, setErr] = useState(null);

    const load = async () => {
      try {
        const data = await getAiUsage();
        setUsage(data);
        setErr(null);
      } catch (e) {
        setErr(e.message || "Failed to load AI usage");
      } finally {
        setUsageLoading(false);
      }
    };

    useEffect(() => {
      load();
      // 30s poll — short enough that running a pipeline shows visible
      // movement, long enough to not hammer the backend when idle.
      const id = setInterval(load, 30_000);
      return () => clearInterval(id);
    }, []);

    const onReset = async () => {
      if (
        !window.confirm(
          "Reset the budget counter to $0?\n\n" +
            "This does NOT delete the call history below — only resets " +
            "the spend tally so Claude becomes available again if you hit the cap.",
        )
      )
        return;
      setResetting(true);
      try {
        await resetAiUsage();
        await load();
      } catch (e) {
        window.alert(`Reset failed: ${e.message}`);
      } finally {
        setResetting(false);
      }
    };

    if (usageLoading && !usage) {
      return (
        <Section icon={Activity} title="AI Usage">
          <div
            style={{
              color: "var(--color-text-muted)",
              fontSize: 12,
              padding: "12px 0",
            }}
          >
            Loading usage…
          </div>
        </Section>
      );
    }

    const spend = usage?.month_to_date_usd ?? 0;
    const cap = usage?.cap_usd ?? 25;
    const calls = usage?.month_to_date_calls ?? 0;
    const pct = Math.min(100, (spend / Math.max(cap, 0.01)) * 100);
    const overBudget = spend >= cap;
    const warning = usage?.warning;

    return (
      <Section icon={Activity} title="AI Usage">
        {warning && (
          <div
            style={{
              marginBottom: 12,
              padding: 10,
              background: "rgba(245, 158, 11, 0.08)",
              border: "1px solid rgba(245, 158, 11, 0.3)",
              borderRadius: "var(--radius-md)",
              fontSize: 12,
              color: "#f59e0b",
            }}
          >
            ⚠️ {warning}
          </div>
        )}
        {err && (
          <div
            style={{
              marginBottom: 12,
              padding: 10,
              background: "rgba(239, 68, 68, 0.08)",
              borderRadius: "var(--radius-md)",
              fontSize: 12,
              color: "#ef4444",
            }}
          >
            {err}
          </div>
        )}

        {/* Headline numbers — spend bar + calls counter */}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: 12,
            marginBottom: 16,
          }}
        >
          {/* Spend card */}
          <div
            style={{
              padding: 14,
              background: "var(--color-surface-200)",
              border: "1px solid var(--color-surface-300)",
              borderRadius: "var(--radius-md)",
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 6,
                fontSize: 11,
                color: "var(--color-text-tertiary)",
                textTransform: "uppercase",
                letterSpacing: "0.5px",
                marginBottom: 6,
              }}
            >
              <DollarSign size={11} />
              Month-to-date spend
            </div>
            <div
              style={{
                fontSize: 22,
                fontWeight: 700,
                color: overBudget ? "#ef4444" : "var(--color-text-primary)",
                marginBottom: 8,
              }}
            >
              ${spend.toFixed(2)}
              <span
                style={{
                  fontSize: 12,
                  fontWeight: 400,
                  color: "var(--color-text-muted)",
                }}
              >
                {" "}
                / ${cap.toFixed(0)}
              </span>
            </div>
            {/* Progress bar */}
            <div
              style={{
                height: 4,
                background: "var(--color-surface-300)",
                borderRadius: 2,
                overflow: "hidden",
              }}
            >
              <div
                style={{
                  width: `${pct}%`,
                  height: "100%",
                  background: overBudget
                    ? "#ef4444"
                    : pct > 80
                      ? "#f59e0b"
                      : "var(--color-brand-500)",
                  transition: "width 0.3s ease",
                }}
              />
            </div>
            {overBudget && (
              <div style={{ marginTop: 6, fontSize: 10, color: "#ef4444" }}>
                Cap reached — falling back to Ollama until reset
              </div>
            )}
          </div>

          {/* Calls card */}
          <div
            style={{
              padding: 14,
              background: "var(--color-surface-200)",
              border: "1px solid var(--color-surface-300)",
              borderRadius: "var(--radius-md)",
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 6,
                fontSize: 11,
                color: "var(--color-text-tertiary)",
                textTransform: "uppercase",
                letterSpacing: "0.5px",
                marginBottom: 6,
              }}
            >
              <Zap size={11} />
              Calls this month
            </div>
            <div
              style={{
                fontSize: 22,
                fontWeight: 700,
                color: "var(--color-text-primary)",
                marginBottom: 8,
              }}
            >
              {calls.toLocaleString()}
            </div>
            <div
              style={{
                fontSize: 11,
                color: "var(--color-text-muted)",
              }}
            >
              Includes both Claude (paid) and Ollama (free)
            </div>
          </div>
        </div>

        {/* Per-task breakdown table */}
        {usage?.by_task?.length > 0 && (
          <div style={{ marginBottom: 16 }}>
            <div
              style={{
                fontSize: 12,
                fontWeight: 600,
                color: "var(--color-text-secondary)",
                marginBottom: 8,
              }}
            >
              By task
            </div>
            <div
              style={{
                background: "var(--color-surface-200)",
                border: "1px solid var(--color-surface-300)",
                borderRadius: "var(--radius-md)",
                overflow: "hidden",
              }}
            >
              {usage.by_task.map((t, i) => (
                <div
                  key={t.task_name}
                  style={{
                    display: "grid",
                    gridTemplateColumns: "1.5fr 0.8fr 1fr 1fr",
                    gap: 10,
                    alignItems: "center",
                    padding: "8px 12px",
                    borderTop:
                      i === 0 ? "none" : "1px solid var(--color-surface-300)",
                    fontSize: 12,
                  }}
                >
                  <div
                    style={{
                      color: "var(--color-text-primary)",
                      fontWeight: 500,
                    }}
                  >
                    {t.task_name}
                  </div>
                  <div style={{ color: "var(--color-text-secondary)" }}>
                    {t.calls} call{t.calls === 1 ? "" : "s"}
                  </div>
                  <div
                    style={{
                      color: "var(--color-text-secondary)",
                      fontSize: 11,
                    }}
                  >
                    {t.providers?.claude > 0 && (
                      <span
                        style={{
                          display: "inline-block",
                          padding: "2px 6px",
                          background: "rgba(124, 58, 237, 0.15)",
                          color: "#a78bfa",
                          borderRadius: 4,
                          marginRight: 4,
                        }}
                      >
                        claude {t.providers.claude}
                      </span>
                    )}
                    {t.providers?.ollama > 0 && (
                      <span
                        style={{
                          display: "inline-block",
                          padding: "2px 6px",
                          background: "rgba(16, 185, 129, 0.15)",
                          color: "#10b981",
                          borderRadius: 4,
                        }}
                      >
                        ollama {t.providers.ollama}
                      </span>
                    )}
                  </div>
                  <div
                    style={{
                      color:
                        t.total_usd > 0
                          ? "var(--color-text-primary)"
                          : "var(--color-text-muted)",
                      fontWeight: 600,
                      textAlign: "right",
                    }}
                  >
                    ${t.total_usd.toFixed(4)}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Recent calls log */}
        {usage?.recent?.length > 0 && (
          <div style={{ marginBottom: 16 }}>
            <div
              style={{
                fontSize: 12,
                fontWeight: 600,
                color: "var(--color-text-secondary)",
                marginBottom: 8,
              }}
            >
              Recent calls
            </div>
            <div
              style={{
                background: "var(--color-surface-200)",
                border: "1px solid var(--color-surface-300)",
                borderRadius: "var(--radius-md)",
                maxHeight: 220,
                overflowY: "auto",
              }}
            >
              {usage.recent.map((r) => {
                const when = r.created_at ? new Date(r.created_at) : null;
                const timeStr = when
                  ? when.toLocaleTimeString([], {
                      hour: "2-digit",
                      minute: "2-digit",
                    })
                  : "";
                const dateStr = when
                  ? when.toLocaleDateString([], {
                      month: "short",
                      day: "numeric",
                    })
                  : "";
                return (
                  <div
                    key={r.id}
                    style={{
                      display: "grid",
                      gridTemplateColumns: "70px 1.4fr 0.9fr 0.7fr 0.7fr",
                      gap: 8,
                      alignItems: "center",
                      padding: "6px 12px",
                      borderTop: "1px solid var(--color-surface-300)",
                      fontSize: 11,
                      opacity: r.success ? 1 : 0.6,
                    }}
                  >
                    <div style={{ color: "var(--color-text-muted)" }}>
                      {dateStr} {timeStr}
                    </div>
                    <div style={{ color: "var(--color-text-secondary)" }}>
                      {r.task_name}
                    </div>
                    <div
                      style={{
                        color: r.provider === "claude" ? "#a78bfa" : "#10b981",
                        fontFamily: "var(--font-mono, monospace)",
                        fontSize: 10,
                      }}
                    >
                      {r.model}
                    </div>
                    <div
                      style={{
                        color:
                          r.cost_usd > 0
                            ? "var(--color-text-primary)"
                            : "var(--color-text-muted)",
                        textAlign: "right",
                      }}
                    >
                      ${r.cost_usd.toFixed(4)}
                    </div>
                    <div
                      style={{
                        color: r.success ? "#10b981" : "#ef4444",
                        textAlign: "right",
                        fontSize: 10,
                      }}
                    >
                      {r.success ? "✓ ok" : "✗ fail"}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Empty state */}
        {usage?.recent?.length === 0 && !warning && (
          <div
            style={{
              padding: 20,
              textAlign: "center",
              color: "var(--color-text-muted)",
              fontSize: 12,
            }}
          >
            No AI calls logged yet. Run a pipeline to see usage here.
          </div>
        )}

        {/* Actions row */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            paddingTop: 8,
            borderTop: "1px solid var(--color-surface-300)",
          }}
        >
          <button
            type="button"
            className="btn btn-ghost"
            onClick={load}
            disabled={usageLoading}
            style={{ fontSize: 12 }}
          >
            <RefreshCw size={12} />
            Refresh
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={onReset}
            disabled={resetting || spend === 0}
            style={{ fontSize: 12 }}
            title="Reset the budget counter to $0 (does not delete history)"
          >
            {resetting ? "Resetting…" : "Reset budget counter"}
          </button>
          <div
            style={{
              marginLeft: "auto",
              fontSize: 10,
              color: "var(--color-text-muted)",
            }}
          >
            Auto-refreshes every 30s · {usage?.claude_available ? "🟢" : "🔴"}{" "}
            Claude
          </div>
        </div>
      </Section>
    );
  }

  const Field = ({ label, hint, children }) => (
    <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
      <label
        style={{
          fontSize: "12px",
          fontWeight: 500,
          color: "var(--color-text-secondary)",
        }}
      >
        {label}
      </label>
      {children}
      {hint && (
        <span
          style={{
            fontSize: "11px",
            color: "var(--color-text-muted)",
            lineHeight: 1.4,
          }}
        >
          {hint}
        </span>
      )}
    </div>
  );

  // ----- CRM Sheet Sync: push leads into a Google Sheet via the chosen LLM ---
  function CrmSheetSyncSection() {
    const [cfg, setCfg] = useState(null); // { sheet_url, sheet_tab, has_credentials, service_account_email, llm }
    const [llm, setLlm] = useState(null); // { provider, model } from ai_task_config
    const [sheetUrl, setSheetUrl] = useState("");
    const [sheetTab, setSheetTab] = useState("Leads");
    const [creds, setCreds] = useState("");
    const [savingSheet, setSavingSheet] = useState(false);
    const [savingCreds, setSavingCreds] = useState(false);
    const [testing, setTesting] = useState(false);
    const [syncing, setSyncing] = useState(false);
    const [msg, setMsg] = useState(null); // { kind, text }

    const refresh = async () => {
      try {
        const c = await getCrmConfig();
        setCfg(c);
        setSheetUrl(c.sheet_url || "");
        setSheetTab(c.sheet_tab || "Leads");
      } catch {
        /* ignore */
      }
      try {
        const t = await getAITaskConfig("sheet_mapper");
        setLlm({ provider: t.provider, model: t.model });
      } catch {
        /* ignore */
      }
    };

    useEffect(() => {
      refresh();
    }, []);

    const saveSheet = async () => {
      setSavingSheet(true);
      setMsg(null);
      try {
        const c = await updateCrmConfig({ sheet_url: sheetUrl.trim(), sheet_tab: sheetTab.trim() || "Leads" });
        setCfg(c);
        setMsg({ kind: "ok", text: "Sheet link & tab saved." });
      } catch (e) {
        setMsg({ kind: "err", text: e.response?.data?.detail || e.message || "Save failed." });
      }
      setSavingSheet(false);
    };

    const saveCreds = async () => {
      setSavingCreds(true);
      setMsg(null);
      try {
        const c = await updateCrmConfig({ service_account_json: creds.trim() });
        setCfg(c);
        setCreds("");
        setMsg({ kind: "ok", text: creds.trim() ? "Service-account key saved (encrypted)." : "Credentials cleared." });
      } catch (e) {
        setMsg({ kind: "err", text: e.response?.data?.detail || e.message || "Save failed." });
      }
      setSavingCreds(false);
    };

    const saveLlm = async (patch) => {
      const prev = llm;
      const next = { ...llm, ...patch };
      setLlm(next);
      try {
        await updateAITaskConfig("sheet_mapper", patch);
      } catch {
        setLlm(prev);
      }
    };

    const doTest = async () => {
      setTesting(true);
      setMsg(null);
      try {
        const r = await testCrmConnection();
        setMsg({ kind: r.ok ? "ok" : "err", text: r.detail + (r.worksheets ? ` Tabs: ${r.worksheets.join(", ")}` : "") });
        await refresh();
      } catch (e) {
        setMsg({ kind: "err", text: e.response?.data?.detail || e.message || "Test failed." });
      }
      setTesting(false);
    };

    const doSync = async () => {
      if (!window.confirm("Sync all app leads into the Google Sheet now? This writes/overwrites the lead rows in your sheet.")) return;
      setSyncing(true);
      setMsg(null);
      try {
        const r = await runCrmSync();
        setMsg({ kind: r.ok ? "ok" : "err", text: r.detail });
      } catch (e) {
        setMsg({ kind: "err", text: e.response?.data?.detail || e.message || "Sync failed." });
      }
      setSyncing(false);
    };

    const isCloud = llm && (llm.provider === "claude" || llm.provider === "gemini");

    return (
      <Section icon={Sheet} title="CRM Sheet Sync">
        <p style={{ fontSize: 12, color: "var(--color-text-secondary)", margin: 0, lineHeight: 1.6 }}>
          Push your leads straight into a Google Sheet. The chosen LLM maps each lead's
          Industry, Country, Lead Source and Service Interest to your sheet's dropdown
          values and writes a short Notes line — email, phone, website and status stay exact.
        </p>

        <Field
          label="Google Sheet link"
          hint="Paste the share URL of your CRM sheet."
        >
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input
              className="input"
              value={sheetUrl}
              onChange={(e) => setSheetUrl(e.target.value)}
              placeholder="https://docs.google.com/spreadsheets/d/…"
              style={{ flex: 1, minWidth: 260 }}
            />
            <input
              className="input"
              value={sheetTab}
              onChange={(e) => setSheetTab(e.target.value)}
              placeholder="Tab name (e.g. Leads)"
              title="The exact tab to write into"
              style={{ width: 150 }}
            />
            <button className="btn btn-primary" onClick={saveSheet} disabled={savingSheet}>
              {savingSheet ? "Saving…" : "Save"}
            </button>
          </div>
        </Field>

        <Field
          label="Google service-account key (JSON)"
          hint={
            cfg?.has_credentials
              ? `Credentials set. Share your sheet (Editor) with: ${cfg.service_account_email || "the service account"}`
              : "Create a Google Cloud service account, enable the Sheets API, download its JSON key, paste it here, then share your sheet with its email."
          }
        >
          <textarea
            className="input"
            value={creds}
            onChange={(e) => setCreds(e.target.value)}
            placeholder={cfg?.has_credentials ? "•••••••••• (set — paste new JSON to replace, or leave blank + save to clear)" : '{ "type": "service_account", "client_email": "...", "private_key": "..." }'}
            rows={4}
            style={{ width: "100%", fontFamily: "var(--font-mono, monospace)", fontSize: 11, resize: "vertical" }}
          />
          <button className="btn btn-secondary" onClick={saveCreds} disabled={savingCreds} style={{ width: "fit-content", marginTop: 6 }}>
            <KeyRound size={14} /> {savingCreds ? "Saving…" : "Save credentials"}
          </button>
        </Field>

        <div style={{ borderTop: "1px solid var(--color-surface-300)", paddingTop: 14 }}>
          <div style={{ fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)", marginBottom: 10 }}>
            Mapping LLM
          </div>
          {llm && (
            <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
              <Field label="Provider">
                <select
                  className="input"
                  value={llm.provider}
                  onChange={(e) => {
                    const provider = e.target.value;
                    saveLlm({ provider, model: DEFAULT_MODEL_BY_PROVIDER[provider] || "qwen2.5:7b" });
                  }}
                >
                  <option value="claude">🟣 Claude (cloud)</option>
                  <option value="gemini">🔵 Gemini (cloud)</option>
                  <option value="ollama">🟢 Ollama (local · free)</option>
                </select>
              </Field>
              <Field label="Model">
                <select className="input" value={llm.model} onChange={(e) => saveLlm({ model: e.target.value })}>
                  {(MODELS_BY_PROVIDER[llm.provider] || OLLAMA_MODELS).map((m) => (
                    <option key={m.id} value={m.id}>{m.label}</option>
                  ))}
                </select>
              </Field>
            </div>
          )}
          {isCloud && <ProviderKeyPanel provider={llm.provider} />}
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", borderTop: "1px solid var(--color-surface-300)", paddingTop: 14 }}>
          <button className="btn btn-secondary" onClick={doTest} disabled={testing || !cfg?.sheet_url} title={!cfg?.sheet_url ? "Save a Google Sheet link first" : "Check the link is valid (and reachable)"}>
            <Link2 size={14} /> {testing ? "Testing…" : "Test link / connection"}
          </button>
          <button className="btn btn-primary" onClick={doSync} disabled={syncing || !cfg?.has_credentials} title={!cfg?.has_credentials ? "Add a service-account key to enable live sync" : "Write all leads into the sheet now"}>
            <RefreshCw size={14} /> {syncing ? "Syncing…" : "Sync leads to sheet now"}
          </button>
          <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
            Test works with just the link · Sync (live write) needs the service-account key.
          </span>
        </div>

        {msg && (
          <div
            style={{
              fontSize: 12,
              display: "flex",
              alignItems: "flex-start",
              gap: 6,
              color: msg.kind === "ok" ? "var(--color-accent-green)" : "var(--color-accent-red)",
            }}
          >
            {msg.kind === "ok" ? <CheckCircle size={14} style={{ marginTop: 1, flexShrink: 0 }} /> : <AlertCircle size={14} style={{ marginTop: 1, flexShrink: 0 }} />}
            <span style={{ whiteSpace: "pre-wrap" }}>{msg.text}</span>
          </div>
        )}
      </Section>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{ height: "100%", overflow: "auto", padding: "24px" }}
    >
      <div style={{ maxWidth: "760px" }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            marginBottom: "24px",
          }}
        >
          <h1
            style={{
              fontSize: "22px",
              fontWeight: 700,
              color: "var(--color-text-primary)",
            }}
          >
            Settings
          </h1>
          <button
            className="btn btn-primary"
            onClick={handleSave}
            disabled={saving}
          >
            {saved ? (
              <>
                <CheckCircle size={14} /> Saved!
              </>
            ) : (
              <>
                <Save size={14} /> {saving ? "Saving..." : "Save Changes"}
              </>
            )}
          </button>
        </div>

        <Section icon={Mail} title="Email Configuration">
          <Field label="Gmail Email">
            <input
              className="input"
              type="email"
              value={form.gmail_email}
              onChange={(e) => update("gmail_email", e.target.value)}
              placeholder="your-email@gmail.com"
            />
          </Field>
          <Field label="Gmail App Password">
            <input
              className="input"
              type="password"
              value={form.gmail_app_password}
              onChange={(e) => update("gmail_app_password", e.target.value)}
              placeholder="••••••••••••••••"
            />
          </Field>
          <p style={{ fontSize: "11px", color: "var(--color-text-muted)" }}>
            Use a Gmail App Password, not your main password. Google Account →
            Security → App passwords.
          </p>
        </Section>

        <Section icon={Clock} title="Sending Limits & Delays">
          <Field label="Daily Send Limit">
            <input
              className="input"
              type="number"
              value={form.daily_send_limit}
              onChange={(e) =>
                update("daily_send_limit", parseInt(e.target.value) || 0)
              }
            />
          </Field>
          <div style={{ display: "flex", gap: "12px" }}>
            <Field label="Min Delay (sec)">
              <input
                className="input"
                type="number"
                value={form.min_send_delay_sec}
                onChange={(e) =>
                  update("min_send_delay_sec", parseInt(e.target.value) || 0)
                }
              />
            </Field>
            <Field label="Max Delay (sec)">
              <input
                className="input"
                type="number"
                value={form.max_send_delay_sec}
                onChange={(e) =>
                  update("max_send_delay_sec", parseInt(e.target.value) || 0)
                }
              />
            </Field>
          </div>
          <div style={{ display: "flex", gap: "12px" }}>
            <Field label="Min Scrape Delay (sec)">
              <input
                className="input"
                type="number"
                value={form.min_scrape_delay_sec}
                onChange={(e) =>
                  update("min_scrape_delay_sec", parseInt(e.target.value) || 0)
                }
              />
            </Field>
            <Field label="Max Scrape Delay (sec)">
              <input
                className="input"
                type="number"
                value={form.max_scrape_delay_sec}
                onChange={(e) =>
                  update("max_scrape_delay_sec", parseInt(e.target.value) || 0)
                }
              />
            </Field>
          </div>
          <Field label="Brave Search API key (finds more dev shops — free)">
            <input
              className="input"
              type="password"
              value={form.brave_api_key}
              onChange={(e) => update("brave_api_key", e.target.value)}
              placeholder="Free at brave.com/search/api — leave blank to use only the map sources"
            />
          </Field>

          {/* Auto-send: when checked, the pipeline starts bulk send the
              moment drafts are written — no manual approval step. */}
          <label
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: "10px",
              padding: "12px",
              borderRadius: "var(--radius-md)",
              border: "1px solid var(--color-surface-300)",
              background: form.auto_send_enabled
                ? "rgba(168, 85, 247, 0.08)"
                : "transparent",
              cursor: "pointer",
              marginTop: "4px",
            }}
          >
            <input
              type="checkbox"
              checked={form.auto_send_enabled}
              onChange={(e) => update("auto_send_enabled", e.target.checked)}
              style={{
                marginTop: "3px",
                accentColor: "var(--color-brand-500)",
              }}
            />
            <div style={{ flex: 1 }}>
              <div
                style={{
                  fontSize: "13px",
                  fontWeight: 500,
                  color: "var(--color-text-primary)",
                }}
              >
                Auto-send emails to all leads
              </div>
              <div
                style={{
                  fontSize: "11px",
                  color: "var(--color-text-muted)",
                  marginTop: "2px",
                }}
              >
                When ON: pipeline automatically sends to every lead the moment
                drafts are written — no test email, no approval step. Off by
                default to protect against accidental blasts. Daily Send Limit
                and delays still apply.
              </div>
            </div>
          </label>
        </Section>

        <Section icon={Repeat} title="Follow-up Sequences">
          <p
            style={{
              fontSize: 12,
              color: "var(--color-text-tertiary)",
              margin: "0 0 4px",
            }}
          >
            The first email earns ~58% of replies; follow-ups bring the other
            ~42%. When ON, every lead you email is auto-enrolled in a sequence —
            EluInstnt sends spaced follow-ups (a fresh angle each touch, threaded
            into the original email) and stops the moment they reply. Reuses the
            Daily Send Limit and delays above.
          </p>

          <label
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: "10px",
              padding: "12px",
              borderRadius: "var(--radius-md)",
              border: "1px solid var(--color-surface-300)",
              background: form.followups_enabled
                ? "rgba(168, 85, 247, 0.08)"
                : "transparent",
              cursor: "pointer",
            }}
          >
            <input
              type="checkbox"
              checked={form.followups_enabled}
              onChange={(e) => update("followups_enabled", e.target.checked)}
              style={{ marginTop: "3px", accentColor: "var(--color-brand-500)" }}
            />
            <div style={{ flex: 1 }}>
              <div
                style={{
                  fontSize: "13px",
                  fontWeight: 500,
                  color: "var(--color-text-primary)",
                }}
              >
                Auto-send follow-ups
              </div>
              <div
                style={{
                  fontSize: "11px",
                  color: "var(--color-text-muted)",
                  marginTop: "2px",
                }}
              >
                Already-enrolled leads keep their sequence even if you turn this
                off; new sends just won't be enrolled.
              </div>
            </div>
          </label>

          <div style={{ display: "flex", gap: "12px", marginTop: "4px" }}>
            <Field label="Total touches (incl. first)">
              <input
                className="input"
                type="number"
                min={1}
                max={10}
                value={form.followup_max_steps}
                onChange={(e) =>
                  update(
                    "followup_max_steps",
                    Math.max(1, parseInt(e.target.value) || 1),
                  )
                }
              />
            </Field>
            <Field label="Gap days between touches">
              <input
                className="input"
                type="text"
                value={(form.followup_gap_days || []).join(", ")}
                onChange={(e) =>
                  update(
                    "followup_gap_days",
                    e.target.value
                      .split(",")
                      .map((x) => parseInt(x.trim(), 10))
                      .filter((n) => Number.isFinite(n) && n > 0),
                  )
                }
                placeholder="3, 4, 7"
              />
            </Field>
          </div>
          <p style={{ fontSize: "11px", color: "var(--color-text-muted)", margin: 0 }}>
            Gaps apply in order: e.g. “3, 4, 7” = touch 2 after 3 days, touch 3
            four days later, touch 4 seven days after that. The last gap repeats
            if you have more touches than gaps.
          </p>

          <div style={{ display: "flex", gap: "12px" }}>
            <Field label="Send window — start hour (0-23)">
              <input
                className="input"
                type="number"
                min={0}
                max={23}
                value={form.followup_window_start_hour}
                onChange={(e) =>
                  update(
                    "followup_window_start_hour",
                    Math.min(23, Math.max(0, parseInt(e.target.value) || 0)),
                  )
                }
              />
            </Field>
            <Field label="Send window — end hour (0-23)">
              <input
                className="input"
                type="number"
                min={0}
                max={23}
                value={form.followup_window_end_hour}
                onChange={(e) =>
                  update(
                    "followup_window_end_hour",
                    Math.min(23, Math.max(0, parseInt(e.target.value) || 0)),
                  )
                }
              />
            </Field>
          </div>
          <p style={{ fontSize: "11px", color: "var(--color-text-muted)", margin: 0 }}>
            Follow-ups only go out during this local-time window (mid-morning
            lands best). The initial email is unaffected.
          </p>
        </Section>

        <InboxHealthSection />

        <Section icon={Sparkles} title="Email Writer LLM">
          <p
            style={{
              fontSize: 12,
              color: "var(--color-text-tertiary)",
              margin: 0,
            }}
          >
            Choose which model writes your cold emails.{" "}
            <strong>Claude Code (Opus)</strong> is the best: it writes via your
            Claude subscription (no API key, $0 per email) and needs the{" "}
            <code>claude</code> CLI signed in on this Mac. Claude/Gemini (cloud)
            also write well but bill per email; Ollama (local) is free and
            private. Switching takes effect on the next pipeline run.
          </p>

          <div style={{ display: "flex", gap: 12 }}>
            <Field label="Provider">
              <select
                className="input"
                value={writerLLM.provider}
                onChange={(e) => {
                  const provider = e.target.value;
                  // When switching providers, snap to a sensible default model
                  // for that provider so we never end up with a Claude provider
                  // pointing at an Ollama tag (or vice versa).
                  const defaultModel =
                    DEFAULT_MODEL_BY_PROVIDER[provider] || "qwen2.5:7b";
                  saveWriterLLM({ provider, model: defaultModel });
                }}
                disabled={writerLLMSaving}
              >
                <option value="claude_code">
                  ⭐ Claude Code · Opus (subscription · free)
                </option>
                <option value="claude">🟣 Claude (cloud · API key)</option>
                <option value="gemini">🔵 Gemini (cloud)</option>
                <option value="ollama">🟢 Ollama (local · free)</option>
              </select>
            </Field>

            <Field label="Model">
              <select
                className="input"
                value={writerLLM.model}
                onChange={(e) => saveWriterLLM({ model: e.target.value })}
                disabled={writerLLMSaving}
              >
                {(MODELS_BY_PROVIDER[writerLLM.provider] || OLLAMA_MODELS).map(
                  (m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ),
                )}
              </select>
            </Field>
          </div>

          {/* Cost / model hint card */}
          {(() => {
            const list =
              MODELS_BY_PROVIDER[writerLLM.provider] || OLLAMA_MODELS;
            const current = list.find((m) => m.id === writerLLM.model);
            const isCloud =
              writerLLM.provider === "claude" || writerLLM.provider === "gemini";
            return (
              <div
                style={{
                  padding: "10px 12px",
                  borderRadius: "var(--radius-md)",
                  background:
                    writerLLM.provider === "claude" ||
                    writerLLM.provider === "claude_code"
                      ? "rgba(168, 85, 247, 0.08)"
                      : writerLLM.provider === "gemini"
                        ? "rgba(59, 130, 246, 0.08)"
                        : "rgba(34, 197, 94, 0.08)",
                  border: "1px solid var(--color-surface-300)",
                  fontSize: 12,
                  color: "var(--color-text-secondary)",
                }}
              >
                <div
                  style={{
                    fontWeight: 500,
                    color: "var(--color-text-primary)",
                  }}
                >
                  {current?.label || writerLLM.model}
                </div>
                <div style={{ marginTop: 2 }}>
                  {current?.hint ||
                    (writerLLM.provider === "claude_code"
                      ? "Your Claude subscription via the local `claude` CLI · no API key"
                      : writerLLM.provider === "claude"
                        ? "Cloud-hosted by Anthropic"
                        : writerLLM.provider === "gemini"
                          ? "Cloud-hosted by Google"
                          : "Local — runs on your Mac")}
                </div>
                {writerLLM.provider === "claude_code" && (
                  <div
                    style={{
                      marginTop: 6,
                      fontSize: 11,
                      color: "var(--color-text-muted)",
                    }}
                  >
                    No API key needed. Make sure the <code>claude</code> CLI is
                    installed and signed in (run <code>claude</code> once in a
                    terminal). Falls back to Ollama if it isn't reachable.
                  </div>
                )}
                {isCloud && (
                  <div
                    style={{
                      marginTop: 6,
                      fontSize: 11,
                      color: "var(--color-text-muted)",
                    }}
                  >
                    Set the API key below. Falls back to Ollama automatically if
                    the provider is unreachable or the monthly budget cap is hit.
                  </div>
                )}
              </div>
            );
          })()}

          {/* API key + connection test for the selected cloud provider */}
          {(writerLLM.provider === "claude" || writerLLM.provider === "gemini") && (
            <ProviderKeyPanel provider={writerLLM.provider} />
          )}

          {/* Deep web research — the strategist researches each lead live on
              the internet to find the strongest, dated hook before writing.
              Needs Claude Code; slower per lead. */}
          <label
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: 10,
              marginTop: 12,
              cursor: "pointer",
            }}
          >
            <input
              type="checkbox"
              checked={deepResearch}
              onChange={async (e) => {
                const v = e.target.checked;
                setDeepResearch(v);
                try {
                  await updateSetting("outreach_deep_research", v);
                } catch {
                  setDeepResearch(!v);
                }
              }}
              style={{ marginTop: 3 }}
            />
            <div>
              <div
                style={{
                  fontSize: 13,
                  fontWeight: 600,
                  color: "var(--color-text-primary)",
                }}
              >
                Deep web research per lead (Claude Code)
              </div>
              <div style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
                Before writing, research each lead live on the internet (recent
                news, hiring, reviews, positioning) to pick the sharpest angle.
                Best with the Claude Code engine. Slower per lead — leave off for
                fast bulk runs, on for high-value leads.
              </div>
            </div>
          </label>

          {writerLLMSaving && (
            <div style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
              Saving…
            </div>
          )}
        </Section>

        <CrmSheetSyncSection />

        {/* AI Usage dashboard — sits as its own top-level section so the
            spend/calls/breakdown is visible at a glance, not nested inside
            another section's card. */}
        <AiUsageSection />

        <Section icon={Brain} title="AI Configuration">
          <Field
            label="Preferred Ollama Model"
            hint="Used if it's pulled locally. For dramatically better emails, run: ollama pull qwen2.5:7b"
          >
            <input
              className="input"
              value={form.ollama_preferred_model}
              onChange={(e) => update("ollama_preferred_model", e.target.value)}
              placeholder="qwen2.5:7b"
            />
          </Field>
          <Field
            label="Fallback Ollama Model"
            hint="Used when the preferred model isn't pulled. Keep a small model here (llama3.2:3b fits on 8GB)."
          >
            <input
              className="input"
              value={form.ollama_model_fallback}
              onChange={(e) => update("ollama_model_fallback", e.target.value)}
              placeholder="llama3.2:3b"
            />
          </Field>
          <Field
            label="Legacy `ollama_model` (kept for backwards-compat)"
            hint="Other modules (Quirlbot) still read this. Usually matches the fallback model."
          >
            <input
              className="input"
              value={form.ollama_model}
              onChange={(e) => update("ollama_model", e.target.value)}
              placeholder="llama3.2:3b"
            />
          </Field>
          <Field label="Referral commission for design-agency partners (%)">
            <input
              className="input"
              type="number"
              value={form.referral_commission_rate}
              onChange={(e) =>
                update(
                  "referral_commission_rate",
                  parseInt(e.target.value) || 0,
                )
              }
            />
          </Field>
        </Section>

        <Section icon={Sparkles} title="Case-study proof (real numbers)">
          <p
            style={{
              fontSize: "12px",
              color: "var(--color-text-tertiary)",
              margin: 0,
            }}
          >
            The writer never invents statistics, so add REAL results here and it can
            cite one in the email (e.g. <em>"cut checkout drop-off 22%"</em>). One
            concrete number outperforms any amount of generic prose. Leave empty to
            fall back to project names.
          </p>
          <ProofMetricsEditor initial={settings.proof_metrics} />
        </Section>

        <Section icon={Trophy} title="Winning Examples (writer's memory)">
          <p
            style={{
              fontSize: "12px",
              color: "var(--color-text-tertiary)",
              margin: 0,
            }}
          >
            Every email that gets a reply is copied here automatically. The
            writer feeds the three most recent winners for a given business type
            into the LLM as few-shot examples — so the more replies you get, the
            more the writer sounds like
            <em> your</em> winners.
          </p>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input
              className="input"
              placeholder="filter by business_type (optional — e.g. design agency)"
              value={winnerFilter}
              onChange={(e) => setWinnerFilter(e.target.value)}
              style={{ flex: 1 }}
            />
            <button
              className="btn btn-secondary"
              onClick={loadWinners}
              disabled={winnersLoading}
            >
              <RefreshCw size={14} /> {winnersLoading ? "Loading…" : "Refresh"}
            </button>
          </div>

          {winners.length === 0 && !winnersLoading && (
            <div
              style={{
                fontSize: 12,
                color: "var(--color-text-muted)",
                padding: "20px 0",
                textAlign: "center",
                fontStyle: "italic",
              }}
            >
              No winning examples yet. The first reply you receive will land
              here.
            </div>
          )}

          {winners.map((w) => (
            <div
              key={w.id}
              style={{
                border: "1px solid var(--color-surface-300)",
                borderRadius: "var(--radius-md)",
                padding: "12px",
                background: "var(--color-surface-150)",
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  marginBottom: 8,
                }}
              >
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div
                    style={{
                      fontSize: 13,
                      fontWeight: 600,
                      color: "var(--color-text-primary)",
                      whiteSpace: "nowrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {w.subject || "(no subject)"}
                  </div>
                  <div
                    style={{
                      fontSize: 11,
                      color: "var(--color-text-tertiary)",
                      marginTop: 2,
                    }}
                  >
                    {w.business_type} · stored{" "}
                    {w.stored_at ? new Date(w.stored_at).toLocaleString() : ""}
                    {w.reply_sentiment
                      ? ` · sentiment: ${w.reply_sentiment}`
                      : ""}
                  </div>
                </div>
                <button
                  className="btn btn-secondary"
                  onClick={() => handleDeleteWinner(w.id)}
                  title="Remove from writer's memory"
                  style={{ padding: "4px 8px" }}
                >
                  <Trash2 size={14} />
                </button>
              </div>
              <pre
                style={{
                  margin: 0,
                  fontSize: 12,
                  lineHeight: 1.5,
                  color: "var(--color-text-secondary)",
                  whiteSpace: "pre-wrap",
                  fontFamily: "var(--font-sans)",
                  maxHeight: 180,
                  overflow: "auto",
                }}
              >
                {w.body}
              </pre>
            </div>
          ))}
        </Section>

        <Section icon={Database} title="Database">
          <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
            <button className="btn btn-secondary" onClick={handleDbTest}>
              Test Connection
            </button>
            {dbStatus === "testing" && (
              <span
                style={{ fontSize: "12px", color: "var(--color-text-muted)" }}
              >
                Testing...
              </span>
            )}
            {dbStatus === "connected" && (
              <span
                style={{
                  fontSize: "12px",
                  color: "var(--color-accent-green)",
                  display: "flex",
                  alignItems: "center",
                  gap: "4px",
                }}
              >
                <CheckCircle size={14} /> Connected
              </span>
            )}
            {dbStatus === "error" && (
              <span
                style={{
                  fontSize: "12px",
                  color: "var(--color-accent-red)",
                  display: "flex",
                  alignItems: "center",
                  gap: "4px",
                }}
              >
                <AlertCircle size={14} /> Failed
              </span>
            )}
          </div>
        </Section>

        <Section icon={ShieldCheck} title="Backup & Restore">
          <p style={{ fontSize: "12px", color: "var(--color-text-secondary)", margin: 0, lineHeight: 1.6 }}>
            Export a full backup of the entire database (every lead, post, setting) to a
            single file, or restore from one. API keys inside the backup stay encrypted —
            the master key lives only on this machine and is never included, so the file is
            safe to store elsewhere.
          </p>

          {backupTools && !backupTools.pg_dump && (
            <div style={{ fontSize: "12px", color: "var(--color-accent-amber)", display: "flex", alignItems: "center", gap: "6px" }}>
              <AlertCircle size={14} /> PostgreSQL tools (pg_dump/pg_restore) weren&apos;t found on this machine — backup is unavailable.
            </div>
          )}

          <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center" }}>
            <button
              className="btn btn-primary"
              onClick={handleExportBackup}
              disabled={backupBusy || restoreBusy || (backupTools && !backupTools.pg_dump)}
            >
              <HardDriveDownload size={14} /> {backupBusy ? "Exporting…" : "Export backup"}
            </button>

            <label
              className="btn btn-secondary"
              style={{
                cursor: restoreBusy || backupBusy ? "default" : "pointer",
                opacity: restoreBusy || backupBusy || (backupTools && !backupTools.pg_restore) ? 0.6 : 1,
              }}
            >
              <HardDriveUpload size={14} /> {restoreBusy ? "Restoring…" : "Import backup"}
              <input
                type="file"
                accept=".dump,application/octet-stream"
                onChange={handleImportBackup}
                disabled={restoreBusy || backupBusy || (backupTools && !backupTools.pg_restore)}
                style={{ display: "none" }}
              />
            </label>

            {backupTools?.target && (
              <span style={{ fontSize: "11px", color: "var(--color-text-muted)", marginLeft: "auto" }}>
                Target DB: {backupTools.target}
              </span>
            )}
          </div>

          {backupMsg && (
            <div
              style={{
                fontSize: "12px",
                display: "flex",
                alignItems: "center",
                gap: "6px",
                color:
                  backupMsg.kind === "ok"
                    ? "var(--color-accent-green)"
                    : "var(--color-accent-red)",
              }}
            >
              {backupMsg.kind === "ok" ? <CheckCircle size={14} /> : <AlertCircle size={14} />}
              {backupMsg.text}
            </div>
          )}

          <div style={{ fontSize: "11px", color: "var(--color-text-muted)", display: "flex", alignItems: "flex-start", gap: "6px" }}>
            <AlertCircle size={13} style={{ flexShrink: 0, marginTop: "1px" }} />
            Importing replaces ALL current data. Restart the app after a restore.
          </div>

          {/* Encryption master key — back it up separately from the DB. */}
          <div style={{ borderTop: "1px solid var(--color-surface-300)", paddingTop: "14px", marginTop: "2px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "6px", marginBottom: "8px" }}>
              <KeyRound size={14} style={{ color: "var(--color-brand-500)" }} />
              <span style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>
                Encryption key
              </span>
              {keyStatus && (
                <span style={{ fontSize: "11px", color: "var(--color-text-muted)", marginLeft: "auto" }}>
                  {keyStatus.has_key ? `present (${keyStatus.source})` : "not set yet"}
                </span>
              )}
            </div>
            <p style={{ fontSize: "12px", color: "var(--color-text-secondary)", margin: "0 0 10px", lineHeight: 1.6 }}>
              This key decrypts the API keys inside a backup. It lives only on this machine.
              Save a copy somewhere safe — without it, a backup restored on another machine
              can&apos;t recover the stored API keys (you&apos;d just re-enter them).
            </p>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center" }}>
              <button className="btn btn-secondary" onClick={handleExportKey} disabled={keyBusy}>
                <HardDriveDownload size={14} /> Export encryption key
              </button>
              <label
                className="btn btn-secondary"
                style={{ cursor: keyBusy ? "default" : "pointer", opacity: keyBusy ? 0.6 : 1 }}
              >
                <HardDriveUpload size={14} /> Import encryption key
                <input
                  type="file"
                  accept=".key,application/octet-stream"
                  onChange={handleImportKey}
                  disabled={keyBusy}
                  style={{ display: "none" }}
                />
              </label>
            </div>
          </div>
        </Section>
      </div>
    </motion.div>
  );
}

/**
 * Editor for operator-entered case-study proof metrics. Persists a JSON list of
 * {project, metric} rows under the `proof_metrics` setting; the writer injects one
 * real number into the cold email instead of vague prose.
 */
function parseProofRows(initial) {
  if (Array.isArray(initial)) return initial;
  if (typeof initial === "string") {
    try {
      const v = JSON.parse(initial);
      return Array.isArray(v) ? v : [];
    } catch {
      return [];
    }
  }
  return [];
}

function ProofMetricsEditor({ initial }) {
  const [rows, setRows] = useState(() => parseProofRows(initial));
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  // Sync once the async settings load delivers the stored value.
  useEffect(() => {
    setRows(parseProofRows(initial));
  }, [initial]);

  const setRow = (i, key, val) =>
    setRows((rs) => rs.map((r, idx) => (idx === i ? { ...r, [key]: val } : r)));
  const addRow = () => setRows((rs) => [...rs, { project: "", metric: "" }]);
  const removeRow = (i) => setRows((rs) => rs.filter((_, idx) => idx !== i));

  const save = async () => {
    setSaving(true);
    try {
      const clean = rows
        .map((r) => ({ project: (r.project || "").trim(), metric: (r.metric || "").trim() }))
        .filter((r) => r.metric);
      await updateSetting("proof_metrics", JSON.stringify(clean));
      setRows(clean);
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch {
      /* ignore */
    }
    setSaving(false);
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 4 }}>
      {rows.length === 0 && (
        <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>
          No metrics yet. Add one real, specific result.
        </div>
      )}
      {rows.map((r, i) => (
        <div key={i} style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <input
            value={r.project || ""}
            onChange={(e) => setRow(i, "project", e.target.value)}
            placeholder="Project / client (optional)"
            style={{ flex: "0 0 34%" }}
          />
          <input
            value={r.metric || ""}
            onChange={(e) => setRow(i, "metric", e.target.value)}
            placeholder="Real result, e.g. cut checkout drop-off 22%"
            style={{ flex: 1 }}
          />
          <button
            className="btn btn-ghost"
            onClick={() => removeRow(i)}
            title="Remove"
            style={{ padding: "6px 10px" }}
          >
            ✕
          </button>
        </div>
      ))}
      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <button className="btn btn-ghost" onClick={addRow}>
          + Add metric
        </button>
        <button className="btn btn-primary" onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save proof"}
        </button>
        {saved && (
          <span style={{ color: "#22c55e", fontSize: 13 }}>Saved</span>
        )}
      </div>
    </div>
  );
}
