/**
 * EluInstnt — Running tab of the New Pipeline screen
 * ===================================================
 * One card per pipeline still running, with the phase it's in and a real
 * progress bar, plus the runs that finished in the last 24 hours so a run
 * that completes while you watch doesn't just vanish.
 *
 * A run goes through two measurable phases (workers/pipeline.py):
 *   1. Finding businesses — leads_scraped climbs as each one is saved;
 *      there's no known total, so the bar is indeterminate.
 *   2. Analyzing + writing — every kept lead is analyzed and drafted in
 *      turn, so leads_analyzed / leads_scraped is the real progress.
 */

import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import { ArrowRight, Brain, Clock, Loader2, Search, Sparkles, X } from 'lucide-react';
import { cancelPipeline } from '../api/client.js';
import { useConfirm } from './ConfirmDialog.jsx';

const DAY_MS = 24 * 60 * 60 * 1000;

const place = (location) => {
  const parts = (location || '').split(',').map((s) => s.trim()).filter(Boolean);
  return parts.length > 1 ? `${parts[0]}, ${parts[parts.length - 1]}` : parts[0] || '';
};

const clock = (iso) =>
  iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';

function duration(ms) {
  const mins = Math.max(0, Math.floor(ms / 60000));
  if (mins < 1) return 'under a minute';
  const h = Math.floor(mins / 60);
  return h ? `${h}h ${String(mins % 60).padStart(2, '0')}m` : `${mins}m`;
}

// Re-render every 30s so "running for" stays current between polls.
function useNow(ms = 30000) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

function ProgressBar({ value }) {
  return (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={value == null ? undefined : Math.round(value * 100)}
      style={{
        position: 'relative',
        height: 6,
        borderRadius: 999,
        background: 'var(--color-surface-300)',
        overflow: 'hidden',
      }}
    >
      {value == null ? (
        <motion.div
          animate={{ x: ['-100%', '260%'] }}
          transition={{ repeat: Infinity, duration: 1.6, ease: 'easeInOut' }}
          style={{
            position: 'absolute',
            inset: 0,
            width: '40%',
            borderRadius: 999,
            background: 'var(--color-accent-blue)',
          }}
        />
      ) : (
        <div
          style={{
            height: '100%',
            width: `${Math.max(2, value * 100)}%`,
            borderRadius: 999,
            background: 'var(--color-brand-500)',
            transition: 'width 0.6s ease',
          }}
        />
      )}
    </div>
  );
}

function Stat({ label, value, color }) {
  return (
    <div style={{ display: 'flex', alignItems: 'baseline', gap: 5 }}>
      <span style={{ fontSize: 15, fontWeight: 700, color }}>{value}</span>
      <span style={{ fontSize: 11, color: 'var(--color-text-tertiary)' }}>{label}</span>
    </div>
  );
}

function RunCard({ run, typeLabel, highlighted, now, onOpen, onCancel }) {
  const scraped = run.leads_scraped || 0;
  const analyzed = run.leads_analyzed || 0;
  const analyzing = analyzed > 0;
  const progress = analyzing && scraped ? Math.min(1, analyzed / scraped) : null;
  const PhaseIcon = analyzing ? Brain : Search;

  return (
    <motion.div
      layout
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      className="glass-card"
      style={{
        padding: 16,
        display: 'flex',
        flexDirection: 'column',
        gap: 12,
        borderColor: highlighted ? 'var(--color-brand-500)' : undefined,
        boxShadow: highlighted ? 'var(--shadow-glow)' : undefined,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <Loader2 size={16} className="animate-spin" color="var(--color-accent-cyan)" style={{ flexShrink: 0 }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--color-text-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {typeLabel(run.business_type)} in {place(run.location)}
          </div>
          <div style={{ fontSize: 12, color: 'var(--color-text-tertiary)', display: 'flex', alignItems: 'center', gap: 6, marginTop: 2 }}>
            <span>Pipeline #{run.id}</span>
            <span aria-hidden="true">·</span>
            <Clock size={11} />
            <span>
              Started {clock(run.started_at)} · running for {duration(now - new Date(run.started_at).getTime())}
            </span>
          </div>
        </div>
        <button className="btn btn-secondary" style={{ padding: '6px 12px' }} onClick={() => onOpen(run.id)}>
          View details
          <ArrowRight size={14} />
        </button>
        <button
          className="btn btn-ghost"
          style={{ padding: '6px 10px', color: 'var(--color-text-tertiary)' }}
          onClick={() => onCancel(run)}
          title="Stop this pipeline"
        >
          <X size={14} />
          Cancel
        </button>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--color-text-secondary)' }}>
          <PhaseIcon size={13} color={analyzing ? 'var(--color-brand-300)' : 'var(--color-accent-blue)'} />
          <span style={{ flex: 1 }}>
            {analyzing
              ? 'Step 2 of 2 · Analyzing websites and writing emails'
              : 'Step 1 of 2 · Finding businesses and their contacts'}
          </span>
          <span style={{ fontWeight: 600, color: 'var(--color-text-primary)' }}>
            {analyzing ? `${analyzed} of ${scraped} · ${Math.round(progress * 100)}%` : `${scraped} found so far`}
          </span>
        </div>
        <ProgressBar value={progress} />
      </div>

      <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap' }}>
        <Stat label="found" value={scraped} color="var(--color-accent-blue)" />
        <Stat label="pruned" value={run.leads_dropped || 0} color="var(--color-text-secondary)" />
        <Stat label="analyzed" value={analyzed} color="var(--color-brand-300)" />
        <Stat label="sent" value={run.emails_sent || 0} color="var(--color-accent-green)" />
      </div>
    </motion.div>
  );
}

const FINISHED_BADGE = {
  completed: ['badge-completed', 'Completed'],
  failed: ['badge-failed', 'Failed'],
  cancelled: ['badge-cancelled', 'Cancelled'],
};

function FinishedRow({ run, typeLabel, onOpen, last }) {
  const [cls, label] = FINISHED_BADGE[run.status] || ['badge-cancelled', run.status];
  return (
    <button
      type="button"
      onClick={() => onOpen(run.id)}
      onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--color-surface-200)'; }}
      onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent'; }}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 12,
        width: '100%',
        padding: '10px 14px',
        background: 'transparent',
        border: 'none',
        borderBottom: last ? 'none' : '1px solid var(--color-surface-300)',
        textAlign: 'left',
        cursor: 'pointer',
        fontFamily: 'var(--font-sans)',
      }}
    >
      <span className={`badge ${cls}`} style={{ flexShrink: 0, minWidth: 78, justifyContent: 'center' }}>{label}</span>
      <span style={{ flex: 1, minWidth: 0 }}>
        <span style={{ display: 'block', fontSize: 13, color: 'var(--color-text-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {typeLabel(run.business_type)} in {place(run.location)}
          <span style={{ color: 'var(--color-text-tertiary)' }}> · #{run.id}</span>
        </span>
        {run.error_message && (
          <span style={{ display: 'block', fontSize: 11, color: 'var(--color-text-tertiary)', marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {run.error_message}
          </span>
        )}
      </span>
      <span style={{ fontSize: 12, color: 'var(--color-text-secondary)', whiteSpace: 'nowrap' }}>
        {run.leads_scraped || 0} leads
      </span>
      <span style={{ fontSize: 12, color: 'var(--color-text-tertiary)', whiteSpace: 'nowrap', minWidth: 90, textAlign: 'right' }}>
        {clock(run.finished_at || run.started_at)}
      </span>
      <ArrowRight size={14} color="var(--color-text-tertiary)" />
    </button>
  );
}

function SectionTitle({ children }) {
  return (
    <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--color-text-secondary)', textTransform: 'uppercase', letterSpacing: 0.5 }}>
      {children}
    </div>
  );
}

export default function RunningPipelines({ runs, typeLabel, highlightId, onNewSearch, onChanged }) {
  const navigate = useNavigate();
  const confirm = useConfirm();
  const now = useNow();
  const open = (id) => navigate(`/pipeline/${id}`);

  async function handleCancel(run) {
    const ok = await confirm({
      title: `Cancel pipeline #${run.id}?`,
      message:
        `It stops looking for ${typeLabel(run.business_type)} in ${place(run.location)}. ` +
        'Leads already found stay in your Leads list.',
      confirmLabel: 'Cancel pipeline',
      cancelLabel: 'Keep running',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await cancelPipeline(run.id);
    } finally {
      onChanged();
    }
  }

  if (runs == null) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--color-text-tertiary)', fontSize: 13 }}>
        <Loader2 size={16} className="animate-spin" /> Loading pipelines…
      </div>
    );
  }

  const running = runs.filter((r) => r.status === 'running');
  const finished = runs
    .filter((r) => r.status !== 'running' && now - new Date(r.finished_at || r.started_at).getTime() < DAY_MS)
    .slice(0, 8);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 24 }}>
      <section style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <SectionTitle>Running now ({running.length})</SectionTitle>
        {running.length === 0 ? (
          <div
            className="glass-card"
            style={{ display: 'flex', alignItems: 'center', gap: 14, padding: 20 }}
          >
            <Sparkles size={20} color="var(--color-text-tertiary)" />
            <div style={{ flex: 1 }}>
              <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--color-text-primary)' }}>
                No pipelines running
              </div>
              <div style={{ fontSize: 12, color: 'var(--color-text-tertiary)', marginTop: 2 }}>
                Start one from the New search tab. Its progress shows up here.
              </div>
            </div>
            <button className="btn btn-primary" onClick={onNewSearch}>
              <Search size={14} />
              New search
            </button>
          </div>
        ) : (
          running.map((run) => (
            <RunCard
              key={run.id}
              run={run}
              typeLabel={typeLabel}
              highlighted={run.id === highlightId}
              now={now}
              onOpen={open}
              onCancel={handleCancel}
            />
          ))
        )}
      </section>

      {finished.length > 0 && (
        <section style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <SectionTitle>Finished in the last 24 hours</SectionTitle>
          <div
            style={{
              border: '1px solid var(--color-surface-300)',
              borderRadius: 'var(--radius-lg)',
              background: 'var(--color-surface-150)',
              overflow: 'hidden',
            }}
          >
            {finished.map((run, i) => (
              <FinishedRow
                key={run.id}
                run={run}
                typeLabel={typeLabel}
                onOpen={open}
                last={i === finished.length - 1}
              />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
