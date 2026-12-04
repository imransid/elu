/**
 * EluInstnt — AI usage dashboard (Settings → AI usage)
 * =====================================================
 * Requests actually sent vs skipped (never sent because a provider wasn't
 * usable), success rate, tokens, real error messages, per provider / model /
 * module, and usage split by how it's paid for: free tier, subscription,
 * local, paid API. Costs are always labelled as estimates and quotas as the
 * user's configured limits — never as values confirmed by the provider.
 */

import { useCallback, useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Loader2, RefreshCw } from "lucide-react";
import { aiErrorText, getAiUsageDashboard, getAiUsageHistory } from "../../api/client.js";
import Segmented from "../Segmented.jsx";
import { Chip, Msg, fmtWait, timeAgo } from "./AiProviders.jsx";

const SERIES = [
  { key: "ok", label: "Succeeded", color: "var(--color-accent-green)" },
  { key: "failed", label: "Failed", color: "var(--color-accent-red)" },
  { key: "skipped", label: "Skipped (not sent)", color: "var(--color-surface-400)" },
];

const BILLING_ORDER = ["free_tier", "subscription", "local", "paid_api", "unknown"];
const PROVIDER_LABELS = { gemini: "Google Gemini", claude: "Anthropic API", claude_code: "Claude Code CLI", ollama: "Ollama" };

const n = (v) => (v == null ? "—" : Number(v).toLocaleString());
// Stored messages start with "kind (status): " — the badge already shows the kind.
const cleanMsg = (m) => (m || "").replace(/^[a-z_]+(?: \(\d+\))?: /, "");
const pct = (v) => (v == null ? "—" : `${v}%`);
const usd = (v) => `$${Number(v || 0).toFixed(Number(v || 0) < 1 ? 3 : 2)}`;

function DayTooltip({ active, payload }) {
  if (!active || !payload?.length) return null;
  const row = payload[0].payload;
  return (
    <div
      style={{
        background: "var(--color-surface-150)",
        border: "1px solid var(--color-surface-300)",
        borderRadius: "var(--radius-md)",
        boxShadow: "var(--shadow-md)",
        padding: "8px 12px",
        fontSize: 12,
      }}
    >
      <div style={{ color: "var(--color-text-tertiary)", marginBottom: 4 }}>
        {new Date(`${row.day}T00:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}
      </div>
      {SERIES.map((s) => (
        <div key={s.key} style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--color-text-secondary)" }}>
          <span style={{ width: 8, height: 8, borderRadius: 2, background: s.color }} />
          {s.label}: <b style={{ color: "var(--color-text-primary)" }}>{row[s.key]}</b>
        </div>
      ))}
    </div>
  );
}

function Kpi({ label, value, sub }) {
  return (
    <div className="ai-kpi">
      <div className="ai-kpi-label">{label}</div>
      <div className="ai-kpi-value">{value}</div>
      {sub && <div className="ai-kpi-sub">{sub}</div>}
    </div>
  );
}

function BreakdownTable({ rows, labelFor }) {
  if (!rows?.length) {
    return <div style={{ fontSize: 12.5, color: "var(--color-text-muted)", padding: 8 }}>No AI calls in this period.</div>;
  }
  return (
    <div className="ai-table-wrap">
      <table className="ai-table">
        <thead>
          <tr>
            <th>Name</th>
            <th className="num">Requests</th>
            <th className="num">Success</th>
            <th className="num">Failed</th>
            <th className="num">Skipped</th>
            <th className="num">Tokens in / out</th>
            <th className="num">Est. cost</th>
            <th>Last success</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key}>
              <td style={{ color: "var(--color-text-primary)", fontWeight: 500 }}>{labelFor(r.key)}</td>
              <td className="num">{n(r.requests)}</td>
              <td className="num">{pct(r.success_rate)}</td>
              <td className="num" style={{ color: r.failed ? "var(--color-accent-red)" : undefined }}>{n(r.failed)}</td>
              <td className="num">{n(r.skipped)}</td>
              <td className="num">
                {n(r.input_tokens)} / {n(r.output_tokens + (r.thinking_tokens || 0))}
              </td>
              <td className="num">{r.est_cost_usd ? usd(r.est_cost_usd) : "—"}</td>
              <td>{timeAgo(r.last_ok_at) || "never"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function History({ moduleLabel }) {
  const [items, setItems] = useState([]);
  const [next, setNext] = useState(null);
  const [filters, setFilters] = useState({ status: "", provider: "" });
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);

  const load = useCallback(
    async (beforeId) => {
      setLoading(true);
      setErr(null);
      try {
        const params = { limit: 25 };
        if (beforeId) params.before_id = beforeId;
        if (filters.status) params.status = filters.status;
        if (filters.provider) params.provider = filters.provider;
        const data = await getAiUsageHistory(params);
        setItems((cur) => (beforeId ? [...cur, ...data.items] : data.items));
        setNext(data.next_before_id);
      } catch (e) {
        setErr(aiErrorText(e));
      }
      setLoading(false);
    },
    [filters],
  );

  useEffect(() => {
    load(null);
  }, [load]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div className="ai-key-row">
        <div className="ai-sublabel" style={{ flex: 1 }}>Request history</div>
        <select
          className="input"
          style={{ width: 150 }}
          value={filters.status}
          aria-label="Filter by status"
          onChange={(e) => setFilters((f) => ({ ...f, status: e.target.value }))}
        >
          <option value="">All statuses</option>
          <option value="ok">Succeeded</option>
          <option value="error">Failed</option>
          <option value="skipped">Skipped</option>
        </select>
        <select
          className="input"
          style={{ width: 170 }}
          value={filters.provider}
          aria-label="Filter by provider"
          onChange={(e) => setFilters((f) => ({ ...f, provider: e.target.value }))}
        >
          <option value="">All providers</option>
          {Object.entries(PROVIDER_LABELS).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
      </div>
      <Msg msg={err ? { tone: "err", text: err } : null} />
      <div className="ai-table-wrap">
        <table className="ai-table">
          <thead>
            <tr>
              <th>When</th>
              <th>Module</th>
              <th>Provider · model</th>
              <th>Status</th>
              <th className="num">Tokens</th>
              <th className="num">Time</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {items.map((r) => (
              <tr key={r.id}>
                <td style={{ whiteSpace: "nowrap" }} title={r.created_at}>
                  {new Date(r.created_at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
                </td>
                <td>{moduleLabel(r.module)}</td>
                <td style={{ whiteSpace: "nowrap" }}>
                  {PROVIDER_LABELS[r.provider] || r.provider} · {r.model}
                </td>
                <td>
                  <Chip tone={r.status === "ok" ? "ok" : r.status === "error" ? "err" : ""}>
                    {r.status === "ok" ? "OK" : r.status === "error" ? "Failed" : "Skipped"}
                  </Chip>
                </td>
                <td className="num">{r.input_tokens || r.output_tokens ? `${n(r.input_tokens)} / ${n(r.output_tokens + (r.thinking_tokens || 0))}` : "—"}</td>
                <td className="num">{r.duration_ms ? `${(r.duration_ms / 1000).toFixed(1)}s` : "—"}</td>
                <td style={{ maxWidth: 380, fontSize: 12 }}>{r.error_message ? cleanMsg(r.error_message) : r.billing ? r.billing.replace("_", " ") : ""}</td>
              </tr>
            ))}
            {!items.length && !loading && (
              <tr>
                <td colSpan={7} style={{ color: "var(--color-text-muted)" }}>
                  No requests match.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {next && (
        <button type="button" className="btn btn-secondary" style={{ alignSelf: "center" }} disabled={loading} onClick={() => load(next)}>
          {loading ? <Loader2 size={14} className="ai-spin" /> : null} Load more
        </button>
      )}
    </div>
  );
}

export function AiUsage({ moduleLabels = {} }) {
  const [days, setDays] = useState(30);
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(true);
  const [view, setView] = useState("chart");
  const [by, setBy] = useState("module");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await getAiUsageDashboard(days));
      setErr(null);
    } catch (e) {
      setErr(aiErrorText(e));
    }
    setLoading(false);
  }, [days]);

  useEffect(() => {
    load();
  }, [load]);

  const moduleLabel = (k) => moduleLabels[k] || (k === "settings_test" ? "Settings tests" : k);

  if (err) {
    return <Msg msg={{ tone: "err", text: `${err} Restart EluInstnt if you just updated it.` }} />;
  }
  if (!data) {
    return (
      <div style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 13, color: "var(--color-text-muted)" }}>
        <Loader2 size={14} className="ai-spin" /> Loading usage…
      </div>
    );
  }

  const t = data.totals;
  const billing = Object.fromEntries((data.by_billing || []).map((r) => [r.key, r]));
  const breakdown = { provider: data.by_provider, model: data.by_model, module: data.by_module }[by];
  const labelFor =
    by === "provider" ? (k) => PROVIDER_LABELS[k] || k : by === "module" ? moduleLabel : (k) => k;

  return (
    <>
      <div className="ai-key-row">
        <div style={{ width: 260 }}>
          <Segmented
            ariaLabel="Usage period"
            value={days}
            onChange={setDays}
            options={[
              { value: 7, label: "7 days" },
              { value: 30, label: "30 days" },
              { value: 90, label: "90 days" },
            ]}
            fill
          />
        </div>
        <span style={{ flex: 1 }} />
        <button type="button" className="btn btn-secondary" onClick={load} disabled={loading}>
          {loading ? <Loader2 size={14} className="ai-spin" /> : <RefreshCw size={14} />} Refresh
        </button>
      </div>

      {(data.paused || []).map((p) => (
        <Msg
          key={p.key}
          msg={{ tone: "warn", text: `${PROVIDER_LABELS[p.provider] || p.key} is paused: ${p.message} Resumes in ${fmtWait(p.seconds_left)}.` }}
        />
      ))}

      <div className="ai-kpis">
        <Kpi label="Requests sent" value={n(t.requests)} sub={`today ${n(data.today.requests)} · this month ${n(data.month.requests)}`} />
        <Kpi label="Success rate" value={pct(t.success_rate)} sub={`${n(t.ok)} succeeded`} />
        <Kpi label="Failed" value={n(t.failed)} sub="reached the provider and failed" />
        <Kpi label="Skipped" value={n(t.skipped)} sub="not sent — provider unusable" />
        <Kpi label="Tokens in / out" value={`${n(t.input_tokens)} / ${n(t.output_tokens + (t.thinking_tokens || 0))}`} sub={t.thinking_tokens ? `incl. ${n(t.thinking_tokens)} thinking` : "where reported"} />
        <Kpi label="Paid API cost (estimate)" value={usd(t.est_cost_usd)} sub="Anthropic / paid Gemini only" />
      </div>

      <div className="ai-kpis">
        {BILLING_ORDER.filter((k) => billing[k]).map((k) => (
          <div key={k} className="ai-kpi">
            <div className="ai-kpi-label">{data.billing_labels[k]}</div>
            <div className="ai-kpi-value" style={{ fontSize: 18 }}>{n(billing[k].requests)} requests</div>
            <div className="ai-kpi-sub">
              {k === "paid_api"
                ? `${usd(billing[k].est_cost_usd)} estimated`
                : k === "subscription"
                  ? "covered by your plan"
                  : k === "local"
                    ? "runs on this computer — $0"
                    : k === "free_tier"
                      ? "free quota — $0"
                      : "older calls without a billing tag"}
              {billing[k].skipped ? ` · ${n(billing[k].skipped)} skipped` : ""}
            </div>
          </div>
        ))}
      </div>

      <div>
        <div className="ai-key-row" style={{ marginBottom: 8 }}>
          <div className="ai-sublabel" style={{ flex: 1 }}>Daily requests</div>
          <div style={{ display: "flex", gap: 12, fontSize: 11.5, color: "var(--color-text-secondary)" }}>
            {SERIES.map((s) => (
              <span key={s.key} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                <span style={{ width: 9, height: 9, borderRadius: 2, background: s.color }} /> {s.label}
              </span>
            ))}
          </div>
          <div style={{ width: 150 }}>
            <Segmented ariaLabel="Chart or table" value={view} onChange={setView} options={[{ value: "chart", label: "Chart" }, { value: "table", label: "Table" }]} fill />
          </div>
        </div>
        {view === "chart" ? (
          <div style={{ height: 200 }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={data.daily} margin={{ top: 4, right: 4, bottom: 0, left: -14 }}>
                <CartesianGrid vertical={false} stroke="var(--color-surface-300)" />
                <XAxis
                  dataKey="day"
                  tickFormatter={(d) => new Date(`${d}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                  tick={{ fill: "var(--color-text-tertiary)", fontSize: 11 }}
                  axisLine={{ stroke: "var(--color-surface-400)" }}
                  tickLine={false}
                  interval="preserveStartEnd"
                  minTickGap={16}
                />
                <YAxis allowDecimals={false} tick={{ fill: "var(--color-text-tertiary)", fontSize: 11 }} axisLine={false} tickLine={false} />
                <Tooltip cursor={{ fill: "var(--color-surface-200)" }} content={<DayTooltip />} />
                {SERIES.map((s, i) => (
                  <Bar
                    key={s.key}
                    dataKey={s.key}
                    stackId="calls"
                    fill={s.color}
                    stroke="var(--color-surface-150)"
                    strokeWidth={1}
                    maxBarSize={24}
                    radius={i === SERIES.length - 1 ? [4, 4, 0, 0] : 0}
                    name={s.label}
                  />
                ))}
              </BarChart>
            </ResponsiveContainer>
          </div>
        ) : (
          <div className="ai-table-wrap" style={{ maxHeight: 240, overflowY: "auto" }}>
            <table className="ai-table">
              <thead>
                <tr>
                  <th>Day</th>
                  {SERIES.map((s) => (
                    <th key={s.key} className="num">{s.label}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {[...data.daily].reverse().map((d) => (
                  <tr key={d.day}>
                    <td>{d.day}</td>
                    <td className="num">{d.ok}</td>
                    <td className="num">{d.failed}</td>
                    <td className="num">{d.skipped}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {data.gemini_quota?.length > 0 && (
        <div>
          <div className="ai-sublabel" style={{ marginBottom: 6 }}>
            Gemini today vs your configured {data.gemini_tier === "free" ? "free-tier" : ""} limits
          </div>
          <div className="ai-table-wrap">
            <table className="ai-table">
              <thead>
                <tr>
                  <th>Model</th>
                  <th className="num">Used today</th>
                  <th className="num">Daily limit</th>
                  <th style={{ width: "34%" }}>Remaining</th>
                  <th className="num">Last minute</th>
                </tr>
              </thead>
              <tbody>
                {data.gemini_quota.map((q) => {
                  const share = q.rpd ? Math.min(100, (100 * q.used_today) / q.rpd) : 0;
                  return (
                    <tr key={q.model}>
                      <td style={{ color: "var(--color-text-primary)" }}>{q.model}</td>
                      <td className="num">{n(q.used_today)}</td>
                      <td className="num">{n(q.rpd)}</td>
                      <td>
                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          <div className={`ai-bar${share >= 100 ? " is-err" : share >= 80 ? " is-warn" : ""}`} style={{ flex: 1 }}>
                            <span style={{ width: `${100 - share}%` }} />
                          </div>
                          <span style={{ fontVariantNumeric: "tabular-nums", minWidth: 44, textAlign: "right" }}>{n(q.remaining_today)}</span>
                        </div>
                      </td>
                      <td className="num">
                        {q.used_last_minute} / {q.rpm}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p style={{ margin: "6px 0 0", fontSize: 11.5, color: "var(--color-text-muted)" }}>
            Counted by EluInstnt against the limits you set in AI configuration; resets in {fmtWait(data.gemini_quota[0].resets_in_sec)} (midnight Pacific).
            Google&apos;s own quota page is the source of truth.
          </p>
        </div>
      )}

      <div>
        <div className="ai-key-row" style={{ marginBottom: 8 }}>
          <div className="ai-sublabel" style={{ flex: 1 }}>Breakdown ({days} days)</div>
          <div style={{ width: 300 }}>
            <Segmented
              ariaLabel="Break down by"
              value={by}
              onChange={setBy}
              options={[
                { value: "module", label: "Module" },
                { value: "provider", label: "Provider" },
                { value: "model", label: "Model" },
              ]}
              fill
            />
          </div>
        </div>
        <BreakdownTable rows={breakdown} labelFor={labelFor} />
      </div>

      <div>
        <div className="ai-sublabel" style={{ marginBottom: 6 }}>Recent errors</div>
        {data.errors.length === 0 ? (
          <div style={{ fontSize: 12.5, color: "var(--color-text-muted)" }}>No errors in this period.</div>
        ) : (
          <div className="ai-table-wrap">
            <table className="ai-table">
              <thead>
                <tr>
                  <th>Problem</th>
                  <th>Provider · model</th>
                  <th className="num">Times</th>
                  <th>Last</th>
                </tr>
              </thead>
              <tbody>
                {data.errors.map((e, i) => (
                  <tr key={i}>
                    <td style={{ fontSize: 12 }}>
                      <Chip tone={e.status === "error" ? "err" : ""}>{e.kind.replaceAll("_", " ")}</Chip>{" "}
                      {cleanMsg(e.message)}
                    </td>
                    <td style={{ whiteSpace: "nowrap" }}>
                      {PROVIDER_LABELS[e.provider] || e.provider} · {e.model}
                    </td>
                    <td className="num">{n(e.count)}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{timeAgo(e.last_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="ai-kv">
        {Object.entries(PROVIDER_LABELS).map(([k, v]) => (
          <span key={k}>
            {v} last success: <b>{timeAgo(data.last_ok_by_provider[k]) || "never"}</b>
          </span>
        ))}
      </div>

      <History moduleLabel={moduleLabel} />
    </>
  );
}
