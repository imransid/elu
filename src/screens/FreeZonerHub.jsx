/**
 * EluInstnt — FreeZoner hub
 * ===========================
 * Wraps FreeZoner in a two-tab shell:
 *   • Proposals     — the existing Upwork screenshot → match + proposal flow.
 *   • Conversations — the local client message store + the Claude advisor chat.
 *
 * The Conversations tab is a local-first client message workspace backed by the
 * Electron main process (window.freezoner); it manages its own list + thread, so
 * the whole feature lives under /freezoner.
 */

import { useState } from "react";
import { Briefcase, MessagesSquare } from "lucide-react";
import FreeZoner from "./FreeZoner.jsx";
import FreeZonerConversations from "./FreeZonerConversations.jsx";

const TABS = [
  { id: "proposals", label: "Proposals", icon: Briefcase },
  { id: "conversations", label: "Conversations", icon: MessagesSquare },
];

export default function FreeZonerHub() {
  const [tab, setTab] = useState("proposals");

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}>
      {/* Tab bar */}
      <div
        style={{
          display: "flex",
          gap: 4,
          padding: "10px 16px 0",
          borderBottom: "1px solid var(--color-surface-300)",
        }}
      >
        {TABS.map((t) => {
          const Icon = t.icon;
          const active = tab === t.id;
          return (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              className="no-drag"
              style={{
                display: "flex",
                alignItems: "center",
                gap: 7,
                padding: "8px 14px",
                border: "none",
                borderBottom: active
                  ? "2px solid var(--color-brand-500)"
                  : "2px solid transparent",
                background: "transparent",
                color: active
                  ? "var(--color-text-primary)"
                  : "var(--color-text-secondary)",
                fontSize: 13,
                fontWeight: active ? 600 : 400,
                cursor: "pointer",
                marginBottom: -1,
              }}
            >
              <Icon size={15} /> {t.label}
            </button>
          );
        })}
      </div>

      {/* Active tab */}
      <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}>
        {tab === "proposals" ? (
          <div style={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
            <FreeZoner />
          </div>
        ) : (
          <FreeZonerConversations />
        )}
      </div>
    </div>
  );
}
