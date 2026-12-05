/**
 * EluInstnt — Pipeline Live View
 * Shows real-time progress of a running pipeline. Stages and counts sit in
 * one row; the leads table (and its CSV) uses the shared lead columns.
 *
 * Polling strategy: 1.5s while running, immediate one-shot refresh on
 * terminal transitions, then the interval is cleared so we stop hammering
 * the DB once the run is completed / cancelled / failed.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { motion } from 'framer-motion';
import {
  AlertCircle,
  ArrowLeft,
  Brain,
  CheckCircle,
  Download,
  Filter,
  Loader2,
  Mail,
  Search,
  Send,
  X,
} from 'lucide-react';
import { cancelPipeline, exportLeadsCsv, getPipelineRun } from '../api/client.js';
import { ColumnsMenu, useLeadColumns } from '../lib/leadColumns.jsx';

const STAGES = [
  { key: 'scraping', label: 'Scraping', icon: Search, color: 'var(--color-accent-blue)' },
  { key: 'analyzing', label: 'Analyzing', icon: Brain, color: 'var(--color-brand-500)' },
  { key: 'writing', label: 'Writing', icon: Mail, color: 'var(--color-accent-cyan)' },
  { key: 'sending', label: 'Sending', icon: Send, color: 'var(--color-accent-green)' },
];

const TERMINAL = new Set(['completed', 'cancelled', 'failed']);
const POLL_MS = 1500;

export default function PipelineLive() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [run, setRun] = useState(null);
  const [leads, setLeads] = useState([]);
  const [cancelling, setCancelling] = useState(false);
  const columns = useLeadColumns();

  const fetchIdRef = useRef(0);
  const fetchData = useCallback(async () => {
    const myId = ++fetchIdRef.current;
    try {
      const data = await getPipelineRun(id);
      if (myId !== fetchIdRef.current) return; // stale
      setRun(data.run);
      setLeads(data.leads || []);
    } catch {
      /* handled by axios interceptor */
    }
  }, [id]);

  useEffect(() => {
    let cancelled = false;
    let interval;

    const tick = async () => {
      await fetchData();
      if (cancelled) return;
      // Stop polling once the run is terminal.
      if (run && TERMINAL.has(run.status)) return;
    };

    tick(); // initial load
    interval = setInterval(() => {
      // If the run just reached a terminal state, clear the interval
      // here so we don't issue yet another request.
      if (run && TERMINAL.has(run.status)) {
        clearInterval(interval);
        return;
      }
      fetchData();
    }, POLL_MS);

    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [fetchData, run?.status]);

  const [downloading, setDownloading] = useState(false);
  const handleDownload = async () => {
    setDownloading(true);
    try {
      await exportLeadsCsv({ pipelineRunId: id, columns: columns.ids });
    } catch (err) {
      window.alert(`Download failed: ${err.message}`);
    }
    setDownloading(false);
  };

  const handleCancel = async () => {
    setCancelling(true);
    try {
      await cancelPipeline(id);
      await fetchData();
    } catch {
      /* ignore */
    }
    setCancelling(false);
  };

  const isRunning = run?.status === 'running';
  const isTerminal = run ? TERMINAL.has(run.status) : false;
  const currentStage = !run
    ? 0
    : run.emails_sent > 0 ? 3
    : run.leads_analyzed > 0 ? 2
    : run.leads_scraped > 0 ? 1
    : 0;

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{ height: '100%', display: 'flex', flexDirection: 'column', padding: '24px', gap: '20px' }}
    >
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <button className="btn btn-ghost" onClick={() => navigate('/pipeline/new?tab=running')} style={{ padding: '6px' }} aria-label="Back to running pipelines">
            <ArrowLeft size={18} />
          </button>
          <div>
            <h1 style={{ fontSize: '20px', fontWeight: 700, color: 'var(--color-text-primary)' }}>Pipeline #{id}</h1>
            <p style={{ fontSize: '13px', color: 'var(--color-text-tertiary)' }}>
              {run ? `${run.location} — ${run.business_type}` : 'Loading…'}
            </p>
          </div>
        </div>
        {isRunning && (
          <button className="btn btn-danger" onClick={handleCancel} disabled={cancelling}>
            <X size={14} />
            {cancelling ? 'Cancelling…' : 'Cancel'}
          </button>
        )}
        {run?.status === 'completed' && <span className="badge badge-completed">✓ Completed</span>}
        {run?.status === 'cancelled' && <span className="badge badge-cancelled">Cancelled</span>}
        {run?.status === 'failed' && <span className="badge badge-bounced">Failed</span>}
      </div>

      {run?.status === 'failed' && (
        <div style={{
          display: 'flex',
          alignItems: 'flex-start',
          gap: '10px',
          padding: '14px 16px',
          background: 'rgba(239,68,68,0.08)',
          border: '1px solid rgba(239,68,68,0.3)',
          borderRadius: 'var(--radius-lg)',
          color: 'var(--color-text-primary)',
        }}>
          <AlertCircle size={16} style={{ color: '#ef4444', flexShrink: 0, marginTop: '1px' }} />
          <div>
            <div style={{ fontWeight: 600, fontSize: '13px', color: '#ef4444', marginBottom: '2px' }}>
              Pipeline failed
            </div>
            <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', lineHeight: 1.5 }}>
              {run.error_message || 'An unexpected error occurred. Check the backend logs for details.'}
            </div>
          </div>
        </div>
      )}

      {/* Completed runs carry a note here when nothing usable was scraped. */}
      {run?.status === 'completed' && run.error_message && (
        <div style={{
          display: 'flex',
          alignItems: 'flex-start',
          gap: '10px',
          padding: '14px 16px',
          background: 'rgba(245,158,11,0.08)',
          border: '1px solid rgba(245,158,11,0.3)',
          borderRadius: 'var(--radius-lg)',
          color: 'var(--color-text-primary)',
        }}>
          <AlertCircle size={16} style={{ color: '#f59e0b', flexShrink: 0, marginTop: '1px' }} />
          <div>
            <div style={{ fontWeight: 600, fontSize: '13px', color: '#f59e0b', marginBottom: '2px' }}>
              No leads from this run
            </div>
            <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', lineHeight: 1.5 }}>
              {run.error_message}
            </div>
          </div>
        </div>
      )}

      {/* Stages and counts share one row (wraps on a narrow window). */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        flexWrap: 'wrap',
        rowGap: 12,
        padding: '14px 8px',
        background: 'var(--color-surface-150)',
        borderRadius: 'var(--radius-lg)',
        border: '1px solid var(--color-surface-300)',
      }}>
        <div style={{ display: 'flex', flex: '1 1 380px' }}>
          {STAGES.map((stage, idx) => {
            const isActive = idx === currentStage && isRunning;
            const isDone = idx < currentStage || run?.status === 'completed';
            return (
              <div key={stage.key} style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '6px' }}>
                <div style={{
                  width: 34, height: 34, borderRadius: '50%',
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                  background: isDone ? stage.color : isActive ? `${stage.color}33` : 'var(--color-surface-300)',
                  color: isDone ? 'white' : isActive ? stage.color : 'var(--color-text-muted)',
                }}>
                  {isActive ? (
                    <motion.div animate={{ rotate: 360 }} transition={{ repeat: Infinity, duration: 1, ease: 'linear' }}>
                      <Loader2 size={17} />
                    </motion.div>
                  ) : isDone ? (
                    <CheckCircle size={17} />
                  ) : (
                    <stage.icon size={17} />
                  )}
                </div>
                <span style={{
                  fontSize: '11px',
                  fontWeight: isActive ? 600 : 400,
                  color: isActive ? 'var(--color-text-primary)' : isDone ? stage.color : 'var(--color-text-muted)',
                }}>
                  {stage.label}
                </span>
              </div>
            );
          })}
        </div>

        <div aria-hidden="true" style={{ width: 1, alignSelf: 'stretch', background: 'var(--color-surface-300)' }} />

        <div style={{ display: 'flex', flex: '1 1 380px' }}>
          {[
            { label: 'Scraped', value: run?.leads_scraped || 0, color: 'var(--color-accent-blue)' },
            {
              label: 'Pruned',
              value: run?.leads_dropped || 0,
              color: 'var(--color-text-secondary)',
              hint: 'Leads auto-removed because they had no website AND no email — nothing for us to act on.',
              icon: Filter,
            },
            { label: 'Analyzed', value: run?.leads_analyzed || 0, color: 'var(--color-brand-500)' },
            { label: 'Sent', value: run?.emails_sent || 0, color: 'var(--color-accent-green)' },
          ].map((s) => (
            <div key={s.label} style={{ flex: 1, textAlign: 'center' }} title={s.hint || undefined}>
              <div style={{ fontSize: '24px', fontWeight: 700, lineHeight: 1.15, color: s.color }}>{s.value}</div>
              <div
                style={{
                  fontSize: '11px',
                  color: 'var(--color-text-tertiary)',
                  marginTop: '4px',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 4,
                }}
              >
                {s.icon ? <s.icon size={11} /> : null}
                {s.label}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Table toolbar: the shared Columns choice also shapes the CSV. */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: -8 }}>
        <span style={{ flex: 1, fontSize: 13, color: 'var(--color-text-tertiary)' }}>
          <strong style={{ color: 'var(--color-text-primary)' }}>{leads.length}</strong> leads
        </span>
        <ColumnsMenu columns={columns} />
        <button
          className="btn btn-secondary"
          onClick={handleDownload}
          disabled={downloading || leads.length === 0}
          title="Download these leads as CSV, with the columns shown"
        >
          {downloading ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
          Download CSV
        </button>
      </div>

      <div style={{ flex: 1, overflow: 'auto', borderRadius: 'var(--radius-lg)', border: '1px solid var(--color-surface-300)', background: 'var(--color-surface-100)' }}>
        <table className="data-table">
          <thead>
            <tr>
              {columns.shown.map((c) => (
                <th key={c.id}>{c.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {leads.length === 0 ? (
              <tr>
                <td colSpan={columns.shown.length} style={{ textAlign: 'center', padding: '40px', color: 'var(--color-text-muted)' }}>
                  {isRunning ? (
                    // Scraping gathers every source before saving anything, so
                    // "0" for a few minutes is normal — say so, or it looks stuck.
                    <>
                      <div style={{ color: 'var(--color-text-secondary)', fontWeight: 500 }}>
                        Searching Google Maps, OpenStreetMap and Overture…
                      </div>
                      <div style={{ marginTop: 6, lineHeight: 1.6 }}>
                        Leads appear here once collection finishes — usually a few minutes.
                        <br />
                        You can leave this page; the pipeline keeps running in the background.
                      </div>
                    </>
                  ) : isTerminal ? 'No leads' : 'Loading…'}
                </td>
              </tr>
            ) : leads.map((lead, idx) => (
              <motion.tr
                key={lead.id}
                initial={{ opacity: 0, x: -10 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ delay: Math.min(idx * 0.02, 0.6) }}
                onClick={() => navigate(`/leads/${lead.id}`)}
                style={{ cursor: 'pointer' }}
              >
                {columns.shown.map((c) => (
                  <td key={c.id} style={{ paddingTop: 10, paddingBottom: 10 }}>
                    {c.render(lead)}
                  </td>
                ))}
              </motion.tr>
            ))}
          </tbody>
        </table>
      </div>
    </motion.div>
  );
}
