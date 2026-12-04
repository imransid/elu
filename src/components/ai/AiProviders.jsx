/**
 * EluInstnt — AI provider configuration (Settings → AI configuration)
 * ====================================================================
 * One collapsible card per provider: Google Gemini, Anthropic API, Claude Code
 * CLI and Ollama. Keys are entered once here (verified, then stored encrypted
 * on the backend) and every module uses them — no module asks again.
 */

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  AudioLines,
  Bot,
  CheckCircle2,
  ChevronRight,
  Cpu,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  Sparkles,
  Terminal,
  Trash2,
  XCircle,
} from "lucide-react";
import {
  aiErrorText,
  getClaudeModels,
  getGeminiModels,
  removeClaudeKey,
  removeGeminiKey,
  saveClaudeCodeConfig,
  saveClaudeKey,
  saveGeminiConfig,
  saveGeminiKey,
  testClaude,
  testClaudeCode,
  testGemini,
  testGeminiAudio,
} from "../../api/client.js";
import { useConfirm } from "../ConfirmDialog.jsx";
import Segmented from "../Segmented.jsx";
import { Field } from "../SettingsSection.jsx";

// ---------------------------------------------------------------------------
// Small shared pieces
// ---------------------------------------------------------------------------

export function timeAgo(iso) {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return null;
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function fmtWait(sec) {
  if (!sec) return "";
  if (sec < 90) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${Math.round(sec / 60)} min`;
  const h = Math.floor(sec / 3600);
  const m = Math.round((sec % 3600) / 60);
  return m ? `${h}h ${m}m` : `${h}h`;
}

export function Chip({ tone = "", plain = false, children, title }) {
  return (
    <span className={`ai-chip${tone ? ` is-${tone}` : ""}${plain ? " is-plain" : ""}`} title={title}>
      {children}
    </span>
  );
}

export function Msg({ msg }) {
  if (!msg) return null;
  const Icon = msg.tone === "ok" ? CheckCircle2 : msg.tone === "err" ? XCircle : AlertTriangle;
  return (
    <div className={`ai-msg is-${msg.tone || "warn"}`} role={msg.tone === "err" ? "alert" : "status"}>
      <Icon size={15} />
      <span>{msg.text}</span>
    </div>
  );
}

function Spin() {
  return <Loader2 size={14} className="ai-spin" />;
}

export function ProviderCard({ icon: Icon, title, subtitle, status, defaultOpen = false, children }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className={`ai-card${open ? " is-open" : ""}`}>
      <button type="button" className="ai-card-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span className="ai-card-icon">
          <Icon size={16} />
        </span>
        <span style={{ flex: 1, minWidth: 0 }}>
          {title}
          {subtitle && <span className="ai-card-sub">{subtitle}</span>}
        </span>
        {status}
        <ChevronRight size={16} className="ai-card-chevron" />
      </button>
      {open && <div className="ai-card-body">{children}</div>}
    </div>
  );
}

function KeyInput({ value, onChange, placeholder, onEnter, label }) {
  const [show, setShow] = useState(false);
  return (
    <div className="ai-key-input">
      <input
        className="input"
        type={show ? "text" : "password"}
        value={value}
        autoComplete="off"
        spellCheck={false}
        aria-label={label}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && value.trim() && onEnter?.()}
      />
      <button
        type="button"
        className="icon-btn"
        onClick={() => setShow((s) => !s)}
        aria-label={show ? "Hide key" : "Show key"}
        title={show ? "Hide key" : "Show key"}
      >
        {show ? <EyeOff size={14} /> : <Eye size={14} />}
      </button>
    </div>
  );
}

/** Save / test / remove for one provider's key. */
function KeyManager({ provider, label, hasKey, maskedKey, placeholder, onSave, onRemove, onTest, onChanged, extra }) {
  const confirm = useConfirm();
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(null); // save | test | remove
  const [msg, setMsg] = useState(null);

  const run = async (kind, fn) => {
    setBusy(kind);
    setMsg(null);
    try {
      const res = await fn();
      if (kind === "save") setValue("");
      if (res?.detail) setMsg({ tone: res.ok === false ? "err" : res.verified === false ? "warn" : "ok", text: res.detail });
      await onChanged?.();
    } catch (e) {
      setMsg({ tone: "err", text: aiErrorText(e) });
    }
    setBusy(null);
  };

  const remove = async () => {
    const ok = await confirm({
      title: `Remove the ${label}?`,
      message: "Modules that use this provider will stop working until a new key is added.",
      confirmLabel: "Remove key",
      tone: "danger",
    });
    if (ok) run("remove", onRemove);
  };

  return (
    <Field label={label}>
      <div className="ai-key-row">
        <KeyInput
          value={value}
          onChange={setValue}
          label={label}
          onEnter={() => run("save", () => onSave(value.trim()))}
          placeholder={hasKey ? `Saved (${maskedKey}). Paste a new key to replace it.` : placeholder}
        />
        <button
          type="button"
          className="btn btn-primary"
          disabled={!value.trim() || !!busy}
          onClick={() => run("save", () => onSave(value.trim()))}
        >
          {busy === "save" ? <Spin /> : <KeyRound size={14} />} {hasKey ? "Update key" : "Save key"}
        </button>
        <button type="button" className="btn btn-secondary" disabled={!hasKey || !!busy} onClick={() => run("test", onTest)}>
          {busy === "test" ? <Spin /> : <RefreshCw size={14} />} Test connection
        </button>
        {hasKey && (
          <button
            type="button"
            className="icon-btn is-danger"
            disabled={!!busy}
            onClick={remove}
            aria-label={`Remove ${label}`}
            title="Remove key"
          >
            {busy === "remove" ? <Spin /> : <Trash2 size={14} />}
          </button>
        )}
      </div>
      {extra}
      <Msg msg={msg} />
      <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
        Verified before saving, stored encrypted, and shared by every {provider} module. The full key is never shown again.
      </span>
    </Field>
  );
}

// ---------------------------------------------------------------------------
// Google Gemini
// ---------------------------------------------------------------------------

function GeminiCard({ g, reload }) {
  const [models, setModels] = useState(null);
  const [modelsMsg, setModelsMsg] = useState(null);
  const [busy, setBusy] = useState(null); // models | audio | tier | default | quotas
  const [audioModel, setAudioModel] = useState(g.default_model);
  const [audioMsg, setAudioMsg] = useState(null);
  const [quotaDraft, setQuotaDraft] = useState(() => Object.entries(g.quotas || {}).map(([model, q]) => ({ model, ...q })));
  const [quotaMsg, setQuotaMsg] = useState(null);
  const [newModel, setNewModel] = useState("");
  const [cap, setCap] = useState(g.monthly_cap_usd);

  const loadModels = useCallback(
    async (refresh) => {
      if (!g.has_key && refresh) return;
      setBusy(refresh ? "models" : null);
      try {
        setModels(await getGeminiModels(refresh));
        setModelsMsg(null);
      } catch (e) {
        setModelsMsg({ tone: "err", text: aiErrorText(e) });
      }
      setBusy(null);
    },
    [g.has_key],
  );

  useEffect(() => {
    if (g.has_key) loadModels(false);
  }, [g.has_key, loadModels]);

  useEffect(() => {
    setQuotaDraft(Object.entries(g.quotas || {}).map(([model, q]) => ({ model, ...q })));
  }, [g.quotas]);

  const textModels = (models?.models || []).filter((m) => m.text);
  const selectable = textModels.filter((m) => m.selectable);
  const used = Object.fromEntries((g.quota_status || []).map((q) => [q.model, q]));

  const save = async (kind, patch, setMsg) => {
    setBusy(kind);
    setMsg?.(null);
    try {
      await saveGeminiConfig(patch);
      await reload();
      await loadModels(false);
      setMsg?.({ tone: "ok", text: "Saved." });
    } catch (e) {
      setMsg?.({ tone: "err", text: aiErrorText(e) });
    }
    setBusy(null);
  };

  const testAudio = async () => {
    setBusy("audio");
    setAudioMsg(null);
    try {
      const r = await testGeminiAudio(audioModel);
      setAudioMsg(
        r.ok
          ? { tone: "ok", text: `${r.model} can listen to audio (${(r.duration_ms / 1000).toFixed(1)}s). ${r.detail}` }
          : { tone: "err", text: r.error?.message || r.detail },
      );
      await loadModels(false);
    } catch (e) {
      setAudioMsg({ tone: "err", text: aiErrorText(e) });
    }
    setBusy(null);
  };

  const paused = (g.paused || [])[0];
  const status = !g.has_key ? (
    <Chip tone="err">No key</Chip>
  ) : paused ? (
    <Chip tone="warn">Paused</Chip>
  ) : g.last_ok_at ? (
    <Chip tone="ok">Connected</Chip>
  ) : (
    <Chip tone="brand">Key saved</Chip>
  );

  return (
    <ProviderCard
      icon={Sparkles}
      title="Google Gemini"
      subtitle={`${g.tier === "free" ? "Free tier" : "Paid tier"} · default ${g.default_model}`}
      status={status}
      defaultOpen
    >
      <div className="ai-kv">
        <span>
          Last successful connection: <b>{timeAgo(g.last_ok_at) || "never"}</b>
        </span>
        {g.key_source === "env" && (
          <span>
            Key source: <b>GEMINI_API_KEY in .env</b>
          </span>
        )}
        {models?.fetched_at && (
          <span>
            Model list: <b>{timeAgo(models.fetched_at)}</b>
            {models.stale ? " (cached — Google unreachable)" : ""}
          </span>
        )}
      </div>
      {paused && (
        <Msg msg={{ tone: "warn", text: `${paused.message} Retrying automatically in ${fmtWait(paused.seconds_left)}.` }} />
      )}

      <KeyManager
        provider="Gemini"
        label="Gemini API key"
        hasKey={g.has_key}
        maskedKey={g.masked_key}
        placeholder="Paste your key from aistudio.google.com/apikey"
        onSave={saveGeminiKey}
        onRemove={removeGeminiKey}
        onTest={testGemini}
        onChanged={async () => {
          await reload();
          await loadModels(false);
        }}
      />

      <Field
        label="Billing tier"
        hint={
          g.tier === "free"
            ? "Free tier: only models listed under Free-tier limits are ever used, and EluInstnt stays inside those limits. Billing is never turned on from here."
            : "Paid tier: Google bills per token. Costs shown in AI usage are estimates, not Google's invoice."
        }
      >
        <div style={{ maxWidth: 320 }}>
          <Segmented
            ariaLabel="Gemini billing tier"
            value={g.tier}
            onChange={(tier) => tier !== g.tier && save("tier", { tier })}
            options={[
              { value: "free", label: "Free tier" },
              { value: "paid", label: "Paid (billing on)" },
            ]}
            fill
          />
        </div>
      </Field>

      <div className="settings-grid">
        <Field label="Default model" hint="Used by modules set to Gemini unless they pick their own model.">
          <div className="ai-key-row">
            <select
              className="input"
              style={{ flex: 1, minWidth: 200 }}
              value={g.default_model}
              disabled={!models || busy === "default"}
              aria-label="Default Gemini model"
              onChange={(e) => save("default", { default_model: e.target.value })}
            >
              {!selectable.some((m) => m.id === g.default_model) && <option value={g.default_model}>{g.default_model}</option>}
              {selectable.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.display_name} ({m.id})
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => loadModels(true)}
              disabled={!g.has_key || busy === "models"}
              title="Fetch the model list from Google again"
            >
              {busy === "models" ? <Spin /> : <RefreshCw size={14} />} Refresh models
            </button>
          </div>
          <Msg msg={modelsMsg} />
        </Field>

        <Field
          label="Audio analysis check"
          hint="Sends a generated 1-second tone to the model and checks it can listen (uses 1 request)."
        >
          <div className="ai-key-row">
            <select
              className="input"
              style={{ flex: 1, minWidth: 180 }}
              value={audioModel}
              onChange={(e) => setAudioModel(e.target.value)}
              aria-label="Model to test with audio"
            >
              {!selectable.some((m) => m.id === audioModel) && <option value={audioModel}>{audioModel}</option>}
              {selectable.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.id}
                  {m.audio === "verified" ? " · audio ✓" : m.audio === "failed" ? " · no audio" : ""}
                </option>
              ))}
            </select>
            <button type="button" className="btn btn-secondary" onClick={testAudio} disabled={!g.has_key || busy === "audio"}>
              {busy === "audio" ? <Spin /> : <AudioLines size={14} />} Test audio analysis
            </button>
          </div>
          <Msg msg={audioMsg} />
        </Field>
      </div>

      <div>
        <div className="ai-sublabel" style={{ marginBottom: 6 }}>
          {g.tier === "free" ? "Free-tier limits (from your AI Studio quota page)" : "Rate limits"}
        </div>
        <div className="ai-table-wrap">
          <table className="ai-table">
            <thead>
              <tr>
                <th>Model</th>
                <th className="num">Requests / min</th>
                <th className="num">Tokens / min</th>
                <th className="num">Requests / day</th>
                <th className="num">Used today</th>
                <th aria-label="Remove" />
              </tr>
            </thead>
            <tbody>
              {quotaDraft.map((row, i) => {
                const u = used[row.model];
                const nonText = models && !textModels.some((m) => m.id === row.model);
                return (
                  <tr key={row.model}>
                    <td>
                      <span style={{ color: "var(--color-text-primary)", fontWeight: 500 }}>{row.model}</span>
                      {nonText && (
                        <span style={{ marginLeft: 6, fontSize: 11, color: "var(--color-text-muted)" }}>not a text model</span>
                      )}
                    </td>
                    {["rpm", "tpm", "rpd"].map((k) => (
                      <td key={k} className="num" style={{ width: 120 }}>
                        <input
                          className="input"
                          type="number"
                          min={0}
                          value={row[k]}
                          aria-label={`${row.model} ${k}`}
                          onChange={(e) =>
                            setQuotaDraft((d) =>
                              d.map((r, j) => (j === i ? { ...r, [k]: Math.max(0, parseInt(e.target.value, 10) || 0) } : r)),
                            )
                          }
                          style={{ width: "100%", textAlign: "right" }}
                        />
                      </td>
                    ))}
                    <td className="num">
                      {u ? `${u.used_today} / ${row.rpd}` : "—"}
                    </td>
                    <td style={{ width: 34 }}>
                      <button
                        type="button"
                        className="icon-btn is-danger"
                        aria-label={`Remove ${row.model} limits`}
                        title="Remove"
                        onClick={() => setQuotaDraft((d) => d.filter((_, j) => j !== i))}
                      >
                        <Trash2 size={13} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="ai-key-row" style={{ marginTop: 8 }}>
          <select
            className="input"
            style={{ flex: 1, minWidth: 200, maxWidth: 320 }}
            value={newModel}
            onChange={(e) => setNewModel(e.target.value)}
            aria-label="Model to add limits for"
          >
            <option value="">Add limits for another model…</option>
            {textModels
              .filter((m) => !quotaDraft.some((r) => r.model === m.id))
              .map((m) => (
                <option key={m.id} value={m.id}>
                  {m.id}
                </option>
              ))}
          </select>
          <button
            type="button"
            className="btn btn-secondary"
            disabled={!newModel}
            onClick={() => {
              setQuotaDraft((d) => [...d, { model: newModel, rpm: 5, tpm: 250000, rpd: 20 }]);
              setNewModel("");
            }}
          >
            <Plus size={14} /> Add
          </button>
          <span style={{ flex: 1 }} />
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy === "quotas"}
            onClick={() =>
              save(
                "quotas",
                { quotas: Object.fromEntries(quotaDraft.map(({ model, rpm, tpm, rpd }) => [model, { rpm, tpm, rpd }])) },
                setQuotaMsg,
              )
            }
          >
            {busy === "quotas" ? <Spin /> : null} Save limits
          </button>
        </div>
        <Msg msg={quotaMsg} />
        <p style={{ margin: "8px 0 0", fontSize: 11.5, color: "var(--color-text-muted)", lineHeight: 1.5 }}>
          EluInstnt queues requests to stay under these limits and counts today&apos;s requests itself (resets at
          midnight Pacific, like Google). Google&apos;s own counters are the source of truth — these numbers are your
          configured limits, not values read from your account.
        </p>
      </div>

      {g.tier === "paid" && (
        <Field label="Monthly budget cap (USD, estimated)" hint="Gemini pauses for the month once estimated spend reaches this.">
          <div className="ai-key-row">
            <input
              className="input"
              type="number"
              min={0}
              value={cap}
              onChange={(e) => setCap(e.target.value)}
              style={{ maxWidth: 160 }}
            />
            <button type="button" className="btn btn-secondary" onClick={() => save("cap", { monthly_cap_usd: Number(cap) || 0 })}>
              Save cap
            </button>
            <span style={{ fontSize: 12, color: "var(--color-text-muted)" }}>
              This month (estimate): ${Number(g.month_spend_usd || 0).toFixed(2)}
            </span>
          </div>
        </Field>
      )}
    </ProviderCard>
  );
}

// ---------------------------------------------------------------------------
// Anthropic API
// ---------------------------------------------------------------------------

function ClaudeApiCard({ c, reload }) {
  const [models, setModels] = useState(null);
  useEffect(() => {
    getClaudeModels()
      .then(setModels)
      .catch(() => setModels(null));
  }, [c.has_key]);
  const paused = (c.paused || [])[0];
  return (
    <ProviderCard
      icon={Bot}
      title="Anthropic API"
      subtitle="Claude models, billed per token by Anthropic"
      status={!c.has_key ? <Chip>No key</Chip> : paused ? <Chip tone="warn">Paused</Chip> : <Chip tone="ok">Key saved</Chip>}
    >
      {paused && <Msg msg={{ tone: "warn", text: `${paused.message} Retrying in ${fmtWait(paused.seconds_left)}.` }} />}
      <KeyManager
        provider="Anthropic"
        label="Anthropic API key"
        hasKey={c.has_key}
        maskedKey={c.masked_key}
        placeholder="sk-ant-… from console.anthropic.com"
        onSave={saveClaudeKey}
        onRemove={removeClaudeKey}
        onTest={testClaude}
        onChanged={reload}
      />
      <div className="ai-kv">
        <span>
          This month (estimate): <b>${Number(c.month_spend_usd || 0).toFixed(2)}</b> of ${Number(c.monthly_cap_usd || 0).toFixed(0)} cap
        </span>
        {models && (
          <span>
            Models: <b>{models.live ? `${models.models.length} available to this key` : "built-in list (add a key to load yours)"}</b>
          </span>
        )}
      </div>
    </ProviderCard>
  );
}

// ---------------------------------------------------------------------------
// Claude Code CLI
// ---------------------------------------------------------------------------

function ClaudeCodeCard({ cc, reload }) {
  const [path, setPath] = useState(cc.found_via === "settings" ? cc.path || "" : "");
  const [timeoutSec, setTimeoutSec] = useState(cc.timeout_sec || 180);
  const [busy, setBusy] = useState(null);
  const [msg, setMsg] = useState(null);

  const save = async (kind, patch) => {
    setBusy(kind);
    setMsg(null);
    try {
      const s = await saveClaudeCodeConfig(patch);
      await reload();
      setMsg(
        s.installed
          ? { tone: s.ready ? "ok" : "warn", text: s.ready ? "Claude Code found and signed in." : "Found, but not signed in." }
          : { tone: "warn", text: "Saved, but the CLI still can't be found." },
      );
    } catch (e) {
      setMsg({ tone: "err", text: aiErrorText(e) });
    }
    setBusy(null);
  };

  const runTest = async () => {
    setBusy("test");
    setMsg(null);
    try {
      const r = await testClaudeCode("haiku");
      setMsg(
        r.ok
          ? { tone: "ok", text: `Claude Code answered "${r.reply}" in ${(r.duration_ms / 1000).toFixed(1)}s.` }
          : { tone: "err", text: r.error?.message || "The test failed." },
      );
      await reload();
    } catch (e) {
      setMsg({ tone: "err", text: aiErrorText(e) });
    }
    setBusy(null);
  };

  const auth = cc.auth || {};
  const isWin = cc.platform === "Windows";
  const status = !cc.installed ? (
    <Chip tone="err">Not installed</Chip>
  ) : auth.logged_in === false ? (
    <Chip tone="warn">Not signed in</Chip>
  ) : cc.paused ? (
    <Chip tone="warn">Paused</Chip>
  ) : (
    <Chip tone="ok">Ready</Chip>
  );

  return (
    <ProviderCard
      icon={Terminal}
      title="Claude Code CLI"
      subtitle="Uses your Claude subscription on this computer — no API key, no per-token bill"
      status={status}
      defaultOpen={!cc.installed}
    >
      {cc.installed ? (
        <div className="ai-kv">
          <span>
            Found: <b>{cc.path}</b> ({cc.found_via})
          </span>
          {cc.version && (
            <span>
              Version: <b>{cc.version}</b>
            </span>
          )}
          <span>
            Account:{" "}
            <b>
              {auth.logged_in ? `signed in${auth.subscription ? ` (${auth.subscription} plan)` : ""}` : auth.logged_in === false ? "not signed in" : auth.detail || "unknown"}
            </b>
          </span>
        </div>
      ) : (
        <Msg
          msg={{
            tone: "warn",
            text: `The claude CLI isn't installed where EluInstnt can find it, so modules set to Claude Code are skipped (no retry loops). Install it with ${
              isWin ? "PowerShell: irm https://claude.ai/install.ps1 | iex" : "curl -fsSL https://claude.ai/install.sh | bash"
            } (or npm install -g @anthropic-ai/claude-code), then run claude once to sign in.`,
          }}
        />
      )}
      {cc.paused && <Msg msg={{ tone: "warn", text: `${cc.paused.message} Retrying in ${fmtWait(cc.paused.retry_after)}.` }} />}
      {auth.logged_in === false && (
        <Msg msg={{ tone: "warn", text: "Run claude in a terminal and sign in with your Claude account, then press Recheck." }} />
      )}

      {!cc.installed && cc.bundled_candidates?.length > 0 && (
        <div className="ai-msg">
          <Cpu size={15} />
          <div style={{ flex: 1, minWidth: 0 }}>
            A copy of Claude Code that ships inside an editor extension was found. EluInstnt won&apos;t use it unless you
            choose to (it runs on your subscription and counts toward its limits):
            {cc.bundled_candidates.slice(0, 2).map((p) => (
              <div key={p} style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 6 }}>
                <code style={{ fontSize: 11, wordBreak: "break-all", flex: 1 }}>{p}</code>
                <button type="button" className="btn btn-secondary" disabled={!!busy} onClick={() => save("use", { path: p })}>
                  Use this copy
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="settings-grid">
        <Field label="CLI path (optional)" hint="Leave empty to auto-detect (PATH and the standard install folders).">
          <div className="ai-key-row">
            <input
              className="input"
              style={{ flex: 1, minWidth: 200 }}
              value={path}
              placeholder={isWin ? "C:\\Users\\you\\.local\\bin\\claude.exe" : "/Users/you/.local/bin/claude"}
              onChange={(e) => setPath(e.target.value)}
            />
            <button type="button" className="btn btn-secondary" disabled={!path.trim() || !!busy} onClick={() => save("path", { path: path.trim() })}>
              Save path
            </button>
            {cc.found_via === "settings" && (
              <button type="button" className="btn btn-ghost" disabled={!!busy} onClick={() => { setPath(""); save("clear", { clear_path: true }); }}>
                Auto-detect
              </button>
            )}
          </div>
        </Field>
        <Field label="Request timeout (seconds)" hint="Long tasks (deep research, FIMA) may need more time.">
          <div className="ai-key-row">
            <input
              className="input"
              type="number"
              min={30}
              max={900}
              value={timeoutSec}
              onChange={(e) => setTimeoutSec(e.target.value)}
              style={{ maxWidth: 120 }}
            />
            <button type="button" className="btn btn-secondary" disabled={!!busy} onClick={() => save("timeout", { timeout_sec: Math.min(900, Math.max(30, Number(timeoutSec) || 180)) })}>
              Save
            </button>
          </div>
        </Field>
      </div>

      <div className="ai-key-row">
        <button type="button" className="btn btn-secondary" disabled={!!busy} onClick={() => save("recheck", {})}>
          {busy === "recheck" ? <Spin /> : <RefreshCw size={14} />} Recheck
        </button>
        <button type="button" className="btn btn-secondary" disabled={!cc.installed || !!busy} onClick={runTest}>
          {busy === "test" ? <Spin /> : <Terminal size={14} />} Run a test prompt
        </button>
        <span style={{ fontSize: 11.5, color: "var(--color-text-muted)" }}>The test sends one tiny prompt on your subscription.</span>
      </div>
      <Msg msg={msg} />
    </ProviderCard>
  );
}

// ---------------------------------------------------------------------------
// Ollama
// ---------------------------------------------------------------------------

function OllamaCard({ o, form, update }) {
  return (
    <ProviderCard
      icon={Cpu}
      title="Ollama (local)"
      subtitle="Free, private models running on this computer"
      status={o.available ? <Chip tone="ok">Running · {o.models.length} models</Chip> : <Chip>Not running</Chip>}
    >
      {!o.available && (
        <Msg
          msg={{
            tone: "warn",
            text: "Ollama isn't running on this computer. Install it from ollama.com, start it, and pull a model (ollama pull qwen2.5:7b) to use it.",
          }}
        />
      )}
      {o.available && (
        <div className="ai-kv">
          <span>
            Installed models: <b>{o.models.join(", ") || "none"}</b>
          </span>
        </div>
      )}
      <div className="settings-grid">
        <Field label="Preferred model" hint="Used when it's pulled locally.">
          <input
            className="input"
            value={form.ollama_preferred_model}
            onChange={(e) => update("ollama_preferred_model", e.target.value)}
            placeholder="qwen2.5:7b"
          />
        </Field>
        <Field label="Fallback model" hint="Used when the preferred model isn't pulled.">
          <input
            className="input"
            value={form.ollama_model_fallback}
            onChange={(e) => update("ollama_model_fallback", e.target.value)}
            placeholder="llama3.2:3b"
          />
        </Field>
        <Field label="Quirlbot model" hint="Quirlbot's model when it runs on Ollama.">
          <input
            className="input"
            value={form.ollama_model}
            onChange={(e) => update("ollama_model", e.target.value)}
            placeholder="llama3.2:3b"
          />
        </Field>
      </div>
      <span style={{ fontSize: 11.5, color: "var(--color-text-muted)" }}>These three fields are saved with the Save button at the top.</span>
    </ProviderCard>
  );
}

// ---------------------------------------------------------------------------
// Section body
// ---------------------------------------------------------------------------

export function AiProviders({ ai, form, update }) {
  if (ai.error) {
    return (
      <Msg
        msg={{
          tone: "err",
          text: `${ai.error} If you just updated EluInstnt, restart it (close the app window, then run corepack yarn dev:win) so the backend loads the new AI settings.`,
        }}
      />
    );
  }
  if (!ai.data) {
    return (
      <div style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 13, color: "var(--color-text-muted)" }}>
        <Spin /> Checking AI providers…
      </div>
    );
  }
  const p = ai.data.providers;
  return (
    <>
      <p style={{ margin: 0, fontSize: 12.5, color: "var(--color-text-tertiary)", lineHeight: 1.5 }}>
        Add each provider once here. Choose which provider and model every feature uses under AI modules below.
      </p>
      <GeminiCard g={p.gemini} reload={ai.reload} />
      <ClaudeCodeCard cc={p.claude_code} reload={ai.reload} />
      <ClaudeApiCard c={p.claude} reload={ai.reload} />
      <OllamaCard o={p.ollama} form={form} update={update} />
    </>
  );
}
