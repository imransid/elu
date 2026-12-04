/**
 * EluInstnt — per-module AI routing (Settings → AI modules)
 * ==========================================================
 * Every AI feature picks its own provider, model and fallback. Only providers
 * that can do what the module needs are offered (audio → Gemini only;
 * screenshots → Claude only), and saving one row never touches another.
 */

import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2 } from "lucide-react";
import { aiErrorText, getClaudeModels, getGeminiModels, saveAiModule } from "../../api/client.js";
import { Chip, Msg } from "./AiProviders.jsx";

const CLAUDE_CODE_MODELS = [
  { id: "opus", label: "Opus (best)" },
  { id: "sonnet", label: "Sonnet (faster)" },
  { id: "haiku", label: "Haiku (fastest)" },
];

const BILLING_HINT = {
  gemini: "Free tier",
  claude: "Paid per token",
  claude_code: "Subscription",
  ollama: "Local · free",
};

function ccAlias(model) {
  const m = (model || "").toLowerCase();
  if (m.includes("haiku")) return "haiku";
  if (m.includes("sonnet")) return "sonnet";
  return "opus";
}

function ModelSelect({ provider, mod, value, lists, disabled, onChange }) {
  let options = [];
  let current = value;
  if (provider === "gemini") {
    const all = lists.gemini?.models || [];
    options = all
      .filter((m) => m.selectable)
      .filter((m) => mod.id !== "pronunciation" || m.audio !== "no")
      .map((m) => ({
        id: m.id,
        label: `${m.display_name}${m.free_quota ? ` · ${m.free_quota.rpd}/day` : ""}${
          mod.id === "pronunciation" ? (m.audio === "verified" ? " · audio ✓" : m.audio === "failed" ? " · no audio" : "") : ""
        }`,
      }));
  } else if (provider === "claude") {
    options = (lists.claude?.models || []).map((m) => ({ id: m.id, label: m.display_name || m.id }));
  } else if (provider === "claude_code") {
    current = ccAlias(value);
    options = CLAUDE_CODE_MODELS;
    if (mod.kind === "engine") options = [{ id: "opus", label: "Opus (fixed for this module)" }];
  } else if (provider === "ollama") {
    options = (lists.ollama || []).map((m) => ({ id: m, label: m }));
  }
  if (current && !options.some((o) => o.id === current)) {
    options = [{ id: current, label: `${current} (current)` }, ...options];
  }
  return (
    <select
      className="input"
      value={current || ""}
      disabled={disabled || (provider === "claude_code" && mod.kind === "engine")}
      aria-label={`${mod.label} model`}
      onChange={(e) => onChange(e.target.value)}
    >
      {!current && <option value="">Choose a model…</option>}
      {options.map((o) => (
        <option key={o.id} value={o.id}>
          {o.label}
        </option>
      ))}
    </select>
  );
}

function ModuleRow({ mod, labels, lists, ready, onSaved, extra }) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);

  const save = async (patch) => {
    setBusy(true);
    setMsg(null);
    try {
      const row = await saveAiModule(mod.id, patch);
      onSaved(row);
      setMsg({ tone: "ok", text: "Saved." });
      setTimeout(() => setMsg((m) => (m?.text === "Saved." ? null : m)), 1800);
    } catch (e) {
      setMsg({ tone: "err", text: aiErrorText(e) });
    }
    setBusy(false);
  };

  const providerOptions = mod.providers;
  const fallbackOptions = ["none", ...mod.providers.filter((p) => p !== mod.provider)];

  return (
    <div className={`ai-mod${mod.problem ? " has-problem" : ""}`}>
      <div>
        <div className="ai-mod-name">
          {mod.label}
          <Chip plain>{mod.needs}</Chip>
        </div>
        <div className="ai-mod-desc">{mod.description}</div>
        {mod.note && <div className="ai-mod-desc" style={{ fontStyle: "italic" }}>{mod.note}</div>}
      </div>

      <label>
        <span className="ai-mod-label">Provider</span>
        <select
          className="input"
          value={mod.provider}
          disabled={busy || providerOptions.length < 2}
          aria-label={`${mod.label} provider`}
          onChange={(e) => save({ provider: e.target.value })}
        >
          {providerOptions.map((p) => (
            <option key={p} value={p}>
              {labels[p]} {ready[p] ? "" : "(not set up)"}
            </option>
          ))}
        </select>
        <span className="ai-mod-desc">{BILLING_HINT[mod.provider]}</span>
      </label>

      <label>
        <span className="ai-mod-label">Model</span>
        <ModelSelect
          provider={mod.provider}
          mod={mod}
          value={mod.model}
          lists={lists}
          disabled={busy}
          onChange={(model) => save({ model })}
        />
      </label>

      <label>
        <span className="ai-mod-label">If it fails, try</span>
        {mod.kind === "routed" ? (
          <select
            className="input"
            value={mod.fallback_provider || "none"}
            disabled={busy}
            aria-label={`${mod.label} fallback provider`}
            onChange={(e) => save({ fallback_provider: e.target.value })}
          >
            {fallbackOptions.map((p) => (
              <option key={p} value={p}>
                {p === "none" ? "Nothing (show the error)" : `${labels[p]}${ready[p] ? "" : " (not set up)"}`}
              </option>
            ))}
          </select>
        ) : (
          <span className="ai-mod-desc" style={{ display: "block", paddingTop: 8 }}>
            No fallback for this module.
          </span>
        )}
      </label>

      <div className="ai-mod-status">
        {busy ? (
          <>
            <Loader2 size={14} className="ai-spin" /> Saving…
          </>
        ) : mod.problem ? (
          <>
            <AlertTriangle size={14} style={{ color: "var(--color-accent-amber)", flexShrink: 0, marginTop: 1 }} />
            <span>
              {mod.problem}
              {mod.fallback_provider && mod.fallback_provider !== "none"
                ? mod.fallback_ready
                  ? ` Falls back to ${labels[mod.fallback_provider]}.`
                  : ` The fallback (${labels[mod.fallback_provider]}) isn't set up either.`
                : ""}
            </span>
          </>
        ) : (
          <>
            <CheckCircle2 size={14} style={{ color: "var(--color-accent-green)", flexShrink: 0, marginTop: 1 }} />
            <span>Ready.</span>
          </>
        )}
        {extra}
      </div>
      {msg && msg.tone === "err" && (
        <div style={{ gridColumn: "1 / -1" }}>
          <Msg msg={msg} />
        </div>
      )}
    </div>
  );
}

export function AiModules({ ai, deepResearch, onDeepResearch }) {
  const [rows, setRows] = useState(null);
  const [lists, setLists] = useState({ gemini: null, claude: null, ollama: [] });

  useEffect(() => {
    if (ai.data) setRows(ai.data.modules);
  }, [ai.data]);

  const geminiHasKey = ai.data?.providers?.gemini?.has_key;
  const claudeHasKey = ai.data?.providers?.claude?.has_key;
  useEffect(() => {
    if (!ai.data) return;
    setLists((l) => ({ ...l, ollama: ai.data.providers.ollama.models || [] }));
    if (geminiHasKey) {
      getGeminiModels(false)
        .then((g) => setLists((l) => ({ ...l, gemini: g })))
        .catch(() => {});
    }
    getClaudeModels()
      .then((c) => setLists((l) => ({ ...l, claude: c })))
      .catch(() => {});
  }, [ai.data, geminiHasKey, claudeHasKey]);

  const ready = useMemo(() => {
    const p = ai.data?.providers;
    if (!p) return {};
    return {
      gemini: p.gemini.has_key,
      claude: p.claude.has_key,
      claude_code: p.claude_code.ready,
      ollama: p.ollama.available,
    };
  }, [ai.data]);

  if (ai.error || !ai.data || !rows) return null;
  const labels = ai.data.provider_labels;
  const groups = [...new Set(rows.map((r) => r.group))];
  const broken = rows.filter((r) => r.problem && !(r.fallback_provider !== "none" && r.fallback_ready));

  return (
    <>
      <p style={{ margin: 0, fontSize: 12.5, color: "var(--color-text-tertiary)", lineHeight: 1.5 }}>
        Each feature has its own provider and model. Changes save immediately and apply to the next request.
      </p>
      {broken.length > 0 && (
        <Msg
          msg={{
            tone: "warn",
            text: `${broken.length} module${broken.length === 1 ? "" : "s"} can't run right now: ${broken
              .map((r) => r.label)
              .join(", ")}. Pick a provider that's set up, or set one up under AI configuration.`,
          }}
        />
      )}
      {groups.map((g) => (
        <div key={g} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div className="ai-sublabel ai-mod-group">{g}</div>
          {rows
            .filter((r) => r.group === g)
            .map((mod) => (
              <ModuleRow
                key={mod.id}
                mod={mod}
                labels={labels}
                lists={lists}
                ready={ready}
                onSaved={(row) => setRows((rs) => rs.map((r) => (r.id === row.id ? row : r)))}
                extra={
                  mod.id === "outreach_strategist" ? (
                    <label style={{ marginLeft: "auto", display: "inline-flex", gap: 6, alignItems: "center", cursor: "pointer", whiteSpace: "nowrap" }}>
                      <input type="checkbox" checked={deepResearch} onChange={(e) => onDeepResearch(e.target.checked)} />
                      Deep web research per lead (Claude Code only, slower)
                    </label>
                  ) : null
                }
              />
            ))}
        </div>
      ))}
    </>
  );
}
