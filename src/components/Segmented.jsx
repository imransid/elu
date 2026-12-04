/**
 * EluInstnt — Segmented control
 * ===============================
 * A small pill-group switch (radio semantics), e.g. 7 / 14 / 30 days or
 * American / British. options: [{ value, label, icon? }].
 */

export default function Segmented({ options, value, onChange, ariaLabel, fill = false }) {
  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      style={{
        display: fill ? "flex" : "inline-flex",
        padding: 2,
        gap: 2,
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-200)",
        border: "1px solid var(--color-surface-300)",
        flexShrink: 0,
      }}
    >
      {options.map(({ value: v, label, icon: Icon }) => {
        const active = v === value;
        return (
          <button
            key={v}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => onChange(v)}
            style={{
              flex: fill ? 1 : undefined,
              display: "inline-flex",
              alignItems: "center",
              justifyContent: "center",
              gap: 6,
              padding: "5px 12px",
              border: "none",
              borderRadius: "calc(var(--radius-md) - 2px)",
              background: active ? "var(--color-surface-150)" : "transparent",
              boxShadow: active ? "var(--shadow-sm)" : "none",
              color: active ? "var(--color-text-primary)" : "var(--color-text-tertiary)",
              fontSize: 12,
              fontWeight: active ? 600 : 500,
              fontFamily: "var(--font-sans)",
              cursor: "pointer",
              whiteSpace: "nowrap",
            }}
          >
            {Icon && <Icon size={13} />}
            {label}
          </button>
        );
      })}
    </div>
  );
}
