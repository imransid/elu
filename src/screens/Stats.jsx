/**
 * EluInstnt — Analytics Screen
 * ==============================
 * One /api/stats/overview call feeds every panel:
 *   KPI tiles · daily activity (leads found / emails sent) · outreach funnel
 *   · contact mix per search · contact coverage · lead sources · lead quality.
 *
 * Chart colours come from the --chart-* tokens in globals.css (validated
 * for both themes). Single-series charts use one accent; the per-search
 * stack is an ordinal pair (email → phone only) plus a neutral for "none";
 * quality bands keep the accent bars and carry status as a dot + label.
 */

import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import { AlertTriangle, BarChart3, Send, Table2 } from 'lucide-react';
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { getStatsOverview } from '../api/client.js';
import Segmented from '../components/Segmented.jsx';

const RANGES = [7, 14, 30];

const METRICS = {
  leads: { label: 'Leads found', unit: 'leads' },
  sent: { label: 'Emails sent', unit: 'emails' },
};

const SOURCE_LABELS = {
  overture: 'Overture Maps',
  openstreetmap: 'OpenStreetMap',
  google_maps: 'Google Maps',
};

// Quality bands, best → worst. Status colours are fixed (never themed) and
// always sit beside a text label, so colour never carries the meaning alone.
const QUALITY_BANDS = [
  { band: 'strong', label: 'Strong', dot: '#0ca30c' },
  { band: 'likely', label: 'Likely real', dot: '#fab219' },
  { band: 'weak', label: 'Weak', dot: '#ec835a' },
  { band: 'suspect', label: 'Suspect', dot: '#d03b3b' },
  { band: 'unscored', label: 'Not scored', dot: 'var(--color-text-muted)' },
];

const fmt = (n) => (n ?? 0).toLocaleString();
// Never 100% unless it's all of them, never 0% unless it's none (806/807 → 99%).
const pct = (part, whole) => {
  if (!whole || !part) return 0;
  if (part >= whole) return 100;
  return Math.min(99, Math.max(1, Math.round((part / whole) * 100)));
};
const capitalize = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '');

function dayLabel(iso, days) {
  const d = new Date(`${iso}T00:00:00`);
  return days <= 7
    ? d.toLocaleDateString(undefined, { weekday: 'short' })
    : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

const textMuted = { fontSize: 12, color: 'var(--color-text-tertiary)' };

/* ------------------------------------------------------------------ */

function Card({ title, subtitle, right, children, style }) {
  return (
    <div className="glass-card" style={{ display: 'flex', flexDirection: 'column', gap: 16, minWidth: 0, ...style }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 12 }}>
        <div style={{ minWidth: 0 }}>
          <h3 style={{ fontSize: 14, fontWeight: 600, color: 'var(--color-text-primary)' }}>{title}</h3>
          {subtitle && <div style={{ ...textMuted, marginTop: 2 }}>{subtitle}</div>}
        </div>
        {right}
      </div>
      {children}
    </div>
  );
}

function StatTile({ label, value, sub }) {
  return (
    <div className="glass-card" style={{ padding: '16px 18px', minWidth: 0 }}>
      <div style={textMuted}>{label}</div>
      <div style={{ fontSize: 26, fontWeight: 650, color: 'var(--color-text-primary)', margin: '4px 0 2px', letterSpacing: '-0.5px' }}>
        {value}
      </div>
      <div style={{ ...textMuted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={sub}>
        {sub}
      </div>
    </div>
  );
}

// Horizontal bars: label · bar (4px rounded data end, square baseline) · value.
function BarList({ rows, max, valueText }) {
  const top = max ?? Math.max(1, ...rows.map((r) => r.value));
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {rows.map((r) => (
        <div
          key={r.key}
          title={`${r.label}: ${fmt(r.value)}`}
          style={{ display: 'grid', gridTemplateColumns: 'minmax(96px, 34%) 1fr auto', alignItems: 'center', gap: 12 }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, fontSize: 13, color: 'var(--color-text-secondary)' }}>
            {r.dot && <span aria-hidden="true" style={{ width: 8, height: 8, borderRadius: '50%', background: r.dot, flexShrink: 0 }} />}
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{r.label}</span>
          </div>
          <div style={{ height: 12, borderRadius: '0 4px 4px 0', background: 'var(--chart-track)' }}>
            <div
              style={{
                width: `${(r.value / top) * 100}%`,
                minWidth: r.value > 0 ? 3 : 0,
                height: '100%',
                borderRadius: '0 4px 4px 0',
                background: 'var(--chart-accent)',
                transition: 'width 0.4s ease',
              }}
            />
          </div>
          <div style={{ fontSize: 12.5, color: 'var(--color-text-primary)', fontVariantNumeric: 'tabular-nums', textAlign: 'right', minWidth: 56 }}>
            {valueText ? valueText(r) : fmt(r.value)}
          </div>
        </div>
      ))}
    </div>
  );
}

function ActivityTooltip({ active, payload, unit }) {
  if (!active || !payload?.length) return null;
  const row = payload[0].payload;
  return (
    <div
      style={{
        background: 'var(--color-surface-150)',
        border: '1px solid var(--color-surface-300)',
        borderRadius: 'var(--radius-md)',
        boxShadow: 'var(--shadow-md)',
        padding: '8px 12px',
        fontSize: 12,
      }}
    >
      <div style={{ color: 'var(--color-text-tertiary)' }}>
        {new Date(`${row.day}T00:00:00`).toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' })}
      </div>
      <div style={{ color: 'var(--color-text-primary)', fontWeight: 600, marginTop: 2 }}>
        {fmt(row.value)} {unit}
      </div>
    </div>
  );
}

const SEGMENTS = [
  { key: 'with_email', label: 'Email', color: 'var(--chart-strong)' },
  { key: 'phone_only', label: 'Phone only', color: 'var(--chart-soft)' },
  { key: 'no_contact', label: 'No email or phone', color: 'var(--color-surface-400)' },
];

function SearchMix({ searches }) {
  const top = Math.max(1, ...searches.map((s) => s.leads));
  return (
    <>
      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
        {SEGMENTS.map((s) => (
          <span key={s.key} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, ...textMuted }}>
            <span aria-hidden="true" style={{ width: 10, height: 10, borderRadius: 2, background: s.color }} />
            {s.label}
          </span>
        ))}
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        {searches.map((s) => {
          const place = (s.location || '').split(',')[0].trim();
          return (
            <div key={s.id} style={{ display: 'grid', gridTemplateColumns: 'minmax(120px, 30%) 1fr auto', alignItems: 'center', gap: 12 }}>
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: 13, color: 'var(--color-text-primary)', fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {capitalize(s.business_type)}
                </div>
                <div style={{ ...textMuted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={s.location}>
                  {place}
                </div>
              </div>
              {/* Bar length = size of the search; segments = its contact mix.
                  2px surface gaps separate the segments. */}
              <div style={{ width: `${(s.leads / top) * 100}%`, minWidth: s.leads ? 6 : 0, display: 'flex', gap: 2, height: 14 }}>
                {SEGMENTS.filter((seg) => s[seg.key] > 0).map((seg, i, shown) => (
                  <div
                    key={seg.key}
                    title={`${seg.label}: ${fmt(s[seg.key])} of ${fmt(s.leads)}`}
                    style={{
                      flex: s[seg.key],
                      minWidth: 3,
                      background: seg.color,
                      borderRadius: i === shown.length - 1 ? '0 4px 4px 0' : 0,
                    }}
                  />
                ))}
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--color-text-primary)', fontVariantNumeric: 'tabular-nums', textAlign: 'right', minWidth: 72 }}>
                {fmt(s.leads)}
                <span style={{ color: 'var(--color-text-tertiary)' }}> · {pct(s.with_email, s.leads)}% email</span>
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}

function Meter({ label, value, total }) {
  const share = pct(value, total);
  return (
    <div title={`${label}: ${fmt(value)} of ${fmt(total)} leads`}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 6 }}>
        <span style={{ fontSize: 13, color: 'var(--color-text-secondary)' }}>{label}</span>
        <span style={{ fontSize: 12.5, color: 'var(--color-text-primary)', fontVariantNumeric: 'tabular-nums' }}>
          {share}% <span style={{ color: 'var(--color-text-tertiary)' }}>· {fmt(value)}</span>
        </span>
      </div>
      <div style={{ height: 8, borderRadius: 4, background: 'var(--chart-track)' }}>
        <div style={{ width: `${share}%`, minWidth: value > 0 ? 3 : 0, height: '100%', borderRadius: 4, background: 'var(--chart-accent)', transition: 'width 0.4s ease' }} />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */

export default function Stats() {
  const navigate = useNavigate();
  const [days, setDays] = useState(14);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [metric, setMetric] = useState('leads');
  const [showTable, setShowTable] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getStatsOverview(days)
      .then((d) => {
        if (cancelled) return;
        setData(d);
        setError('');
      })
      .catch((err) => !cancelled && setError(err?.response?.data?.detail || err.message));
    return () => {
      cancelled = true;
    };
  }, [days]);

  const t = data?.totals;
  const series = useMemo(
    () => (data?.daily || []).map((d) => ({ day: d.day, label: dayLabel(d.day, data.days), value: d[metric] })),
    [data, metric],
  );
  const seriesTotal = series.reduce((sum, d) => sum + d.value, 0);
  const unit = METRICS[metric].unit;

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{ height: '100%', overflow: 'auto', padding: 24, display: 'flex', flexDirection: 'column', gap: 16 }}
    >
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: 16, flexWrap: 'wrap' }}>
        <div>
          <h1 style={{ fontSize: 22, fontWeight: 700, color: 'var(--color-text-primary)', display: 'flex', alignItems: 'center', gap: 10, letterSpacing: '-0.3px' }}>
            <BarChart3 size={20} style={{ color: 'var(--color-brand-500)' }} />
            Analytics
          </h1>
          <p style={{ fontSize: 13, color: 'var(--color-text-tertiary)', marginTop: 2 }}>
            How your lead generation and outreach are performing.
          </p>
        </div>
        <Segmented
          ariaLabel="Date range"
          value={days}
          onChange={setDays}
          options={RANGES.map((n) => ({ value: n, label: `${n} days` }))}
        />
      </div>

      {error && (
        <div className="glass-card" style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '12px 16px', color: 'var(--color-accent-red)', fontSize: 13 }}>
          <AlertTriangle size={16} />
          Couldn't load analytics: {error}
        </div>
      )}

      {/* KPI tiles */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12 }}>
        {t ? (
          <>
            <StatTile label="Total leads" value={fmt(t.leads)} sub={`+${fmt(t.leads_in_range)} in the last ${data.days} days`} />
            <StatTile label="Reachable" value={`${pct(t.reachable, t.leads)}%`} sub={`${fmt(t.reachable)} have an email or phone`} />
            <StatTile label="Ready to email" value={fmt(t.drafts_ready)} sub="Have an email and a draft" />
            <StatTile label="Leads emailed" value={fmt(t.emailed)} sub={`${fmt(t.sent_today)} emails sent today`} />
            <StatTile
              label="Reply rate"
              value={t.emailed ? `${pct(t.replied, t.emailed)}%` : '—'}
              sub={t.emailed ? `${fmt(t.opened)} opened · ${fmt(t.replied)} replied` : 'Nothing sent yet'}
            />
          </>
        ) : (
          Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="glass-card" style={{ height: 96 }}>
              <div className="skeleton" style={{ height: 12, width: '50%' }} />
              <div className="skeleton" style={{ height: 24, width: '40%', marginTop: 12 }} />
            </div>
          ))
        )}
      </div>

      {/* Activity + funnel */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 2fr) minmax(0, 1fr)', gap: 16 }}>
        <Card
          title="Activity"
          subtitle={`${fmt(seriesTotal)} ${unit} in the last ${days} days`}
          right={
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Segmented
                ariaLabel="Metric"
                value={metric}
                onChange={setMetric}
                options={Object.entries(METRICS).map(([value, m]) => ({ value, label: m.label }))}
              />
              <button
                type="button"
                className="icon-btn"
                aria-pressed={showTable}
                aria-label={showTable ? 'Show chart' : 'Show as table'}
                title={showTable ? 'Show chart' : 'Show as table'}
                onClick={() => setShowTable((v) => !v)}
                style={showTable ? { borderColor: 'var(--color-brand-500)', color: 'var(--color-text-primary)' } : undefined}
              >
                <Table2 size={14} />
              </button>
            </div>
          }
        >
          {showTable ? (
            <div style={{ maxHeight: 260, overflow: 'auto' }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Day</th>
                    <th style={{ textAlign: 'right' }}>{METRICS[metric].label}</th>
                  </tr>
                </thead>
                <tbody>
                  {[...series].reverse().map((d) => (
                    <tr key={d.day} style={{ cursor: 'default' }}>
                      <td>{new Date(`${d.day}T00:00:00`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })}</td>
                      <td style={{ textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{fmt(d.value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div style={{ height: 260 }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={series} margin={{ top: 8, right: 4, bottom: 0, left: -12 }}>
                  <CartesianGrid vertical={false} stroke="var(--color-surface-300)" />
                  <XAxis
                    dataKey="label"
                    tick={{ fill: 'var(--color-text-tertiary)', fontSize: 11 }}
                    axisLine={{ stroke: 'var(--color-surface-400)' }}
                    tickLine={false}
                    interval="preserveStartEnd"
                    minTickGap={12}
                  />
                  <YAxis
                    allowDecimals={false}
                    tick={{ fill: 'var(--color-text-tertiary)', fontSize: 11 }}
                    axisLine={false}
                    tickLine={false}
                    tickFormatter={(v) => v.toLocaleString()}
                  />
                  <Tooltip
                    cursor={{ fill: 'var(--color-surface-200)' }}
                    content={<ActivityTooltip unit={unit} />}
                  />
                  <Bar dataKey="value" fill="var(--chart-accent)" radius={[4, 4, 0, 0]} maxBarSize={24} name={METRICS[metric].label} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </Card>

        <Card title="Outreach funnel" subtitle="Leads at each stage">
          {t && (
            <>
              <BarList
                max={t.leads}
                rows={[
                  { key: 'found', label: 'Leads found', value: t.leads },
                  { key: 'email', label: 'Have an email', value: t.with_email },
                  { key: 'emailed', label: 'Emailed', value: t.emailed },
                  { key: 'opened', label: 'Opened', value: t.opened },
                  { key: 'replied', label: 'Replied', value: t.replied },
                ]}
                valueText={(r) => (
                  <>
                    {fmt(r.value)}
                    <span style={{ color: 'var(--color-text-tertiary)' }}> · {pct(r.value, t.leads)}%</span>
                  </>
                )}
              />
              {t.emailed === 0 && (
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, paddingTop: 12, borderTop: '1px solid var(--color-surface-300)' }}>
                  <span style={textMuted}>No emails sent yet — {fmt(t.drafts_ready)} leads are ready.</span>
                  <button className="btn btn-secondary" style={{ padding: '6px 12px' }} onClick={() => navigate('/send-mail')}>
                    <Send size={13} />
                    Send Mail
                  </button>
                </div>
              )}
            </>
          )}
        </Card>
      </div>

      {/* Per-search mix + coverage */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 2fr) minmax(0, 1fr)', gap: 16 }}>
        <Card title="Leads by search" subtitle="How many leads each search found, and how you can reach them">
          {data?.searches?.length ? (
            <SearchMix searches={data.searches} />
          ) : (
            <div style={textMuted}>No searches yet.</div>
          )}
        </Card>

        <Card title="Contact coverage" subtitle="Share of all leads with each detail">
          {t && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <Meter label="Phone" value={t.with_phone} total={t.leads} />
              <Meter label="Email" value={t.with_email} total={t.leads} />
              <Meter label="Website" value={t.with_website} total={t.leads} />
              <Meter label="WhatsApp" value={t.with_whatsapp} total={t.leads} />
            </div>
          )}
        </Card>
      </div>

      {/* Sources + quality */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 16 }}>
        <Card title="Lead sources" subtitle="Leads found by each source (a lead can come from several)">
          {data && (
            <BarList
              rows={data.sources.map((s) => ({
                key: s.source,
                label: SOURCE_LABELS[s.source] || capitalize(s.source.replace(/_/g, ' ')),
                value: s.leads,
              }))}
            />
          )}
        </Card>

        <Card title="Lead quality" subtitle="Realness score: how likely each lead is a real, active business">
          {data && (
            <BarList
              max={t.leads}
              rows={QUALITY_BANDS.map((q) => ({
                key: q.band,
                label: q.label,
                dot: q.dot,
                value: data.quality.find((r) => r.band === q.band)?.leads || 0,
              })).filter((r) => r.key !== 'unscored' || r.value > 0)}
              valueText={(r) => (
                <>
                  {fmt(r.value)}
                  <span style={{ color: 'var(--color-text-tertiary)' }}> · {pct(r.value, t.leads)}%</span>
                </>
              )}
            />
          )}
        </Card>
      </div>
    </motion.div>
  );
}
