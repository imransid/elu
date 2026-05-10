/**
 * EluInstnt — Email Approval Modal
 * Pops up after test send. Shows email preview, Continue / Cancel buttons.
 */

import { motion, AnimatePresence } from 'framer-motion';
import { Mail, CheckCircle, X, AlertTriangle } from 'lucide-react';

export default function EmailApprovalModal({ isOpen, email, onContinue, onCancel, testEmail }) {
  if (!isOpen) return null;

  return (
    <AnimatePresence>
      {isOpen && (
        <>
          {/* Backdrop */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onCancel}
            style={{
              position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.6)',
              backdropFilter: 'blur(4px)', zIndex: 1000,
            }}
          />

          {/* Modal */}
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: 20 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: 20 }}
            transition={{ type: 'spring', stiffness: 400, damping: 25 }}
            style={{
              position: 'fixed', top: '50%', left: '50%', transform: 'translate(-50%, -50%)',
              width: '520px', maxHeight: '80vh', overflow: 'auto',
              background: 'var(--color-surface-150)', border: '1px solid var(--color-surface-300)',
              borderRadius: 'var(--radius-xl)', padding: '24px', zIndex: 1001,
              boxShadow: 'var(--shadow-lg)',
            }}
          >
            {/* Header */}
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '16px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <div style={{
                  width: 36, height: 36, borderRadius: 'var(--radius-md)',
                  background: 'rgba(16, 185, 129, 0.15)', display: 'flex',
                  alignItems: 'center', justifyContent: 'center', color: 'var(--color-accent-green)',
                }}>
                  <Mail size={18} />
                </div>
                <div>
                  <h2 style={{ fontSize: '16px', fontWeight: 600, color: 'var(--color-text-primary)' }}>Test Email Sent</h2>
                  <p style={{ fontSize: '12px', color: 'var(--color-text-tertiary)' }}>Check your inbox before proceeding</p>
                </div>
              </div>
              <button onClick={onCancel} className="btn btn-ghost" style={{ padding: '4px' }}><X size={18} /></button>
            </div>

            {/* Test email info */}
            <div style={{
              padding: '12px', borderRadius: 'var(--radius-md)',
              background: 'var(--color-surface-200)', border: '1px solid var(--color-surface-300)',
              marginBottom: '16px', fontSize: '13px',
            }}>
              <span style={{ color: 'var(--color-text-muted)' }}>Sent to: </span>
              <span style={{ color: 'var(--color-accent-blue)', fontWeight: 500 }}>{testEmail || 'emailofimran1992@gmail.com'}</span>
            </div>

            {/* Email Preview */}
            {email && (
              <div style={{
                padding: '16px', borderRadius: 'var(--radius-md)',
                background: 'var(--color-surface-200)', border: '1px solid var(--color-surface-300)',
                marginBottom: '20px',
              }}>
                <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--color-text-primary)', marginBottom: '8px' }}>
                  {email.subject}
                </div>
                <div style={{ fontSize: '13px', color: 'var(--color-text-secondary)', lineHeight: '1.6', whiteSpace: 'pre-wrap' }}>
                  {email.body}
                </div>
              </div>
            )}

            {/* Warning */}
            <div style={{
              display: 'flex', alignItems: 'flex-start', gap: '8px', padding: '10px 12px',
              background: 'rgba(245, 158, 11, 0.1)', border: '1px solid rgba(245, 158, 11, 0.2)',
              borderRadius: 'var(--radius-md)', marginBottom: '20px',
              fontSize: '12px', color: 'var(--color-accent-amber)',
            }}>
              <AlertTriangle size={14} style={{ marginTop: '1px', flexShrink: 0 }} />
              <span>Clicking Continue will send emails to all leads in this pipeline. Cancel to stop everything.</span>
            </div>

            {/* Actions */}
            <div style={{ display: 'flex', gap: '8px', justifyContent: 'flex-end' }}>
              <button className="btn btn-danger" onClick={onCancel}><X size={14} /> Cancel Pipeline</button>
              <button className="btn btn-primary" onClick={onContinue}><CheckCircle size={14} /> Continue Sending</button>
            </div>
          </motion.div>
        </>
      )}
    </AnimatePresence>
  );
}
