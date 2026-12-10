/**
 * EluInstnt — Bulk Send Modal
 * =============================
 * Status-aware bulk mailer surfaced as a modal overlay on the Leads
 * dashboard. Three phases:
 *
 *   1. PRE-SEND
 *      • Email (To / From / Message / Subject / body, laid out like the
 *        single-send dialog, stepping through the messages that will go out)
 *      • Audience breakdown (matching / ready / skip)
 *      • Tracking pipeline diagnostic (SMTP / pixel / IMAP)
 *      • Throttle + tracking config
 *
 *   2. SENDING
 *      • Live progress bar + per-bucket counters
 *      • Streaming log (poll-based, since_seq incremental)
 *
 *   3. DONE
 *      • Final stats + Close
 *
 * The modal is dumb about *what* is being sent — it just passes the
 * dashboard's current filter through to /api/bulk-send/start and the
 * server picks every draft email whose lead matches.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Loader2,
  Mail,
  Send,
  Settings as SettingsIcon,
  Wifi,
  X,
  XCircle,
  Zap,
  RefreshCw,
} from "lucide-react";
import {
  accountLabel,
  bulkSendCancel,
  bulkSendPreview,
  bulkSendProgress,
  bulkSendSample,
  bulkSendStart,
  getTrackingDiagnostic,
  listMailerAccounts,
  listMessageTemplates,
  repairTracking,
} from "../api/client.js";
import { looksLikeHtml } from "../lib/emailHtml.js";
import EmailBody from "./EmailBody.jsx";

const STATUS_LABEL = {
  "": "All Status",
  new: "New",
  draft: "Draft",
  sent: "Sent",
  opened: "Opened",
  replied: "Replied",
  bounced: "Bounced",
  failed: "Failed",
};

// Every Leads-screen filter in force, so the modal never says "All" while a
// type / signal / quality filter is narrowing the audience.
function describeFilter(f = {}) {
  const parts = [`Status: ${STATUS_LABEL[f.status || ""] || f.status}`];
  if (f.business_type) parts.push(`Type: ${f.business_type}`);
  if (f.signal_type) parts.push(`Signal: ${f.signal_type === "funding" ? "in the news" : f.signal_type}`);
  else if (f.min_signal) parts.push("Signal: hot");
  else if (f.has_signal) parts.push("Signal: any");
  if (f.min_realness) parts.push(`Realness ≥ ${f.min_realness}`);
  if (f.search) parts.push(`Search: “${f.search}”`);
  return parts.join(" · ");
}

const PROBE_LABEL = {
  smtp: "SMTP delivery",
  pixel: "Open-pixel endpoint",
  imap: "Reply detection (IMAP)",
};

const POLL_MS = 700;

/* --------------------------------------------------------------------------
   Pure helpers
   -------------------------------------------------------------------------- */

function classNames(...xs) {
  return xs.filter(Boolean).join(" ");
}

function fmtTs(unix) {
  if (!unix) return "";
  return new Date(unix * 1000).toLocaleTimeString();
}

/* --------------------------------------------------------------------------
   Component
   -------------------------------------------------------------------------- */

export default function BulkSendModal({
  open,
  onClose,
  filter,
  onJobComplete,
  accountId: defaultAccountId = 0, // sending account (0 = .env Default)
  title, // optional audience name, e.g. a saved search list
}) {
  // From account — preset by the caller, changeable here like single send.
  const [accounts, setAccounts] = useState([]);
  const [accountId, setAccountId] = useState(defaultAccountId);

  // ----- pre-send state -----
  const [preview, setPreview] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewErr, setPreviewErr] = useState("");

  const [diag, setDiag] = useState(null);
  const [diagLoading, setDiagLoading] = useState(false);
  const [repairing, setRepairing] = useState(false);

  const [ratePerMin, setRatePerMin] = useState(30);
  const [dailyCap, setDailyCap] = useState(500);
  const [trackOpen, setTrackOpen] = useState(true);
  const [trackReply, setTrackReply] = useState(true);

  // Message source: 0 = each lead's own draft, else a saved template id.
  const [templates, setTemplates] = useState([]);
  const [templateId, setTemplateId] = useState(0);
  const sendFilter = useMemo(
    () => (templateId ? { ...filter, template_id: templateId } : filter),
    [filter, templateId],
  );

  // Email preview: one message exactly as it will go out, stepped by index.
  const [sample, setSample] = useState(null);
  const [sampleIndex, setSampleIndex] = useState(0);
  const [sampleLoading, setSampleLoading] = useState(false);
  const pickTemplate = (id) => {
    setTemplateId(id);
    setSampleIndex(0);
  };

  // ----- send phase state -----
  // phase: "pre" | "sending" | "done"
  const [phase, setPhase] = useState("pre");
  const [jobId, setJobId] = useState(null);
  const [snapshot, setSnapshot] = useState(null);
  const [logLines, setLogLines] = useState([]);
  const lastSeqRef = useRef(0);
  const pollTimerRef = useRef(null);

  /* -- load preview + diagnostic when the modal opens -- */
  const loadPreview = useCallback(async () => {
    setPreviewLoading(true);
    setPreviewErr("");
    try {
      const data = await bulkSendPreview(sendFilter);
      setPreview(data);
    } catch (err) {
      setPreviewErr(err?.response?.data?.detail || err.message);
    } finally {
      setPreviewLoading(false);
    }
  }, [sendFilter]);

  const loadDiag = useCallback(async () => {
    setDiagLoading(true);
    try {
      const data = await getTrackingDiagnostic(accountId);
      setDiag(data);
    } catch (err) {
      // Soft-fail — diag is informational, not blocking
      setDiag({
        status: "down",
        probes: [
          {
            name: "smtp",
            ok: false,
            message: "Diagnostic unreachable: " + err.message,
          },
          { name: "pixel", ok: false, message: "" },
          { name: "imap", ok: false, message: "" },
        ],
      });
    } finally {
      setDiagLoading(false);
    }
  }, [accountId]);

  useEffect(() => {
    if (!open) return;
    // reset to pre-send phase every time the modal is reopened
    setPhase("pre");
    setJobId(null);
    setSnapshot(null);
    setLogLines([]);
    lastSeqRef.current = 0;
    setTemplateId(0);
    setSampleIndex(0);
    setAccountId(defaultAccountId);
    listMessageTemplates()
      .then((data) => setTemplates(data.templates || []))
      .catch(() => setTemplates([]));
    listMailerAccounts()
      .then((data) => setAccounts(data.accounts || []))
      .catch(() => setAccounts([]));
  }, [open, defaultAccountId]);

  // Its own effect so changing the From account re-probes without resetting.
  useEffect(() => {
    if (open) loadDiag();
  }, [open, loadDiag]);

  // Separate from the reset above so switching the message source only
  // re-counts the audience (no reset, no new SMTP/IMAP probe).
  useEffect(() => {
    if (open) loadPreview();
  }, [open, loadPreview]);

  useEffect(() => {
    if (!open) return;
    let stale = false;
    setSampleLoading(true);
    bulkSendSample(sendFilter, sampleIndex, accountId)
      .then((data) => !stale && setSample(data))
      .catch(() => !stale && setSample(null))
      .finally(() => !stale && setSampleLoading(false));
    return () => {
      stale = true;
    };
  }, [open, sendFilter, sampleIndex, accountId]);

  /* -- polling loop while sending -- */
  useEffect(() => {
    if (!jobId || phase !== "sending") return;

    let cancelled = false;
    const poll = async () => {
      try {
        const snap = await bulkSendProgress(jobId, lastSeqRef.current);
        if (cancelled) return;
        setSnapshot(snap);
        if (snap.log?.length) {
          lastSeqRef.current = snap.log_head_seq ?? lastSeqRef.current;
          setLogLines((prev) => [...prev, ...snap.log]);
        }
        if (["done", "cancelled", "failed"].includes(snap.status)) {
          setPhase("done");
          onJobComplete?.();
          return;
        }
      } catch (err) {
        // 404 means the job was purged — bail
        if (err?.response?.status === 404) {
          setPhase("done");
          return;
        }
      }
      pollTimerRef.current = setTimeout(poll, POLL_MS);
    };
    poll();

    return () => {
      cancelled = true;
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
    };
  }, [jobId, phase, onJobComplete]);

  /* -- ETA derived from rate + ready -- */
  const eta = useMemo(() => {
    const ready = preview?.drafts_ready ?? 0;
    if (!ready) return "—";
    const mins = Math.max(1, Math.ceil(ready / Math.max(1, ratePerMin)));
    if (mins < 60) return `~${mins} min`;
    return `~${Math.floor(mins / 60)}h ${mins % 60}m`;
  }, [preview, ratePerMin]);

  const canSend =
    !!preview &&
    preview.drafts_ready > 0 &&
    diag?.status !== "down" &&
    phase === "pre";

  /* -- actions -- */
  const handleStart = async () => {
    try {
      const { job_id } = await bulkSendStart({
        filter: sendFilter,
        ratePerMin,
        dailyCap,
        trackOpen,
        trackReply,
        accountId,
      });
      setJobId(job_id);
      setPhase("sending");
    } catch (err) {
      window.alert(
        "Could not start: " + (err?.response?.data?.detail || err.message),
      );
    }
  };

  const handleCancel = async () => {
    if (!jobId) return;
    try {
      await bulkSendCancel(jobId);
    } catch {
      /* ignore — done phase will catch it */
    }
  };

  const handleRepair = async () => {
    setRepairing(true);
    try {
      await repairTracking();
      await loadDiag();
    } catch (err) {
      window.alert("Repair failed: " + err.message);
    } finally {
      setRepairing(false);
    }
  };

  if (!open) return null;

  const narrowed = Boolean(
    filter?.business_type || filter?.has_signal || filter?.min_realness || filter?.search,
  );
  const statusLabel = narrowed
    ? "Filtered"
    : STATUS_LABEL[filter?.status || ""] || "All Status";
  const audienceLabel = title ? `List: ${title}` : describeFilter(filter);

  return (
    <div className="bsm-mask" onMouseDown={onClose}>
      <motion.div
        className="bsm-modal"
        initial={{ opacity: 0, y: 12, scale: 0.97 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        exit={{ opacity: 0, y: 12, scale: 0.97 }}
        transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
        onMouseDown={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="bsm-header">
          <div className="bsm-header-icon">
            <Send size={18} />
          </div>
          <div className="bsm-header-text">
            <div className="bsm-title">
              {phase === "done"
                ? "Bulk Send · Complete"
                : `Bulk Send · ${title || `${statusLabel} Leads`}`}
            </div>
            <div className="bsm-subtitle">
              {phase === "pre" && "Status-aware delivery with tracking"}
              {phase === "sending" && "Sending in progress…"}
              {phase === "done" && "Run finished"}
            </div>
          </div>
          <button className="bsm-close" onClick={onClose} aria-label="Close">
            <X size={16} />
          </button>
        </div>

        {/* Body */}
        <div className="bsm-body">
          {phase === "pre" && (
            <BulkPreSend
              audienceLabel={audienceLabel}
              templates={templates}
              templateId={templateId}
              setTemplateId={pickTemplate}
              sample={sample}
              sampleIndex={sampleIndex}
              setSampleIndex={setSampleIndex}
              sampleLoading={sampleLoading}
              preview={preview}
              previewLoading={previewLoading}
              previewErr={previewErr}
              diag={diag}
              diagLoading={diagLoading}
              repairing={repairing}
              onRecheck={loadDiag}
              onRepair={handleRepair}
              ratePerMin={ratePerMin}
              setRatePerMin={setRatePerMin}
              dailyCap={dailyCap}
              setDailyCap={setDailyCap}
              accounts={accounts}
              accountId={accountId}
              setAccountId={setAccountId}
              trackOpen={trackOpen}
              setTrackOpen={setTrackOpen}
              trackReply={trackReply}
              setTrackReply={setTrackReply}
            />
          )}

          {(phase === "sending" || phase === "done") && (
            <BulkProgress
              snapshot={snapshot}
              preview={preview}
              logLines={logLines}
              done={phase === "done"}
            />
          )}
        </div>

        {/* Footer */}
        <div className="bsm-footer">
          {phase === "pre" && (
            <>
              <div className="bsm-footer-summary">
                {preview ? (
                  <>
                    <b>{preview.drafts_ready}</b> {templateId ? "email" : "draft"}
                    {preview.drafts_ready === 1 ? "" : "s"} ready · <b>{eta}</b>{" "}
                    ETA
                  </>
                ) : (
                  "Calculating audience…"
                )}
              </div>
              <div style={{ flex: 1 }} />
              <button className="btn btn-ghost" onClick={onClose}>
                Cancel
              </button>
              <button
                className="btn btn-primary bsm-send-btn"
                onClick={handleStart}
                disabled={!canSend}
                title={
                  !preview?.drafts_ready
                    ? "Nothing matches this filter"
                    : diag?.status === "down"
                      ? "Tracking pipeline is down — fix it first"
                      : ""
                }
              >
                <Send size={14} /> Start Sending
              </button>
            </>
          )}

          {phase === "sending" && (
            <>
              <div className="bsm-footer-summary">
                Sending… you can close this modal — the job keeps going in the
                background.
              </div>
              <div style={{ flex: 1 }} />
              <button className="btn btn-danger" onClick={handleCancel}>
                Pause &amp; Stop
              </button>
            </>
          )}

          {phase === "done" && (
            <>
              <div className="bsm-footer-summary">
                {snapshot?.status === "cancelled"
                  ? "Run cancelled."
                  : snapshot?.status === "failed"
                    ? "Run failed — see log above."
                    : "All done."}
              </div>
              <div style={{ flex: 1 }} />
              <button className="btn btn-primary" onClick={onClose}>
                Close
              </button>
            </>
          )}
        </div>
      </motion.div>

      <BulkSendStyles />
    </div>
  );
}

/* ==========================================================================
   PRE-SEND CONTENT
   ========================================================================== */
function BulkPreSend({
  audienceLabel,
  templates,
  templateId,
  setTemplateId,
  sample,
  sampleIndex,
  setSampleIndex,
  sampleLoading,
  preview,
  previewLoading,
  previewErr,
  diag,
  diagLoading,
  repairing,
  onRecheck,
  onRepair,
  ratePerMin,
  setRatePerMin,
  dailyCap,
  setDailyCap,
  accounts,
  accountId,
  setAccountId,
  trackOpen,
  setTrackOpen,
  trackReply,
  setTrackReply,
}) {
  const template = templates.find((t) => t.id === templateId);
  const total = sample?.total || 0;
  const item = sample?.item;
  const step = (d) =>
    setSampleIndex((i) => Math.max(0, Math.min(i + d, total - 1)));

  return (
    <>
      {/* EMAIL — laid out like the single-send dialog, read-only, stepping
          through the actual messages that will go out. */}
      <Section
        title="Email"
        right={
          total > 0 && (
            <div className="bsm-pager">
              {sampleLoading && <Loader2 size={11} className="bsm-spin" />}
              <button
                className="bsm-pill-btn bsm-pager-btn"
                onClick={() => step(-1)}
                disabled={sampleIndex <= 0}
                aria-label="Previous email"
              >
                <ChevronLeft size={12} />
              </button>
              <span className="bsm-pager-count">
                Email {Math.min(sampleIndex, total - 1) + 1} of {total}
              </span>
              <button
                className="bsm-pill-btn bsm-pager-btn"
                onClick={() => step(1)}
                disabled={sampleIndex >= total - 1}
                aria-label="Next email"
              >
                <ChevronRight size={12} />
              </button>
            </div>
          )
        }
      >
        <div className="bsm-compose">
          <div className="bsm-compose-pair">
            <div>
              <div className="bsm-flabel">To</div>
              <input
                className="input"
                value={item?.to || ""}
                readOnly
                placeholder={sample ? "No recipient" : "Loading…"}
              />
            </div>
            <div>
              <div className="bsm-flabel">From</div>
              {accounts.length ? (
                <select
                  className="select"
                  value={accountId}
                  onChange={(e) => setAccountId(Number(e.target.value))}
                >
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id} disabled={!a.configured}>
                      {accountLabel(a)}
                    </option>
                  ))}
                </select>
              ) : (
                <input className="input" value={sample?.from_email || ""} readOnly />
              )}
            </div>
          </div>
          <div>
            <div className="bsm-flabel">Message</div>
            <select
              className="select"
              value={templateId}
              onChange={(e) => setTemplateId(Number(e.target.value))}
            >
              <option value={0}>Each lead's own draft</option>
              {templates.map((t) => (
                <option key={t.id} value={t.id}>
                  Template: {t.name}
                </option>
              ))}
            </select>
            <div className="bsm-message-hint">
              {template
                ? "Placeholders are filled in for each lead, and leads you've already emailed are skipped."
                : templates.length
                  ? "Sends the draft written for each lead. Pick a template to send the same message to everyone."
                  : "Sends the draft written for each lead. Create templates on the Send Mail → Templates tab."}
            </div>
          </div>
          <div>
            <div className="bsm-flabel">Subject</div>
            <input
              className="input"
              value={item?.subject || ""}
              readOnly
              placeholder={sample ? "" : "Loading…"}
            />
          </div>
          <div>
            <div className="bsm-flabel">Message</div>
            {!sample ? (
              <div className="input bsm-compose-empty">
                {sampleLoading ? <Loader2 size={13} className="bsm-spin" /> : null}
                {sampleLoading ? "Loading email…" : "Preview unavailable."}
              </div>
            ) : !item ? (
              <div className="input bsm-compose-empty">
                Nothing in this list is ready to send, so there's no email to show.
              </div>
            ) : looksLikeHtml(item.body) ? (
              <EmailBody body={item.body} style={{ maxHeight: 320, overflowY: "auto" }} />
            ) : (
              <textarea
                className="input"
                value={item.body}
                readOnly
                rows={10}
                style={{ resize: "vertical", lineHeight: 1.55 }}
              />
            )}
          </div>
        </div>
      </Section>

      {/* AUDIENCE BREAKDOWN */}
      <Section title="Audience Breakdown" subtitle={audienceLabel}>
        {previewErr ? (
          <div className="bsm-error">{previewErr}</div>
        ) : (
          <div className="bsm-stat-grid">
            <Stat
              label="Matching"
              value={preview?.matching}
              loading={previewLoading}
              variant="brand"
            />
            <Stat
              label="Ready to Send"
              value={preview?.drafts_ready}
              loading={previewLoading}
              variant="ok"
            />
            <Stat
              label="No Email"
              value={preview?.no_email}
              loading={previewLoading}
              variant="warn"
              hint="Skipped — lead has no email address"
            />
            {templateId ? (
              <Stat
                label="Invalid / Emailed"
                value={(preview?.invalid_email ?? 0) + (preview?.already_contacted ?? 0)}
                loading={previewLoading}
                variant="err"
                hint="Skipped — malformed email or already emailed"
              />
            ) : (
              <Stat
                label="Invalid / No Draft"
                value={(preview?.invalid_email ?? 0) + (preview?.no_draft ?? 0)}
                loading={previewLoading}
                variant="err"
                hint="Skipped — malformed email or no draft generated"
              />
            )}
          </div>
        )}
      </Section>

      {/* TRACKING DIAGNOSTIC */}
      <Section
        title="Tracking Pipeline"
        right={
          <div className="bsm-diag-actions">
            <button
              className="bsm-pill-btn"
              onClick={onRecheck}
              disabled={diagLoading}
            >
              <RefreshCw size={11} className={diagLoading ? "bsm-spin" : ""} />
              Re-check
            </button>
            {diag?.status !== "healthy" && (
              <button
                className="bsm-pill-btn bsm-pill-btn-fix"
                onClick={onRepair}
                disabled={repairing}
              >
                {repairing ? (
                  <Loader2 size={11} className="bsm-spin" />
                ) : (
                  <Zap size={11} />
                )}
                Repair
              </button>
            )}
          </div>
        }
      >
        <DiagBanner status={diag?.status} loading={diagLoading} />
        <div className="bsm-probe-list">
          {(
            diag?.probes ||
            ["smtp", "pixel", "imap"].map((n) => ({ name: n, ok: false }))
          ).map((probe) => (
            <ProbeRow key={probe.name} probe={probe} loading={diagLoading} />
          ))}
        </div>
      </Section>

      {/* THROTTLE + TRACKING */}
      <Section title="Send Settings">
        <div className="bsm-cfg-grid">
          <ConfigField
            label="Send Rate"
            unit="per minute"
            value={ratePerMin}
            onChange={setRatePerMin}
            type="number"
            min={1}
            max={300}
          />
          <ConfigField
            label="Daily Cap"
            unit="emails / day"
            value={dailyCap}
            onChange={setDailyCap}
            type="number"
            min={1}
            max={5000}
          />
          <ConfigToggle
            label="Track Opens"
            sub="1×1 pixel /t/{id}.gif"
            checked={trackOpen}
            onChange={setTrackOpen}
            disabled={
              diag?.probes?.find((p) => p.name === "pixel")?.ok === false
            }
          />
          <ConfigToggle
            label="Track Replies"
            sub="IMAP poll · In-Reply-To match"
            checked={trackReply}
            onChange={setTrackReply}
            disabled={
              diag?.probes?.find((p) => p.name === "imap")?.ok === false
            }
          />
        </div>
      </Section>
    </>
  );
}

/* ==========================================================================
   SENDING / DONE CONTENT
   ========================================================================== */
function BulkProgress({ snapshot, preview, logLines, done }) {
  const ready = preview?.drafts_ready || snapshot?.ready || 0;
  const sent = snapshot?.sent || 0;
  const failed = snapshot?.failed || 0;
  const skip =
    (snapshot?.skipped_no_email || 0) + (snapshot?.skipped_invalid || 0);
  const processed = sent + failed + skip;
  const pct = ready > 0 ? Math.round((processed / ready) * 100) : 0;

  return (
    <div className="bsm-progress">
      <div className="bsm-progress-head">
        <div className="bsm-progress-current">
          {done
            ? snapshot?.status === "cancelled"
              ? "Cancelled."
              : snapshot?.status === "failed"
                ? "Failed."
                : "Run complete."
            : snapshot?.current_lead
              ? `Sending → ${snapshot.current_lead}`
              : "Preparing batch…"}
        </div>
        <div className="bsm-progress-pct">{pct}%</div>
      </div>
      <div className="bsm-progress-bar">
        <div className="bsm-progress-bar-fill" style={{ width: `${pct}%` }} />
      </div>

      <div className="bsm-stat-row">
        <MiniStat label="Sent" value={sent} variant="ok" />
        <MiniStat
          label="In Flight"
          value={snapshot?.in_flight || 0}
          variant="info"
        />
        <MiniStat label="Skipped" value={skip} variant="warn" />
        <MiniStat label="Failed" value={failed} variant="err" />
        <MiniStat label="Queue" value={snapshot?.queue || 0} />
      </div>

      <div className="bsm-log">
        {logLines.length === 0 ? (
          <div className="bsm-log-empty">Waiting for first event…</div>
        ) : (
          logLines.map((ln) => (
            <div key={ln.seq} className="bsm-log-row">
              <span className="bsm-log-ts">{fmtTs(ln.ts)}</span>
              <span className={`bsm-log-lvl bsm-log-lvl-${ln.level}`}>
                {ln.level}
              </span>
              <span className="bsm-log-msg">{ln.message}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

/* ==========================================================================
   Tiny presentational helpers
   ========================================================================== */
function Section({ title, subtitle, right, children }) {
  return (
    <div className="bsm-section">
      <div className="bsm-section-head">
        <div>
          <div className="bsm-section-title">{title}</div>
          {subtitle && <div className="bsm-section-sub">{subtitle}</div>}
        </div>
        {right && <div>{right}</div>}
      </div>
      <div className="bsm-section-body">{children}</div>
    </div>
  );
}

function Stat({ label, value, loading, variant = "default", hint }) {
  return (
    <div className={`bsm-stat bsm-stat-${variant}`} title={hint || ""}>
      <div className="bsm-stat-value">
        {loading ? <Loader2 size={14} className="bsm-spin" /> : (value ?? "—")}
      </div>
      <div className="bsm-stat-label">{label}</div>
    </div>
  );
}

function MiniStat({ label, value, variant }) {
  return (
    <div
      className={classNames(
        "bsm-mini-stat",
        variant && `bsm-mini-stat-${variant}`,
      )}
    >
      <div className="bsm-mini-stat-label">{label}</div>
      <div className="bsm-mini-stat-value">{value}</div>
    </div>
  );
}

function ConfigField({
  label,
  unit,
  value,
  onChange,
  type = "text",
  min,
  max,
}) {
  return (
    <label className="bsm-field">
      <span className="bsm-field-label">{label}</span>
      <div className="bsm-field-input-wrap">
        <input
          type={type}
          value={value}
          min={min}
          max={max}
          onChange={(e) =>
            onChange(
              type === "number" ? Number(e.target.value) : e.target.value,
            )
          }
          className="bsm-field-input"
        />
        {unit && <span className="bsm-field-unit">{unit}</span>}
      </div>
    </label>
  );
}

function ConfigToggle({ label, sub, checked, onChange, disabled }) {
  return (
    <button
      type="button"
      onClick={() => !disabled && onChange(!checked)}
      disabled={disabled}
      className={classNames(
        "bsm-toggle",
        checked && "bsm-toggle-on",
        disabled && "bsm-toggle-disabled",
      )}
    >
      <div className="bsm-toggle-text">
        <div className="bsm-toggle-label">{label}</div>
        <div className="bsm-toggle-sub">
          {disabled ? "Endpoint unavailable" : sub}
        </div>
      </div>
      <div className="bsm-toggle-switch">
        <div className="bsm-toggle-switch-knob" />
      </div>
    </button>
  );
}

function DiagBanner({ status, loading }) {
  if (loading && !status) {
    return (
      <div className="bsm-diag-banner bsm-diag-loading">Probing endpoints…</div>
    );
  }
  if (status === "healthy") {
    return (
      <div className="bsm-diag-banner bsm-diag-ok">
        <CheckCircle2 size={14} /> All probes responding — safe to send.
      </div>
    );
  }
  if (status === "degraded") {
    return (
      <div className="bsm-diag-banner bsm-diag-warn">
        <AlertTriangle size={14} /> Partial visibility — emails will send but
        some signals will be missing. Click Repair to retry the failing probe.
      </div>
    );
  }
  if (status === "down") {
    return (
      <div className="bsm-diag-banner bsm-diag-err">
        <XCircle size={14} /> Tracking pipeline down — fix configuration before
        sending.
      </div>
    );
  }
  return null;
}

function ProbeRow({ probe, loading }) {
  const nm = PROBE_LABEL[probe.name] || probe.name;
  // A warning (works, but limited — e.g. a local-only pixel) is amber, not red.
  const cls = probe.warn ? "warn" : probe.ok ? "ok" : "err";
  const icon = probe.warn ? (
    <AlertTriangle size={11} />
  ) : probe.ok ? (
    <CheckCircle2 size={11} />
  ) : (
    <XCircle size={11} />
  );
  return (
    <div className={`bsm-probe bsm-probe-${cls}`}>
      <div className="bsm-probe-dot">
        {loading ? <Loader2 size={11} className="bsm-spin" /> : icon}
      </div>
      <div className="bsm-probe-name">{nm}</div>
      <div className="bsm-probe-meta">
        {probe.latency_ms != null && <span>{probe.latency_ms}ms</span>}
        {probe.message && (
          <span className="bsm-probe-msg">{probe.message}</span>
        )}
      </div>
    </div>
  );
}

/* ==========================================================================
   Scoped styles — kept inline to avoid touching globals.css.
   Uses the existing CSS variables (--color-*, --radius-*) so the modal
   inherits the app's theme automatically.
   ========================================================================== */
function BulkSendStyles() {
  return (
    <style>{`
      .bsm-mask {
        position: fixed; inset: 0; z-index: 1000;
        display: flex; align-items: center; justify-content: center;
        background: rgba(4, 4, 8, 0.65);
        backdrop-filter: blur(6px);
        animation: bsm-fade .15s ease;
      }
      @keyframes bsm-fade { from { opacity: 0 } to { opacity: 1 } }
      .bsm-modal {
        width: 720px; max-width: calc(100vw - 40px);
        max-height: calc(100vh - 60px);
        background: linear-gradient(180deg, var(--color-surface-150) 0%, var(--color-surface-100) 100%);
        border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-lg);
        box-shadow: 0 24px 60px rgba(0,0,0,.55);
        overflow: hidden;
        display: flex; flex-direction: column;
      }
      .bsm-header {
        padding: 16px 20px;
        display: flex; align-items: center; gap: 14px;
        border-bottom: 1px solid var(--color-surface-300);
        background: linear-gradient(135deg, rgba(109, 40, 217, 0.08), transparent);
      }
      .bsm-header-icon {
        width: 36px; height: 36px;
        border-radius: var(--radius-md);
        background: linear-gradient(135deg, var(--color-brand-500), var(--color-brand-400));
        color: #fff;
        display: grid; place-items: center;
        box-shadow: 0 4px 12px rgba(109, 40, 217, 0.35), inset 0 1px 0 rgba(255,255,255,.2);
      }
      .bsm-header-text { flex: 1; min-width: 0; }
      .bsm-title { font-weight: 700; letter-spacing: -0.01em; color: var(--color-text-primary); }
      .bsm-subtitle {
        font-size: 11px; color: var(--color-text-tertiary);
        text-transform: uppercase; letter-spacing: 0.08em;
        margin-top: 2px;
      }
      .bsm-close {
        width: 28px; height: 28px; border: 0; background: transparent;
        border-radius: var(--radius-sm, 6px);
        color: var(--color-text-tertiary); cursor: pointer;
        display: grid; place-items: center;
      }
      .bsm-close:hover { background: var(--color-surface-300); color: var(--color-text-primary); }

      .bsm-body { padding: 18px 20px; overflow: auto; display: flex; flex-direction: column; gap: 16px; }

      .bsm-section {
        background: var(--color-surface-100);
        border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-md);
      }
      .bsm-section-head {
        padding: 10px 14px;
        display: flex; align-items: center; justify-content: space-between;
        border-bottom: 1px solid var(--color-surface-300);
        background: rgba(255,255,255,.015);
      }
      .bsm-section-title {
        font-size: 12px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase;
        color: var(--color-text-secondary);
      }
      .bsm-section-sub {
        font-size: 11px; color: var(--color-text-tertiary); margin-top: 2px;
      }
      .bsm-section-body { padding: 14px; }

      .bsm-stat-grid {
        display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px;
      }
      .bsm-stat {
        background: var(--color-surface-150);
        border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-md);
        padding: 12px 14px;
      }
      .bsm-stat-value { font-size: 22px; font-weight: 800; letter-spacing: -0.02em; line-height: 1; font-variant-numeric: tabular-nums; }
      .bsm-stat-label { font-size: 10px; color: var(--color-text-tertiary); text-transform: uppercase; letter-spacing: 0.08em; margin-top: 6px; font-weight: 600; }
      .bsm-stat-brand .bsm-stat-value { background: linear-gradient(135deg, var(--color-brand-300), var(--color-brand-500)); -webkit-background-clip: text; background-clip: text; color: transparent; }
      .bsm-stat-ok .bsm-stat-value { color: var(--color-accent-green); }
      .bsm-stat-warn .bsm-stat-value { color: var(--color-accent-amber); }
      .bsm-stat-err .bsm-stat-value { color: var(--color-accent-red); }

      .bsm-diag-actions { display: flex; gap: 6px; }
      .bsm-pill-btn {
        background: var(--color-surface-200);
        border: 1px solid var(--color-surface-300);
        color: var(--color-text-secondary);
        font-size: 11px; font-weight: 600;
        padding: 5px 10px; border-radius: 99px;
        display: inline-flex; align-items: center; gap: 5px;
        cursor: pointer; transition: background .12s;
      }
      .bsm-pill-btn:hover { background: var(--color-surface-300); color: var(--color-text-primary); }
      .bsm-pill-btn-fix { color: var(--color-accent-amber); border-color: rgba(245, 158, 11, .3); }
      .bsm-pill-btn:disabled { opacity: 0.5; cursor: wait; }

      .bsm-diag-banner {
        display: flex; align-items: center; gap: 8px;
        padding: 8px 12px;
        border-radius: var(--radius-sm, 6px);
        font-size: 12px; margin-bottom: 10px;
      }
      .bsm-diag-loading { background: var(--color-surface-200); color: var(--color-text-secondary); }
      .bsm-diag-ok { background: rgba(16,185,129,.08); color: var(--color-accent-green); border: 1px solid rgba(16,185,129,.2); }
      .bsm-diag-warn { background: rgba(245,158,11,.08); color: var(--color-accent-amber); border: 1px solid rgba(245,158,11,.2); }
      .bsm-diag-err { background: rgba(239,68,68,.08); color: var(--color-accent-red); border: 1px solid rgba(239,68,68,.2); }

      .bsm-probe-list { display: flex; flex-direction: column; gap: 6px; }
      .bsm-probe {
        display: grid; grid-template-columns: 18px 160px 1fr; gap: 10px; align-items: center;
        padding: 8px 10px;
        background: var(--color-surface-150);
        border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-sm, 6px);
      }
      .bsm-probe-dot { display: grid; place-items: center; }
      .bsm-probe-ok .bsm-probe-dot { color: var(--color-accent-green); }
      .bsm-probe-warn .bsm-probe-dot { color: var(--color-accent-amber); }
      .bsm-probe-err .bsm-probe-dot { color: var(--color-accent-red); }
      .bsm-probe-name { font-size: 12px; font-weight: 600; color: var(--color-text-primary); }
      .bsm-probe-meta { font-size: 11px; color: var(--color-text-tertiary); display: flex; gap: 8px; flex-wrap: wrap; align-items: baseline; }
      .bsm-probe-msg { font-size: 11px; color: var(--color-text-secondary); }

      .bsm-cfg-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
      .bsm-field {
        background: var(--color-surface-150); border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-sm, 6px); padding: 10px 12px;
        display: flex; flex-direction: column; gap: 6px; cursor: text;
      }
      .bsm-field-label { font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08em; color: var(--color-text-tertiary); }
      .bsm-field-input-wrap { display: flex; align-items: baseline; gap: 8px; }
      .bsm-field-input {
        flex: 1; min-width: 0;
        background: transparent; border: 0; outline: 0;
        color: var(--color-text-primary); font-weight: 600;
        font-size: 14px; font-family: inherit;
      }
      .bsm-field-unit { font-size: 11px; color: var(--color-text-tertiary); white-space: nowrap; }
      .bsm-message-hint { font-size: 11.5px; color: var(--color-text-tertiary); line-height: 1.5; margin-top: 6px; }

      .bsm-pager { display: flex; align-items: center; gap: 6px; color: var(--color-text-tertiary); }
      .bsm-pager-btn { padding: 4px 6px; }
      .bsm-pager-btn:disabled { opacity: 0.4; cursor: default; }
      .bsm-pager-count { font-size: 11px; font-weight: 600; color: var(--color-text-secondary); font-variant-numeric: tabular-nums; }

      /* Email fields — same look as the single-send dialog (SendMail.jsx). */
      .bsm-compose { display: flex; flex-direction: column; gap: 14px; }
      .bsm-compose-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
      .bsm-flabel {
        font-size: 11px; font-weight: 600; letter-spacing: 0.5px; text-transform: uppercase;
        color: var(--color-text-tertiary); margin-bottom: 6px;
      }
      .bsm-compose-empty {
        display: flex; align-items: center; justify-content: center; gap: 8px;
        min-height: 120px; color: var(--color-text-tertiary); text-align: center;
      }

      .bsm-toggle {
        display: flex; align-items: center; gap: 12px;
        background: var(--color-surface-150); border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-sm, 6px); padding: 10px 12px;
        text-align: left; color: inherit; font-family: inherit; cursor: pointer;
        transition: background .12s;
      }
      .bsm-toggle:hover:not(.bsm-toggle-disabled) { background: var(--color-surface-200); }
      .bsm-toggle-text { flex: 1; min-width: 0; }
      .bsm-toggle-label { font-size: 12px; font-weight: 600; color: var(--color-text-primary); }
      .bsm-toggle-sub { font-size: 10.5px; color: var(--color-text-tertiary); margin-top: 3px; }
      .bsm-toggle-switch {
        width: 32px; height: 18px; border-radius: 99px; background: rgba(255,255,255,.08);
        position: relative; transition: background .15s; flex: 0 0 32px;
      }
      .bsm-toggle-switch-knob {
        position: absolute; top: 2px; left: 2px;
        width: 14px; height: 14px; border-radius: 50%;
        background: #fff; transition: transform .15s;
      }
      .bsm-toggle-on .bsm-toggle-switch { background: var(--color-brand-500); }
      .bsm-toggle-on .bsm-toggle-switch-knob { transform: translateX(14px); }
      .bsm-toggle-disabled { opacity: 0.5; cursor: not-allowed; }

      .bsm-error {
        font-size: 12px; color: var(--color-accent-red);
        background: rgba(239,68,68,.08); padding: 10px 12px;
        border-radius: var(--radius-sm, 6px); border: 1px solid rgba(239,68,68,.2);
      }

      /* progress phase */
      .bsm-progress { display: flex; flex-direction: column; gap: 14px; }
      .bsm-progress-head {
        display: flex; align-items: center; justify-content: space-between;
        font-family: var(--font-mono, ui-monospace, monospace); font-size: 12px;
      }
      .bsm-progress-current { color: var(--color-text-primary); font-weight: 600; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .bsm-progress-pct { color: var(--color-brand-300); font-weight: 800; font-size: 13px; }
      .bsm-progress-bar {
        height: 8px; border-radius: 99px;
        background: var(--color-surface-200); overflow: hidden;
      }
      .bsm-progress-bar-fill {
        height: 100%;
        background: linear-gradient(90deg, var(--color-brand-500), var(--color-brand-300));
        transition: width .3s ease;
        box-shadow: 0 0 12px rgba(109, 40, 217, .35);
      }

      .bsm-stat-row { display: grid; grid-template-columns: repeat(5, 1fr); gap: 8px; }
      .bsm-mini-stat {
        background: var(--color-surface-150); border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-sm, 6px); padding: 10px 12px;
      }
      .bsm-mini-stat-label { font-size: 9.5px; color: var(--color-text-tertiary); text-transform: uppercase; letter-spacing: 0.08em; font-weight: 700; }
      .bsm-mini-stat-value { font-size: 18px; font-weight: 800; line-height: 1; margin-top: 4px; font-variant-numeric: tabular-nums; }
      .bsm-mini-stat-ok .bsm-mini-stat-value { color: var(--color-accent-green); }
      .bsm-mini-stat-warn .bsm-mini-stat-value { color: var(--color-accent-amber); }
      .bsm-mini-stat-err .bsm-mini-stat-value { color: var(--color-accent-red); }
      .bsm-mini-stat-info .bsm-mini-stat-value { color: var(--color-accent-blue); }

      .bsm-log {
        background: var(--color-surface-0, #07070d);
        border: 1px solid var(--color-surface-300);
        border-radius: var(--radius-sm, 6px);
        padding: 10px 12px;
        height: 180px; overflow: auto;
        font-family: var(--font-mono, ui-monospace, monospace);
        font-size: 11px; line-height: 1.7;
      }
      .bsm-log-empty { color: var(--color-text-tertiary); font-style: italic; }
      .bsm-log-row { display: flex; gap: 8px; align-items: flex-start; }
      .bsm-log-ts { color: var(--color-text-muted); flex: 0 0 auto; }
      .bsm-log-lvl {
        flex: 0 0 44px; font-weight: 700; text-transform: uppercase; font-size: 10px; padding-top: 1px;
      }
      .bsm-log-lvl-ok { color: var(--color-accent-green); }
      .bsm-log-lvl-warn { color: var(--color-accent-amber); }
      .bsm-log-lvl-err { color: var(--color-accent-red); }
      .bsm-log-lvl-info { color: var(--color-accent-blue); }
      .bsm-log-msg { flex: 1; color: var(--color-text-secondary); word-break: break-word; }

      .bsm-footer {
        padding: 12px 20px;
        border-top: 1px solid var(--color-surface-300);
        background: rgba(255,255,255,.015);
        display: flex; align-items: center; gap: 10px;
      }
      .bsm-footer-summary { font-size: 12px; color: var(--color-text-tertiary); font-family: var(--font-mono, ui-monospace, monospace); }
      .bsm-footer-summary b { color: var(--color-text-primary); font-weight: 700; }

      .bsm-send-btn {
        background: linear-gradient(135deg, var(--color-brand-500), var(--color-brand-400));
        color: #fff; font-weight: 700;
        box-shadow: 0 4px 14px rgba(109, 40, 217, .35), inset 0 1px 0 rgba(255,255,255,.18);
      }
      .bsm-send-btn:hover:not(:disabled) {
        box-shadow: 0 8px 22px rgba(109, 40, 217, .45), inset 0 1px 0 rgba(255,255,255,.22);
        transform: translateY(-1px);
      }
      .bsm-send-btn:disabled { opacity: 0.5; cursor: not-allowed; transform: none; box-shadow: none; }

      .bsm-spin { animation: bsm-spin 1s linear infinite; }
      @keyframes bsm-spin { to { transform: rotate(360deg); } }
    `}</style>
  );
}
