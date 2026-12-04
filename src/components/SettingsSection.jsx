/**
 * EluInstnt — Settings building blocks
 * =====================================
 * The section card and labelled field used across Settings (and the AI
 * configuration panels). Defined at module level — never inside another
 * component, or inputs inside lose focus on every keystroke.
 */

export const Section = ({ id, icon: Icon, title, actions, children }) => (
  <section id={id} className="glass-card settings-section">
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "8px",
        marginBottom: "16px",
        fontSize: "14px",
        fontWeight: 600,
        color: "var(--color-text-primary)",
      }}
    >
      <Icon size={16} style={{ color: "var(--color-brand-500)" }} />
      <span style={{ flex: 1 }}>{title}</span>
      {actions}
    </div>
    <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
      {children}
    </div>
  </section>
);

export const Field = ({ label, hint, children }) => (
  <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
    <label
      style={{
        fontSize: "12px",
        fontWeight: 500,
        color: "var(--color-text-secondary)",
      }}
    >
      {label}
    </label>
    {children}
    {hint && (
      <span
        style={{
          fontSize: "11px",
          color: "var(--color-text-muted)",
          lineHeight: 1.4,
        }}
      >
        {hint}
      </span>
    )}
  </div>
);
