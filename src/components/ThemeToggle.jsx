/**
 * EluInstnt — Theme Toggle
 * =========================
 * Light / dark segmented switch for the sidebar brand header. `compact`
 * renders a single icon button instead (for the collapsed sidebar).
 * Styles live in globals.css (.theme-toggle, .icon-btn).
 */

import { Sun, Moon } from "lucide-react";
import { useTheme } from "../lib/theme.js";

const OPTIONS = [
  { id: "light", label: "Light theme", icon: Sun },
  { id: "dark", label: "Dark theme", icon: Moon },
];

export default function ThemeToggle({ compact = false }) {
  const { theme, setTheme } = useTheme();

  if (compact) {
    const next = theme === "light" ? "dark" : "light";
    const Icon = next === "light" ? Sun : Moon;
    return (
      <button
        type="button"
        className="icon-btn no-drag"
        onClick={() => setTheme(next)}
        aria-label={`Switch to ${next} theme`}
        title={`Switch to ${next} theme`}
      >
        <Icon size={14} />
      </button>
    );
  }

  return (
    <div className="theme-toggle no-drag" role="radiogroup" aria-label="Theme">
      {OPTIONS.map(({ id, label, icon: Icon }) => {
        const active = theme === id;
        return (
          <button
            key={id}
            type="button"
            role="radio"
            aria-checked={active}
            aria-label={label}
            title={label}
            onClick={() => setTheme(id)}
            className={`theme-toggle-option${active ? " is-active" : ""}`}
          >
            <Icon size={13} strokeWidth={active ? 2.4 : 2} />
          </button>
        );
      })}
    </div>
  );
}
