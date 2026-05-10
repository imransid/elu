/**
 * QUIRLBOT / HumanForge
 * =====================
 * Three tabs:
 *   1. Rewrite  — paste text in, get a humanized rewrite using the playbook
 *   2. Playbook — view/edit banned lists, active techniques, AI tells, deprecated
 *   3. Research — run an R&D cycle (offline reasoning pass) + log history
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Sparkles,
  Copy,
  CheckCircle,
  AlertCircle,
  Pencil,
  FlaskConical,
  Plus,
  Trash2,
  RotateCcw,
  Globe,
  GlobeLock,
  RefreshCw,
} from 'lucide-react';
import {
  quirlbotRewrite,
  getQuirlbotPlaybook,
  addQuirlbotPlaybookEntry,
  removeQuirlbotPlaybookEntry,
  resetQuirlbotPlaybook,
  runQuirlbotResearchCycle,
  getQuirlbotResearchLogs,
} from '../api/client.js';

const TONES = ['Formal', 'Neutral', 'Casual'];
const INTENSITIES = ['Light', 'Medium', 'Heavy'];

const TABS = [
  { id: 'rewrite', label: 'Rewrite', icon: Pencil },
  { id: 'playbook', label: 'Playbook', icon: Sparkles },
  { id: 'research', label: 'Research', icon: FlaskConical },
];

// --- small presentational helpers ----------------------------------------

function PillRow({ label, options, value, onChange }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
      <span style={{ fontSize: '12px', fontWeight: 500, color: 'var(--color-text-secondary)' }}>
        {label}
      </span>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
        {options.map((opt) => {
          const active = value === opt;
          return (
            <button
              key={opt}
              type="button"
              className={active ? 'btn btn-primary' : 'btn btn-secondary'}
              style={{ fontSize: '12px', padding: '6px 12px' }}
              onClick={() => onChange(opt)}
            >
              {opt}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function ErrorStrip({ message }) {
  if (!message) return null;
  return (
    <div
      style={{
        marginTop: '12px',
        padding: '12px 14px',
        borderRadius: 'var(--radius-md)',
        background: 'var(--color-surface-200)',
        border: '1px solid var(--color-surface-300)',
        fontSize: '13px',
        color: 'var(--color-accent-amber)',
        display: 'flex',
        alignItems: 'flex-start',
        gap: '8px',
      }}
    >
      <AlertCircle size={18} style={{ flexShrink: 0, marginTop: '1px' }} />
      <span style={{ whiteSpace: 'pre-wrap' }}>{message}</span>
    </div>
  );
}

// --- REWRITE tab ---------------------------------------------------------

function RewriteTab() {
  const [language, setLanguage] = useState('English');
  const [tone, setTone] = useState('Neutral');
  const [intensity, setIntensity] = useState('Medium');
  const [inputText, setInputText] = useState('');
  const [outputText, setOutputText] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [copied, setCopied] = useState(false);

  const handleRewrite = async () => {
    const trimmed = inputText.trim();
    if (!trimmed) {
      setError('Paste some text to rewrite.');
      return;
    }
    setLoading(true);
    setError(null);
    setOutputText('');
    try {
      const { text } = await quirlbotRewrite({
        language: language.trim() || 'English',
        tone,
        intensity,
        text: trimmed,
      });
      setOutputText(text || '');
    } catch (e) {
      const msg = e.response?.data?.detail || e.message || 'Request failed';
      setError(typeof msg === 'string' ? msg : JSON.stringify(msg));
    } finally {
      setLoading(false);
    }
  };

  const handleCopy = async () => {
    if (!outputText) return;
    try {
      await navigator.clipboard.writeText(outputText);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError('Could not copy to clipboard.');
    }
  };

  return (
    <>
      <div
        className="glass-card"
        style={{ marginBottom: '16px', display: 'flex', flexDirection: 'column', gap: '16px' }}
      >
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: '16px',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <label style={{ fontSize: '12px', fontWeight: 500, color: 'var(--color-text-secondary)' }}>
              Output language
            </label>
            <input
              className="input"
              value={language}
              onChange={(e) => setLanguage(e.target.value)}
              placeholder="English"
            />
          </div>
          <PillRow label="Target tone" options={TONES} value={tone} onChange={setTone} />
          <PillRow
            label="Rewrite intensity"
            options={INTENSITIES}
            value={intensity}
            onChange={setIntensity}
          />
        </div>
      </div>

      <div className="quirlbot-split">
        <div
          className="glass-card"
          style={{ display: 'flex', flexDirection: 'column', minHeight: '320px' }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              marginBottom: '10px',
            }}
          >
            <span style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
              Source
            </span>
            <button
              type="button"
              className="btn btn-primary"
              onClick={handleRewrite}
              disabled={loading}
            >
              {loading ? 'Rewriting…' : 'Rewrite'}
            </button>
          </div>
          <textarea
            className="input"
            value={inputText}
            onChange={(e) => setInputText(e.target.value)}
            placeholder="Paste draft text here…"
            style={{
              flex: 1,
              minHeight: '260px',
              resize: 'vertical',
              fontFamily: 'var(--font-sans)',
              lineHeight: 1.5,
            }}
          />
        </div>

        <div
          className="glass-card"
          style={{ display: 'flex', flexDirection: 'column', minHeight: '320px' }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              marginBottom: '10px',
            }}
          >
            <span style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
              Result
            </span>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={handleCopy}
              disabled={!outputText}
            >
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
          </div>
          <textarea
            className="input"
            readOnly
            value={outputText}
            placeholder={loading ? '…' : 'Rewritten text appears here.'}
            style={{
              flex: 1,
              minHeight: '260px',
              resize: 'vertical',
              fontFamily: 'var(--font-sans)',
              lineHeight: 1.5,
              color: 'var(--color-text-primary)',
            }}
          />
        </div>
      </div>

      <ErrorStrip message={error} />
    </>
  );
}

// --- PLAYBOOK tab --------------------------------------------------------

const LIST_CATEGORIES = [
  { id: 'banned_words', label: 'Banned words', placeholder: 'delve' },
  { id: 'banned_phrases', label: 'Banned phrases', placeholder: "in today's fast-paced world" },
  { id: 'banned_transitions', label: 'Banned transitions', placeholder: 'moreover' },
];

const OBJECT_CATEGORIES = [
  { id: 'techniques', label: 'Active techniques', nameKey: 'name', descKey: 'summary' },
  { id: 'ai_tells', label: 'Known AI tells', nameKey: 'signal', descKey: 'note' },
  { id: 'deprecated', label: 'Deprecated', nameKey: 'name', descKey: 'reason' },
];

function ListCategoryCard({ category, items, onAdd, onRemove, disabled }) {
  const [draft, setDraft] = useState('');
  const handleAdd = async () => {
    const v = draft.trim();
    if (!v) return;
    await onAdd(category.id, v);
    setDraft('');
  };
  return (
    <div className="glass-card" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
      <div style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
        {category.label}{' '}
        <span style={{ color: 'var(--color-text-muted)', fontWeight: 400 }}>({items.length})</span>
      </div>
      <div style={{ display: 'flex', gap: '6px' }}>
        <input
          className="input"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={category.placeholder}
          onKeyDown={(e) => {
            if (e.key === 'Enter') handleAdd();
          }}
        />
        <button
          type="button"
          className="btn btn-primary"
          onClick={handleAdd}
          disabled={disabled || !draft.trim()}
          style={{ flexShrink: 0 }}
        >
          <Plus size={14} />
        </button>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
        {items.map((item, i) => (
          <span
            key={`${item}-${i}`}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              padding: '4px 10px',
              background: 'var(--color-surface-200)',
              border: '1px solid var(--color-surface-300)',
              borderRadius: '999px',
              fontSize: '12px',
              color: 'var(--color-text-primary)',
            }}
          >
            {item}
            <button
              type="button"
              onClick={() => onRemove(category.id, i)}
              disabled={disabled}
              aria-label={`Remove ${item}`}
              style={{
                background: 'transparent',
                border: 'none',
                color: 'var(--color-text-muted)',
                cursor: 'pointer',
                padding: 0,
                display: 'flex',
              }}
            >
              <Trash2 size={12} />
            </button>
          </span>
        ))}
        {items.length === 0 && (
          <span style={{ fontSize: '12px', color: 'var(--color-text-muted)' }}>Empty.</span>
        )}
      </div>
    </div>
  );
}

function ObjectCategoryCard({ category, items, onAdd, onRemove, disabled }) {
  const [name, setName] = useState('');
  const [desc, setDesc] = useState('');
  const handleAdd = async () => {
    const n = name.trim();
    if (!n) return;
    const entry = { [category.nameKey]: n };
    if (desc.trim()) entry[category.descKey] = desc.trim();
    await onAdd(category.id, entry);
    setName('');
    setDesc('');
  };
  return (
    <div className="glass-card" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
      <div style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
        {category.label}{' '}
        <span style={{ color: 'var(--color-text-muted)', fontWeight: 400 }}>({items.length})</span>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
        <input
          className="input"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={category.nameKey === 'signal' ? 'Signal (e.g. Uniform sentence length)' : 'Name'}
        />
        <div style={{ display: 'flex', gap: '6px' }}>
          <input
            className="input"
            value={desc}
            onChange={(e) => setDesc(e.target.value)}
            placeholder={category.descKey === 'note' ? 'Note / why this is a tell' : 'Summary'}
            onKeyDown={(e) => {
              if (e.key === 'Enter') handleAdd();
            }}
          />
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleAdd}
            disabled={disabled || !name.trim()}
            style={{ flexShrink: 0 }}
          >
            <Plus size={14} />
          </button>
        </div>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
        {items.map((item, i) => (
          <div
            key={i}
            style={{
              padding: '10px 12px',
              background: 'var(--color-surface-200)',
              border: '1px solid var(--color-surface-300)',
              borderRadius: 'var(--radius-md)',
              display: 'flex',
              alignItems: 'flex-start',
              gap: '10px',
            }}
          >
            <div style={{ flex: 1, minWidth: 0 }}>
              <div
                style={{
                  fontSize: '13px',
                  fontWeight: 600,
                  color: 'var(--color-text-primary)',
                }}
              >
                {item[category.nameKey] || item.name || item.signal || '(unnamed)'}
              </div>
              {(item[category.descKey] || item.summary || item.note || item.reason) && (
                <div
                  style={{
                    fontSize: '12px',
                    color: 'var(--color-text-secondary)',
                    marginTop: '2px',
                  }}
                >
                  {item[category.descKey] || item.summary || item.note || item.reason}
                </div>
              )}
              {(item.date_added || item.retired_at) && (
                <div
                  style={{
                    fontSize: '11px',
                    color: 'var(--color-text-muted)',
                    marginTop: '4px',
                  }}
                >
                  {item.retired_at ? 'retired ' : 'added '}
                  {(item.retired_at || item.date_added || '').slice(0, 10)}
                </div>
              )}
            </div>
            <button
              type="button"
              onClick={() => onRemove(category.id, i)}
              disabled={disabled}
              aria-label="Remove entry"
              className="btn btn-secondary"
              style={{ padding: '4px 8px' }}
            >
              <Trash2 size={12} />
            </button>
          </div>
        ))}
        {items.length === 0 && (
          <span style={{ fontSize: '12px', color: 'var(--color-text-muted)' }}>Empty.</span>
        )}
      </div>
    </div>
  );
}

function PlaybookTab() {
  const [playbook, setPlaybook] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const { playbook: pb } = await getQuirlbotPlaybook();
      setPlaybook(pb);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || 'Failed to load playbook');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleAdd = async (category, value) => {
    setSaving(true);
    try {
      const { playbook: pb } = await addQuirlbotPlaybookEntry({ category, value });
      setPlaybook(pb);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || 'Failed to add entry');
    } finally {
      setSaving(false);
    }
  };

  const handleRemove = async (category, index) => {
    setSaving(true);
    try {
      const { playbook: pb } = await removeQuirlbotPlaybookEntry({ category, index });
      setPlaybook(pb);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || 'Failed to remove entry');
    } finally {
      setSaving(false);
    }
  };

  const handleReset = async () => {
    if (!window.confirm('Reset playbook to built-in defaults? Your additions will be lost.')) return;
    setSaving(true);
    try {
      const { playbook: pb } = await resetQuirlbotPlaybook();
      setPlaybook(pb);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || 'Failed to reset');
    } finally {
      setSaving(false);
    }
  };

  if (loading || !playbook) {
    return (
      <div
        style={{
          padding: '40px',
          textAlign: 'center',
          color: 'var(--color-text-muted)',
          fontSize: '13px',
        }}
      >
        Loading playbook…
      </div>
    );
  }

  return (
    <>
      <div
        className="glass-card"
        style={{
          marginBottom: '16px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '12px',
        }}
      >
        <div>
          <div
            style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}
          >
            Playbook v{playbook.version}
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-text-muted)', marginTop: '2px' }}>
            updated {(playbook.updated_at || 'never').toString().slice(0, 19).replace('T', ' ')}
          </div>
        </div>
        <div style={{ display: 'flex', gap: '8px' }}>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={refresh}
            disabled={saving}
          >
            <RefreshCw size={14} /> Reload
          </button>
          <button
            type="button"
            className="btn btn-danger"
            onClick={handleReset}
            disabled={saving}
          >
            <RotateCcw size={14} /> Reset to defaults
          </button>
        </div>
      </div>

      <div className="quirlbot-playbook-grid">
        {LIST_CATEGORIES.map((cat) => (
          <ListCategoryCard
            key={cat.id}
            category={cat}
            items={playbook[cat.id] || []}
            onAdd={handleAdd}
            onRemove={handleRemove}
            disabled={saving}
          />
        ))}
        {OBJECT_CATEGORIES.map((cat) => (
          <ObjectCategoryCard
            key={cat.id}
            category={cat}
            items={playbook[cat.id] || []}
            onAdd={handleAdd}
            onRemove={handleRemove}
            disabled={saving}
          />
        ))}
      </div>

      <ErrorStrip message={error} />
    </>
  );
}

// --- RESEARCH tab --------------------------------------------------------

function ResearchTab() {
  const [logs, setLogs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState(null);
  const [openIds, setOpenIds] = useState(() => new Set());

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const { logs: list } = await getQuirlbotResearchLogs();
      setLogs(Array.isArray(list) ? list : []);
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || 'Failed to load logs');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleRun = async () => {
    setRunning(true);
    setError(null);
    try {
      await runQuirlbotResearchCycle();
      await refresh();
      setOpenIds(new Set([0]));
    } catch (e) {
      setError(e.response?.data?.detail || e.message || 'Failed to run research cycle');
    } finally {
      setRunning(false);
    }
  };

  const toggle = (i) => {
    setOpenIds((prev) => {
      const next = new Set(prev);
      if (next.has(i)) next.delete(i);
      else next.add(i);
      return next;
    });
  };

  return (
    <>
      <div
        className="glass-card"
        style={{
          marginBottom: '16px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '12px',
        }}
      >
        <div style={{ maxWidth: '560px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <GlobeLock size={16} style={{ color: 'var(--color-accent-amber)' }} />
            <span
              style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}
            >
              Offline reasoning pass
            </span>
          </div>
          <p
            style={{
              fontSize: '12px',
              color: 'var(--color-text-secondary)',
              marginTop: '4px',
              lineHeight: 1.5,
            }}
          >
            This process has no live web access. Running a cycle will produce a dated log
            reasoning from the current playbook and any prior logs — honestly, without
            inventing citations.
          </p>
        </div>
        <div style={{ display: 'flex', gap: '8px' }}>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={refresh}
            disabled={loading || running}
          >
            <RefreshCw size={14} /> Reload
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleRun}
            disabled={running}
          >
            <FlaskConical size={14} /> {running ? 'Running cycle…' : 'Run R&D cycle'}
          </button>
        </div>
      </div>

      {loading ? (
        <div
          style={{
            padding: '40px',
            textAlign: 'center',
            color: 'var(--color-text-muted)',
            fontSize: '13px',
          }}
        >
          Loading logs…
        </div>
      ) : logs.length === 0 ? (
        <div
          className="glass-card"
          style={{
            padding: '32px',
            textAlign: 'center',
            color: 'var(--color-text-muted)',
            fontSize: '13px',
          }}
        >
          No research logs yet. Run your first cycle.
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          {logs.map((log, i) => {
            const open = openIds.has(i);
            return (
              <div key={i} className="glass-card" style={{ padding: '0' }}>
                <button
                  type="button"
                  onClick={() => toggle(i)}
                  style={{
                    width: '100%',
                    background: 'transparent',
                    border: 'none',
                    padding: '14px 16px',
                    cursor: 'pointer',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '12px',
                    textAlign: 'left',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {log.has_web_access ? (
                    <Globe size={14} style={{ color: 'var(--color-accent-green)' }} />
                  ) : (
                    <GlobeLock size={14} style={{ color: 'var(--color-accent-amber)' }} />
                  )}
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: '13px', fontWeight: 600 }}>
                      {(log.date || '').slice(0, 19).replace('T', ' ')}
                    </div>
                    <div
                      style={{
                        fontSize: '12px',
                        color: 'var(--color-text-secondary)',
                        marginTop: '2px',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {log.summary || 'Log entry'}
                    </div>
                  </div>
                  <span style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
                    {log.model || 'unknown model'} · pb v{log.playbook_version ?? '?'}
                  </span>
                </button>
                <AnimatePresence initial={false}>
                  {open && (
                    <motion.div
                      initial={{ height: 0, opacity: 0 }}
                      animate={{ height: 'auto', opacity: 1 }}
                      exit={{ height: 0, opacity: 0 }}
                      style={{ overflow: 'hidden' }}
                    >
                      <pre
                        style={{
                          margin: 0,
                          padding: '14px 16px',
                          borderTop: '1px solid var(--color-surface-300)',
                          fontFamily: 'var(--font-sans)',
                          fontSize: '12.5px',
                          lineHeight: 1.55,
                          whiteSpace: 'pre-wrap',
                          wordBreak: 'break-word',
                          color: 'var(--color-text-primary)',
                        }}
                      >
                        {log.body || ''}
                      </pre>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            );
          })}
        </div>
      )}

      <ErrorStrip message={error} />
    </>
  );
}

// --- main screen ---------------------------------------------------------

export default function Quirlbot() {
  const [tab, setTab] = useState('rewrite');

  const content = useMemo(() => {
    if (tab === 'playbook') return <PlaybookTab />;
    if (tab === 'research') return <ResearchTab />;
    return <RewriteTab />;
  }, [tab]);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{ height: '100%', overflow: 'auto', padding: '24px' }}
    >
      <div style={{ marginBottom: '16px' }}>
        <h1
          style={{
            fontSize: '22px',
            fontWeight: 700,
            color: 'var(--color-text-primary)',
            display: 'flex',
            alignItems: 'center',
            gap: '10px',
          }}
        >
          <Sparkles size={24} style={{ color: 'var(--color-brand-500)' }} />
          QUIRLBOT
          <span
            style={{
              fontSize: '11px',
              fontWeight: 600,
              letterSpacing: '0.5px',
              textTransform: 'uppercase',
              color: 'var(--color-brand-300)',
              background: 'rgba(109, 40, 217, 0.15)',
              border: '1px solid var(--color-brand-700)',
              padding: '3px 8px',
              borderRadius: '999px',
            }}
          >
            HumanForge
          </span>
        </h1>
        <p
          style={{
            fontSize: '13px',
            color: 'var(--color-text-secondary)',
            marginTop: '8px',
            maxWidth: '760px',
          }}
        >
          A self-improving rewrite agent. Edit the playbook, run R&D cycles, and push
          humanization forward as detectors catch up. Runs on your local Ollama model from{' '}
          <span style={{ color: 'var(--color-text-tertiary)' }}>Settings → AI Configuration</span>.
        </p>
      </div>

      <div
        style={{
          display: 'flex',
          gap: '4px',
          marginBottom: '16px',
          borderBottom: '1px solid var(--color-surface-300)',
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
                display: 'inline-flex',
                alignItems: 'center',
                gap: '6px',
                padding: '10px 14px',
                background: 'transparent',
                border: 'none',
                borderBottom: active
                  ? '2px solid var(--color-brand-500)'
                  : '2px solid transparent',
                marginBottom: '-1px',
                cursor: 'pointer',
                fontFamily: 'var(--font-sans)',
                fontSize: '13px',
                fontWeight: active ? 600 : 500,
                color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                transition: 'color 0.15s ease, border-color 0.15s ease',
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
