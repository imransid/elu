/**
 * EluInstnt — in-app confirmation card
 * ======================================
 * A themed replacement for window.confirm. The app is wrapped in
 * <ConfirmProvider>; any component then does:
 *
 *   const confirm = useConfirm();
 *   if (!(await confirm({ title, message, confirmLabel, tone: "danger" }))) return;
 *
 * Options:
 *   title         — the question (required)
 *   message       — explanation; string (newlines kept) or JSX
 *   details       — [{ value, label }] shown as small chips, e.g. "87 leads"
 *   confirmLabel  — text of the confirming button (default "Confirm")
 *   cancelLabel   — text of the cancel button (default "Cancel")
 *   tone          — "danger" (red, focus starts on Cancel), "warning", "default"
 *   requireText   — a word the user must type before confirming (for
 *                   irreversible bulk deletes)
 *
 * Resolves true on confirm, false on cancel / Escape / backdrop click.
 */

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, HelpCircle, Trash2 } from "lucide-react";

const ConfirmContext = createContext(null);

const TONES = {
  danger: { icon: Trash2, rgb: "239, 68, 68", color: "var(--color-accent-red)", button: "btn-danger-solid" },
  warning: { icon: AlertTriangle, rgb: "245, 158, 11", color: "var(--color-accent-amber)", button: "btn-primary" },
  default: { icon: HelpCircle, rgb: "109, 40, 217", color: "var(--color-brand-300)", button: "btn-primary" },
};

export function ConfirmProvider({ children }) {
  const [request, setRequest] = useState(null); // { options, resolve }

  const confirm = useCallback(
    (options) =>
      new Promise((resolve) => {
        setRequest((prev) => {
          prev?.resolve(false); // a newer question replaces an unanswered one
          return { options, resolve };
        });
      }),
    [],
  );

  const close = useCallback((result) => {
    setRequest((prev) => {
      prev?.resolve(result);
      return null;
    });
  }, []);

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <AnimatePresence>
        {request && <ConfirmCard key="confirm" {...request.options} onClose={close} />}
      </AnimatePresence>
    </ConfirmContext.Provider>
  );
}

export function useConfirm() {
  const confirm = useContext(ConfirmContext);
  if (!confirm) throw new Error("useConfirm() must be used inside <ConfirmProvider>");
  return confirm;
}

function ConfirmCard({
  title,
  message,
  details,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  tone = "default",
  requireText,
  onClose,
}) {
  const t = TONES[tone] || TONES.default;
  const Icon = t.icon;
  const [typed, setTyped] = useState("");
  const blocked = Boolean(requireText) && typed.trim() !== requireText;
  const cancelRef = useRef(null);
  const confirmRef = useRef(null);
  const inputRef = useRef(null);

  useEffect(() => {
    // Destructive questions start on Cancel so a stray Enter can't delete.
    const target = requireText ? inputRef : tone === "danger" ? cancelRef : confirmRef;
    target.current?.focus();
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose(false);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose, requireText, tone]);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.15 }}
      onMouseDown={() => onClose(false)}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 1200,
        display: "grid",
        placeItems: "center",
        padding: 24,
        background: "rgba(0, 0, 0, 0.55)",
        backdropFilter: "blur(4px)",
      }}
    >
      <motion.div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-title"
        aria-describedby={message ? "confirm-message" : undefined}
        initial={{ opacity: 0, y: 10, scale: 0.97 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        exit={{ opacity: 0, y: 10, scale: 0.97 }}
        transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
        onMouseDown={(e) => e.stopPropagation()}
        style={{
          width: "min(440px, 100%)",
          padding: 24,
          background: "var(--color-surface-150)",
          border: "1px solid var(--color-surface-300)",
          borderRadius: "var(--radius-xl)",
          boxShadow: "var(--shadow-lg)",
        }}
      >
        <div style={{ display: "flex", gap: 14 }}>
          <div
            aria-hidden="true"
            style={{
              width: 40,
              height: 40,
              flexShrink: 0,
              borderRadius: "50%",
              display: "grid",
              placeItems: "center",
              background: `rgba(${t.rgb}, 0.14)`,
              color: t.color,
            }}
          >
            <Icon size={18} />
          </div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <h2
              id="confirm-title"
              style={{ fontSize: 16, fontWeight: 650, color: "var(--color-text-primary)", lineHeight: 1.35, overflowWrap: "anywhere" }}
            >
              {title}
            </h2>
            {message && (
              <div
                id="confirm-message"
                style={{ fontSize: 13, color: "var(--color-text-secondary)", lineHeight: 1.55, marginTop: 6, whiteSpace: "pre-line" }}
              >
                {message}
              </div>
            )}
            {details?.length > 0 && (
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 12 }}>
                {details.map((d) => (
                  <span
                    key={d.label}
                    style={{
                      padding: "4px 10px",
                      borderRadius: 99,
                      background: "var(--color-surface-200)",
                      border: "1px solid var(--color-surface-300)",
                      fontSize: 12,
                      color: "var(--color-text-tertiary)",
                    }}
                  >
                    <strong style={{ color: "var(--color-text-primary)" }}>{d.value}</strong> {d.label}
                  </span>
                ))}
              </div>
            )}
            {requireText && (
              <label style={{ display: "block", marginTop: 14, fontSize: 12.5, color: "var(--color-text-secondary)" }}>
                Type <strong style={{ color: "var(--color-text-primary)" }}>{requireText}</strong> to confirm
                <input
                  ref={inputRef}
                  className="input"
                  value={typed}
                  onChange={(e) => setTyped(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !blocked) onClose(true);
                  }}
                  autoComplete="off"
                  spellCheck={false}
                  style={{ marginTop: 6 }}
                />
              </label>
            )}
          </div>
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 22 }}>
          <button ref={cancelRef} type="button" className="btn btn-secondary" onClick={() => onClose(false)}>
            {cancelLabel}
          </button>
          <button
            ref={confirmRef}
            type="button"
            className={`btn ${t.button}`}
            disabled={blocked}
            onClick={() => onClose(true)}
          >
            {confirmLabel}
          </button>
        </div>
      </motion.div>
    </motion.div>
  );
}
