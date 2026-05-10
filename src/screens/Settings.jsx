/**
 * EluInstnt — Settings Screen
 * Email credentials, daily limits, delays, Email Writer LLM picker,
 * Ollama config, AI Usage dashboard, Winning Examples memory, DB test.
 */

import { useState, useEffect } from "react";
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
} from "../api/client.js";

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
    ollama_model: "llama3.2:latest",
    ollama_preferred_model: "qwen2.5:7b",
    ollama_model_fallback: "llama3.2:latest",
    referral_commission_rate: 15,
    tracking_enabled: true,
    auto_send_enabled: false,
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
      id: "claude-opus-4-7",
      label: "Opus 4.7 — best quality",
      hint: "~$30/mo at 100/day · slower",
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

  useEffect(() => {
    (async () => {
      try {
        const data = await getSettings();
        const s = data.settings || {};
        setSettings(s);
        setForm((prev) => ({
          ...prev,
          daily_send_limit: s.daily_send_limit ?? 100,
          min_send_delay_sec: s.min_send_delay_sec ?? 60,
          max_send_delay_sec: s.max_send_delay_sec ?? 120,
          min_scrape_delay_sec: s.min_scrape_delay_sec ?? 2,
          max_scrape_delay_sec: s.max_scrape_delay_sec ?? 5,
          ollama_model: s.ollama_model ?? "llama3.2:latest",
          ollama_preferred_model: s.ollama_preferred_model ?? "qwen2.5:7b",
          ollama_model_fallback: s.ollama_model_fallback ?? "llama3.2:latest",
          referral_commission_rate: s.referral_commission_rate ?? 15,
          tracking_enabled: s.tracking_enabled ?? true,
          auto_send_enabled: s.auto_send_enabled ?? false,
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

        <Section icon={Sparkles} title="Email Writer LLM">
          <p
            style={{
              fontSize: 12,
              color: "var(--color-text-tertiary)",
              margin: 0,
            }}
          >
            Choose which model writes your cold emails. Claude (cloud) writes
            noticeably better emails; Ollama (local) is free and private.
            Switching takes effect on the next pipeline run.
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
                    provider === "claude" ? "claude-sonnet-4-6" : "qwen2.5:7b";
                  saveWriterLLM({ provider, model: defaultModel });
                }}
                disabled={writerLLMSaving}
              >
                <option value="claude">🟣 Claude (cloud)</option>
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
                {(writerLLM.provider === "claude"
                  ? CLAUDE_MODELS
                  : OLLAMA_MODELS
                ).map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          {/* Cost / model hint card */}
          {(() => {
            const list =
              writerLLM.provider === "claude" ? CLAUDE_MODELS : OLLAMA_MODELS;
            const current = list.find((m) => m.id === writerLLM.model);
            return (
              <div
                style={{
                  padding: "10px 12px",
                  borderRadius: "var(--radius-md)",
                  background:
                    writerLLM.provider === "claude"
                      ? "rgba(168, 85, 247, 0.08)"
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
                    (writerLLM.provider === "claude"
                      ? "Cloud-hosted by Anthropic"
                      : "Local — runs on your Mac")}
                </div>
                {writerLLM.provider === "claude" && (
                  <div
                    style={{
                      marginTop: 6,
                      fontSize: 11,
                      color: "var(--color-text-muted)",
                    }}
                  >
                    Requires <code>ANTHROPIC_API_KEY</code> in <code>.env</code>
                    . Falls back to Ollama automatically if Claude is
                    unreachable or the monthly budget cap is hit.
                  </div>
                )}
              </div>
            );
          })()}

          {writerLLMSaving && (
            <div style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
              Saving…
            </div>
          )}
        </Section>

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
      </div>
    </motion.div>
  );
}
