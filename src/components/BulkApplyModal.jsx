/**
 * EluInstnt — Bulk Apply Modal
 * Sends a tailored AI cover letter + CV to every eligible software/app-dev
 * lead (has an email, not already applied), from a chosen personal account.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { X, Send, FileText } from "lucide-react";
import {
  listMailerAccounts,
  getApplicationsPreview,
  startBulkApply,
  getBulkApplyProgress,
  cancelBulkApply,
} from "../api/client.js";

const POLL_MS = 1500;

export default function BulkApplyModal({ open, onClose, onComplete }) {
  const [accounts, setAccounts] = useState([]);
  const [accountId, setAccountId] = useState(0);
  const [eligible, setEligible] = useState(null);
  const [rate, setRate] = useState(20);
  const [job, setJob] = useState(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState(null);
  const pollRef = useRef(null);

  // Load personal accounts + eligible count when opened.
  useEffect(() => {
    if (!open) return;
    setJob(null);
    setError(null);
    listMailerAccounts()
      .then((data) => {
        const personal = (data.accounts || []).filter(
          (a) => a.is_personal && a.has_cv,
        );
        setAccounts(personal);
        if (personal.length) setAccountId(personal[0].id);
      })
      .catch(() => setAccounts([]));
    getApplicationsPreview()
      .then((d) => setEligible(d.eligible))
      .catch(() => setEligible(null));
  }, [open]);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  useEffect(() => () => stopPolling(), [stopPolling]);

  const start = async () => {
    setStarting(true);
    setError(null);
    try {
      const { job_id, job: j } = await startBulkApply(accountId, rate);
      setJob(j);
      stopPolling();
      pollRef.current = setInterval(async () => {
        try {
          const prog = await getBulkApplyProgress(job_id);
          setJob(prog);
          if (["done", "cancelled", "failed"].includes(prog.status)) {
            stopPolling();
            onComplete?.();
          }
        } catch {
          /* keep last */
        }
      }, POLL_MS);
    } catch (err) {
      setError(err.response?.data?.detail || err.message || "Failed to start.");
    }
    setStarting(false);
  };

  const cancel = async () => {
    if (job?.id) await cancelBulkApply(job.id).catch(() => {});
  };

  if (!open) return null;

  const running = job && job.status === "running";
  const noPersonal = accounts.length === 0;

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0,0,0,0.5)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 1000,
      }}
      onClick={() => !running && onClose()}
    >
      <div
        className="glass-card"
        onClick={(e) => e.stopPropagation()}
        style={{
          width: 520,
          maxWidth: "92vw",
          maxHeight: "85vh",
          overflow: "auto",
          padding: 20,
          display: "flex",
          flexDirection: "column",
          gap: 14,
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              fontSize: 16,
              fontWeight: 700,
            }}
          >
            <FileText size={18} /> Apply to all software leads
          </div>
          <button
            className="btn btn-ghost"
            onClick={onClose}
            disabled={running}
          >
            <X size={16} />
          </button>
        </div>

        <p style={{ fontSize: 13, color: "var(--color-text-tertiary)", margin: 0 }}>
          Sends a tailored cover letter + your CV to every software/app-dev lead
          that has an email and hasn't been applied to yet.
        </p>

        {noPersonal ? (
          <div style={{ fontSize: 13, color: "var(--color-text-muted)" }}>
            You need a <strong>personal account with a CV</strong> first: Mailer
            → Status → Email accounts (mark one "Personal" and upload your CV).
          </div>
        ) : !job ? (
          <>
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <label style={{ fontSize: 12, color: "var(--color-text-tertiary)" }}>
                Send from
              </label>
              <select
                className="select"
                value={accountId}
                onChange={(e) => setAccountId(Number(e.target.value))}
              >
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.label} · {a.email} (CV: {a.cv_filename})
                  </option>
                ))}
              </select>
            </div>

            <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
              <div style={{ fontSize: 13 }}>
                Eligible leads:{" "}
                <strong>{eligible == null ? "…" : eligible}</strong>
              </div>
              <label style={{ fontSize: 13, display: "flex", gap: 6, alignItems: "center" }}>
                Rate/min:
                <input
                  type="number"
                  min={1}
                  max={120}
                  value={rate}
                  onChange={(e) => setRate(Number(e.target.value) || 20)}
                  style={{ width: 64, padding: "4px 6px" }}
                />
              </label>
            </div>

            {error && (
              <div style={{ fontSize: 12, color: "var(--color-accent-red)" }}>
                {error}
              </div>
            )}

            <button
              className="btn"
              onClick={start}
              disabled={starting || !eligible}
              style={{
                background: "var(--color-brand-500)",
                color: "#fff",
                border: "none",
                padding: "10px 16px",
                fontWeight: 600,
                alignSelf: "flex-start",
              }}
            >
              <Send size={14} />
              {starting ? "Starting…" : `Apply to ${eligible ?? 0} leads`}
            </button>
          </>
        ) : (
          <>
            <div style={{ fontSize: 13 }}>
              Status: <strong>{job.status}</strong> · sent{" "}
              <strong style={{ color: "#22c55e" }}>{job.sent}</strong> · failed{" "}
              <strong style={{ color: "#ef4444" }}>{job.failed}</strong> of{" "}
              {job.matching}
              {job.current_lead && running ? ` · ${job.current_lead}` : ""}
            </div>
            <div
              style={{
                maxHeight: 240,
                overflow: "auto",
                background: "var(--color-surface-150)",
                border: "1px solid var(--color-surface-300)",
                borderRadius: "var(--radius-sm)",
                padding: 8,
                fontSize: 11,
                fontFamily: "var(--font-mono, monospace)",
                color: "var(--color-text-tertiary)",
              }}
            >
              {(job.log || []).map((ln) => (
                <div
                  key={ln.seq}
                  style={{
                    color:
                      ln.level === "err"
                        ? "#ef4444"
                        : ln.level === "warn"
                          ? "#f59e0b"
                          : "var(--color-text-tertiary)",
                  }}
                >
                  {ln.msg}
                </div>
              ))}
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              {running ? (
                <button className="btn btn-ghost" onClick={cancel}>
                  Stop
                </button>
              ) : (
                <button className="btn" onClick={onClose}>
                  Close
                </button>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
