/**
 * EluInstnt — shared lead columns
 * ================================
 * One column choice for every lead table: the Leads screen's Columns menu,
 * a pipeline's live view, the Send Mail lists, and the CSV / Excel
 * downloads (the ids go to /api/leads/export?columns=…, which maps them in
 * backend/workers/leads_io.py :: UI_EXPORT_COLUMNS — keep the ids in sync).
 *
 * The choice is a per-viewer convenience kept in localStorage; changing it
 * on one screen updates any other mounted table through a window event.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Columns3, Globe } from "lucide-react";

const STORAGE_KEY = "elu-leads-columns";
const CHANGE_EVENT = "elu-lead-columns-change";

function getWebsiteValue(lead) {
  return lead?.website || lead?.website_url || lead?.site_url || lead?.url || lead?.domain || "";
}

function getWebsiteLink(rawWebsite) {
  if (!rawWebsite) return "";
  return /^https?:\/\//i.test(rawWebsite) ? rawWebsite : `https://${rawWebsite}`;
}

function getWebsiteLabel(rawWebsite) {
  if (!rawWebsite) return "—";
  return rawWebsite.replace(/^https?:\/\//i, "").replace(/^www\./i, "").replace(/\/$/, "");
}

const ellipsis = { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" };

const Empty = () => <span style={{ color: "var(--color-text-muted)" }}>—</span>;

// Tinted pill that reads on both themes: translucent accent background,
// accent-coloured text. `rgb` is "r, g, b"; `color` the text colour.
function Pill({ rgb, color, title, children }) {
  return (
    <span
      title={title}
      style={{
        display: "inline-flex",
        alignItems: "center",
        padding: "2px 8px",
        borderRadius: 999,
        fontSize: 11,
        fontWeight: 700,
        background: `rgba(${rgb}, 0.14)`,
        color,
        whiteSpace: "nowrap",
      }}
    >
      {children}
    </span>
  );
}

// Intent-signal pill: shows the strongest "why now" trigger on a lead
// (hiring / funding-news / tech) with the score in the tooltip. The email
// writer opens on this same signal, so a green "Hiring" pill means the
// outreach for that lead already references their open roles.
const SIGNAL_PALETTE = {
  hiring: { rgb: "16, 185, 129", color: "var(--color-accent-green)", label: "Hiring" },
  funding: { rgb: "59, 130, 246", color: "var(--color-accent-blue)", label: "News" },
  tech: { rgb: "139, 92, 246", color: "var(--color-brand-300)", label: "Tech" },
};

function SignalBadge({ lead }) {
  const score = lead?.signal_score || 0;
  const top = lead?.signals?.top;
  if (!score || !top) return <Empty />;
  const p = SIGNAL_PALETTE[top.type] || SIGNAL_PALETTE.tech;
  return (
    <Pill rgb={p.rgb} color={p.color} title={`${top.text} (signal score ${score}/100)`}>
      {p.label}
    </Pill>
  );
}

// Realness score badge — is this a REAL business, not fake/parked? 0-100 with the
// factor breakdown in the tooltip so the user can trust + filter the list.
function RealnessBadge({ lead }) {
  const score = lead?.realness_score;
  if (score == null) return <Empty />;
  const band = lead?.realness_factors?.band
    || (score >= 70 ? "strong" : score >= 45 ? "likely" : score >= 25 ? "weak" : "suspect");
  const c = score >= 70 ? { rgb: "16, 185, 129", color: "var(--color-accent-green)" }
    : score >= 45 ? { rgb: "234, 179, 8", color: "var(--color-accent-amber)" }
      : score >= 25 ? { rgb: "249, 115, 22", color: "#ea580c" }
        : { rgb: "239, 68, 68", color: "var(--color-accent-red)" };
  const factors = lead?.realness_factors?.factors || [];
  const hit = factors.filter((f) => f.points > 0).map((f) => `${f.name} +${f.points}`).join(", ");
  return (
    <Pill
      rgb={c.rgb}
      color={c.color}
      title={`Realness ${score}/100 (${band})${hit ? " — " + hit : ""}. Higher = more likely a real, active business.`}
    >
      {score} · {band}
    </Pill>
  );
}

function StatusBadge({ lead }) {
  if (lead.suppressed) return <span className="badge badge-failed">Unsubscribed</span>;
  if (!lead.email_status) {
    return (
      <span
        className="badge"
        style={{ background: "var(--color-surface-200)", color: "var(--color-text-tertiary)" }}
      >
        New
      </span>
    );
  }
  return <span className={`badge badge-${lead.email_status}`}>{lead.email_status}</span>;
}

// Avatar tint is derived from the name so a business keeps its colour.
const AVATAR_TONES = [
  "109, 40, 217",
  "59, 130, 246",
  "6, 182, 212",
  "16, 185, 129",
  "234, 179, 8",
  "236, 72, 153",
];

function BusinessCell({ lead }) {
  const name = lead.business_name || "Unknown business";
  let hash = 0;
  for (const ch of name) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
  const rgb = AVATAR_TONES[hash % AVATAR_TONES.length];
  const initial = [...name.trim()][0]?.toUpperCase() || "?";
  const meta = [lead.business_type, lead.city || lead.country].filter(Boolean).join(" · ");
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 12, minWidth: 0, maxWidth: 340 }}>
      <div
        aria-hidden="true"
        style={{
          width: 34,
          height: 34,
          flexShrink: 0,
          borderRadius: 10,
          display: "grid",
          placeItems: "center",
          background: `rgba(${rgb}, 0.14)`,
          color: `rgb(${rgb})`,
          fontWeight: 700,
          fontSize: 14,
        }}
      >
        {initial}
      </div>
      <div style={{ minWidth: 0 }}>
        <div style={{ ...ellipsis, fontWeight: 600, color: "var(--color-text-primary)" }} title={name}>
          {name}
        </div>
        {meta && (
          <div style={{ ...ellipsis, fontSize: 12, color: "var(--color-text-tertiary)", textTransform: "capitalize" }}>
            {meta}
          </div>
        )}
      </div>
    </div>
  );
}

function TextCell({ value, maxWidth = 240, numeric = false, capitalize = false, color }) {
  if (!value) return <Empty />;
  return (
    <div
      title={String(value)}
      style={{
        ...ellipsis,
        maxWidth,
        color,
        fontVariantNumeric: numeric ? "tabular-nums" : undefined,
        textTransform: capitalize ? "capitalize" : undefined,
      }}
    >
      {value}
    </div>
  );
}

function WebsiteCell({ lead }) {
  const websiteValue = getWebsiteValue(lead);
  if (!websiteValue) return <Empty />;
  return (
    <a
      href={getWebsiteLink(websiteValue)}
      target="_blank"
      rel="noreferrer"
      onClick={(e) => e.stopPropagation()}
      title={websiteValue}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 6,
        maxWidth: 220,
        color: "var(--color-accent-blue)",
        textDecoration: "none",
      }}
    >
      <Globe size={12} style={{ flexShrink: 0 }} />
      <span style={ellipsis}>{getWebsiteLabel(websiteValue)}</span>
    </a>
  );
}

// Column registry — order here is the table, Columns-menu and download order.
export const LEAD_COLUMNS = [
  { id: "business", label: "Business", render: (l) => <BusinessCell lead={l} /> },
  { id: "email", label: "Email", render: (l) => <TextCell value={l.email} /> },
  { id: "phone", label: "Phone", render: (l) => <TextCell value={l.phone} numeric maxWidth={170} /> },
  { id: "website", label: "Website", render: (l) => <WebsiteCell lead={l} /> },
  { id: "signal", label: "Signal", render: (l) => <SignalBadge lead={l} /> },
  { id: "realness", label: "Realness", render: (l) => <RealnessBadge lead={l} /> },
  { id: "status", label: "Status", render: (l) => <StatusBadge lead={l} /> },
  // Subject of the lead's latest email (the draft waiting to go out).
  { id: "subject", label: "Email subject", render: (l) => <TextCell value={l.draft_subject} maxWidth={280} /> },
  { id: "contact", label: "Contact person", render: (l) => <TextCell value={l.name} /> },
  {
    id: "whatsapp",
    label: "WhatsApp",
    render: (l) => <TextCell value={l.whatsapp} numeric color="var(--color-accent-green)" />,
  },
  { id: "compliment", label: "Compliment", render: (l) => <TextCell value={l.compliment} maxWidth={320} /> },
  {
    id: "location",
    label: "Location",
    render: (l) => <TextCell value={l.city ? [l.city, l.country].filter(Boolean).join(", ") : l.country} />,
  },
  { id: "type", label: "Type", render: (l) => <TextCell value={l.business_type} capitalize /> },
  {
    id: "date",
    label: "Added",
    render: (l) => (
      <TextCell
        value={l.created_at ? new Date(l.created_at).toLocaleDateString() : ""}
        color="var(--color-text-muted)"
      />
    ),
  },
];

const DEFAULT_COLUMNS = ["business", "email", "phone", "website", "signal", "status"];

// Falls back to the defaults when storage is unavailable or holds stale ids.
function loadVisible() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
    if (Array.isArray(saved)) {
      const ids = saved.filter((id) => LEAD_COLUMNS.some((c) => c.id === id));
      if (ids.length) return new Set(ids);
    }
  } catch {
    /* storage unavailable or corrupt — use defaults */
  }
  return new Set(DEFAULT_COLUMNS);
}

/**
 * The shared column choice. Returns { shown, visible, toggle, ids }:
 * `shown` = column defs to render (registry order), `ids` = their ids for
 * the export call, `toggle(id)` flips one (at least one stays on).
 */
export function useLeadColumns() {
  const [visible, setVisible] = useState(loadVisible);

  useEffect(() => {
    const sync = () => setVisible(loadVisible());
    const onStorage = (e) => e.key === STORAGE_KEY && sync();
    window.addEventListener(CHANGE_EVENT, sync);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(CHANGE_EVENT, sync);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  const toggle = useCallback((columnId) => {
    const next = loadVisible();
    if (next.has(columnId) && next.size === 1) return; // keep at least one
    if (next.has(columnId)) next.delete(columnId);
    else next.add(columnId);
    setVisible(next);
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify([...next]));
    } catch {
      /* storage unavailable — the choice just won't persist */
    }
    window.dispatchEvent(new Event(CHANGE_EVENT));
  }, []);

  const shown = LEAD_COLUMNS.filter((c) => visible.has(c.id));
  return { shown, visible, toggle, ids: shown.map((c) => c.id) };
}

/** The Columns button + checklist, for any screen showing a lead table. */
export function ColumnsMenu({ columns, align = "right" }) {
  const { visible, toggle } = columns;
  const [open, setOpen] = useState(false);
  const ref = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e) => {
      if (!ref.current?.contains(e.target)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  return (
    <div ref={ref} style={{ position: "relative" }}>
      <button
        type="button"
        className="btn btn-ghost"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-haspopup="menu"
        title="Show or hide columns"
      >
        <Columns3 size={14} />
        Columns
      </button>
      {open && (
        <div
          className="dropdown-menu"
          role="menu"
          style={align === "left" ? { left: 0, right: "auto" } : undefined}
        >
          <div style={{ padding: "4px 10px 6px", fontSize: 11, color: "var(--color-text-tertiary)", maxWidth: 230, whiteSpace: "normal", lineHeight: 1.4 }}>
            Same columns on Leads, pipelines, Send Mail and downloads.
          </div>
          {LEAD_COLUMNS.map((column) => {
            const checked = visible.has(column.id);
            const locked = checked && visible.size === 1;
            return (
              <label
                key={column.id}
                className="menu-item"
                style={{ opacity: locked ? 0.6 : 1, cursor: locked ? "not-allowed" : "pointer" }}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={locked}
                  onChange={() => toggle(column.id)}
                />
                {column.label}
              </label>
            );
          })}
        </div>
      )}
    </div>
  );
}
