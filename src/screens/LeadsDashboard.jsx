/**
 * EluInstnt — Leads Dashboard Screen
 * Main table view with filters, search, pagination, and stats bar.
 *
 * Header:  Import · Export · More (Remove empty, Clear all data) · Send Mail
 * Toolbar: Search · Status · Type · Signal · Quality filters · Columns · Refresh
 *
 * Export streams a server-built .xlsx of every lead. Import accepts
 * .xlsx or .csv and uses smart deduplication on the backend (matches
 * by id → email → website → phone → name+city, fills in blank fields
 * only) so re-importing an edited export never creates duplicates.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  Activity,
  ChevronLeft,
  ChevronRight,
  Columns3,
  Download,
  FileText,
  Filter,
  Globe,
  Mail,
  MapPin,
  MoreHorizontal,
  RefreshCw,
  Search,
  Trash2,
  TrendingUp,
  Upload,
  Users,
} from "lucide-react";
import {
  cleanupEmptyLeads,
  clearAllLeadsData,
  exportLeadsXlsx,
  getLeads,
  getStats,
  importLeadsFile,
} from "../api/client.js";
import BulkSendModal from "../components/BulkSendModal.jsx";
import BulkApplyModal from "../components/BulkApplyModal.jsx";
import { useConfirm } from "../components/ConfirmDialog.jsx";

const PER_PAGE = 25;
const SEARCH_DEBOUNCE_MS = 300;
const COLUMNS_STORAGE_KEY = "elu-leads-columns";

function getWebsiteValue(lead) {
  return (
    lead?.website ||
    lead?.website_url ||
    lead?.site_url ||
    lead?.url ||
    lead?.domain ||
    ""
  );
}

function getWebsiteLink(rawWebsite) {
  if (!rawWebsite) return "";
  return /^https?:\/\//i.test(rawWebsite)
    ? rawWebsite
    : `https://${rawWebsite}`;
}

function getWebsiteLabel(rawWebsite) {
  if (!rawWebsite) return "—";
  return rawWebsite
    .replace(/^https?:\/\//i, "")
    .replace(/^www\./i, "")
    .replace(/\/$/, "");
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

// Column registry — order here is the table + Columns-menu order.
const COLUMNS = [
  { id: "business", label: "Business", render: (l) => <BusinessCell lead={l} /> },
  { id: "email", label: "Email", render: (l) => <TextCell value={l.email} /> },
  { id: "phone", label: "Phone", render: (l) => <TextCell value={l.phone} numeric maxWidth={170} /> },
  { id: "website", label: "Website", render: (l) => <WebsiteCell lead={l} /> },
  { id: "signal", label: "Signal", render: (l) => <SignalBadge lead={l} /> },
  { id: "realness", label: "Realness", render: (l) => <RealnessBadge lead={l} /> },
  { id: "status", label: "Status", render: (l) => <StatusBadge lead={l} /> },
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
    render: (l) => <TextCell value={l.city ? `${l.city}, ${l.country}` : l.country} />,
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

// Column choice is a per-viewer convenience: kept in localStorage, falling
// back to the defaults when storage is unavailable or holds stale ids.
function loadVisibleColumns() {
  try {
    const saved = JSON.parse(localStorage.getItem(COLUMNS_STORAGE_KEY) || "null");
    if (Array.isArray(saved)) {
      const ids = saved.filter((id) => COLUMNS.some((c) => c.id === id));
      if (ids.length) return new Set(ids);
    }
  } catch {
    /* storage unavailable or corrupt — use defaults */
  }
  return new Set(DEFAULT_COLUMNS);
}

export default function LeadsDashboard() {
  const navigate = useNavigate();
  const confirm = useConfirm();
  const [visibleColumns, setVisibleColumns] = useState(loadVisibleColumns);
  const [openMenu, setOpenMenu] = useState(null); // null | "columns" | "more"
  const [leads, setLeads] = useState([]);
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);

  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [softwareFilter, setSoftwareFilter] = useState(""); // "" | "software"
  const [signalFilter, setSignalFilter] = useState(""); // "" | "hot"
  const [qualityFilter, setQualityFilter] = useState(""); // "" | "hide-suspect" | "strong"
  const [clearing, setClearing] = useState(false);
  const [pruning, setPruning] = useState(false);

  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkApplyOpen, setBulkApplyOpen] = useState(false);
  const fileInputRef = useRef(null);

  // --- Debounce the search input (no more double-fetch on mount) ---
  useEffect(() => {
    const t = setTimeout(
      () => setDebouncedSearch(searchInput.trim()),
      SEARCH_DEBOUNCE_MS,
    );
    return () => clearTimeout(t);
  }, [searchInput]);

  // --- Reset to page 1 whenever the effective filters change ---
  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, statusFilter, softwareFilter, signalFilter, qualityFilter]);

  const params = useMemo(() => {
    const p = { page, per_page: PER_PAGE };
    if (debouncedSearch) p.search = debouncedSearch;
    if (statusFilter) p.status = statusFilter;
    if (softwareFilter === "software") p.is_software = true;
    // "Hot signals" filter: only leads with a fresh intent trigger, hottest
    // first (so the user works timing-triggered leads before they go stale).
    if (signalFilter === "hot") {
      p.has_signal = true;
      p.sort = "signal";
    }
    // Realness quality filter: hide likely-fake/parked leads, or show only strong ones.
    if (qualityFilter === "hide-suspect") p.min_realness = 25;
    else if (qualityFilter === "strong") { p.min_realness = 70; p.sort = "realness"; }
    return p;
  }, [page, debouncedSearch, statusFilter, softwareFilter, signalFilter, qualityFilter]);

  // --- Keep the latest fetch in-flight only (stale responses ignored) ---
  const fetchIdRef = useRef(0);
  const columnMenuRef = useRef(null);
  const moreMenuRef = useRef(null);
  const fetchLeads = useCallback(async () => {
    const myId = ++fetchIdRef.current;
    setLoading(true);
    try {
      const data = await getLeads(params);
      if (myId !== fetchIdRef.current) return; // stale
      setLeads(data.leads);
      setTotalPages(data.total_pages);
      setTotal(data.total);
    } catch {
      /* handled by axios interceptor */
    } finally {
      if (myId === fetchIdRef.current) setLoading(false);
    }
  }, [params]);

  useEffect(() => {
    fetchLeads();
  }, [fetchLeads]);

  // Close an open dropdown on any click outside it.
  useEffect(() => {
    if (!openMenu) return;
    const ref = openMenu === "columns" ? columnMenuRef : moreMenuRef;
    const handleDocumentClick = (event) => {
      if (!ref.current?.contains(event.target)) setOpenMenu(null);
    };
    document.addEventListener("mousedown", handleDocumentClick);
    return () => document.removeEventListener("mousedown", handleDocumentClick);
  }, [openMenu]);

  useEffect(() => {
    try {
      localStorage.setItem(COLUMNS_STORAGE_KEY, JSON.stringify([...visibleColumns]));
    } catch {
      /* storage unavailable — the choice just won't persist */
    }
  }, [visibleColumns]);

  const fetchStats = useCallback(async () => {
    try {
      setStats(await getStats());
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    fetchStats();
    const i = setInterval(fetchStats, 30000);
    return () => clearInterval(i);
  }, [fetchStats]);

  // ----------------------------------------------------------------------- //
  // Export handler — downloads .xlsx via the browser's native save dialog.
  // No alert on success: the file appearing in Downloads is feedback enough.
  // ----------------------------------------------------------------------- //
  const handleExport = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const result = await exportLeadsXlsx();
      console.log(
        `[export] downloaded ${result.filename} (${result.size} bytes)`,
      );
    } catch (err) {
      window.alert(`Export failed: ${err.message}`);
    }
    setExporting(false);
  };

  // ----------------------------------------------------------------------- //
  // Import handlers — Click button → opens hidden file input → on file
  // selected, POST it as multipart/form-data to /api/leads/import. Backend
  // does the smart dedup (id → email → website → phone → name+city).
  // ----------------------------------------------------------------------- //
  const handleImportClick = () => {
    fileInputRef.current?.click();
  };

  const handleImportFile = async (event) => {
    const file = event.target.files?.[0];
    // Reset the input so picking the same file twice in a row still fires
    // the change event the second time.
    event.target.value = "";
    if (!file) return;

    setImporting(true);
    try {
      const summary = await importLeadsFile(file);
      const lines = [
        `Import complete:`,
        `  • ${summary.inserted} new leads added`,
        `  • ${summary.updated} existing leads updated (filled in blank fields)`,
        `  • ${summary.unchanged} leads matched but already complete (no changes)`,
        summary.skipped > 0
          ? `  • ${summary.skipped} skipped (couldn't match or insert)`
          : null,
        summary.errors > 0
          ? `  • ${summary.errors} errors — check the backend log`
          : null,
      ]
        .filter(Boolean)
        .join("\n");
      window.alert(lines);
      // Refresh table + stats so the user immediately sees the new rows.
      await fetchLeads();
      await fetchStats();
    } catch (err) {
      const detail = err.response?.data?.detail || err.message;
      window.alert(`Import failed: ${detail}`);
    }
    setImporting(false);
  };

  const handleRemoveEmptyLeads = async () => {
    setOpenMenu(null);
    // Confirm so a misclick can't silently nuke rows. Pipeline runs and
    // winning examples are preserved — only the leads themselves go.
    const confirmed = await confirm({
      title: "Remove leads with no contact info?",
      message:
        "Deletes every lead that has no website, email, phone or WhatsApp. " +
        "Leads you can still reach in any of those ways are kept.",
      confirmLabel: "Remove leads",
      tone: "danger",
    });
    if (!confirmed) return;
    setPruning(true);
    try {
      const myId = ++fetchIdRef.current;
      const result = await cleanupEmptyLeads();
      const data = await getLeads(params);
      if (myId !== fetchIdRef.current) return;
      setLeads(data.leads);
      setTotalPages(data.total_pages);
      setTotal(data.total);
      await fetchStats();
      const n = result?.deleted ?? 0;
      window.alert(
        n === 0
          ? "No empty leads to remove."
          : `Removed ${n} empty lead${n === 1 ? "" : "s"}.`,
      );
    } catch {
      /* axios interceptor */
    } finally {
      setPruning(false);
    }
  };

  const handleClearAllData = async () => {
    setOpenMenu(null);
    const confirmed = await confirm({
      title: "Clear all data?",
      message:
        "Permanently deletes every lead with its emails and analyses, all searches, " +
        "and the writer's winning examples.\nSettings, email accounts and templates are kept.",
      details: [{ value: stats?.total_leads ?? total, label: "leads" }],
      confirmLabel: "Delete everything",
      tone: "danger",
      requireText: "DELETE",
    });
    if (!confirmed) return;
    setClearing(true);
    try {
      const myId = ++fetchIdRef.current;
      await clearAllLeadsData();
      const p = { page: 1, per_page: PER_PAGE };
      if (debouncedSearch) p.search = debouncedSearch;
      if (statusFilter) p.status = statusFilter;
      const data = await getLeads(p);
      if (myId !== fetchIdRef.current) return;
      setLeads(data.leads);
      setTotalPages(data.total_pages);
      setTotal(data.total);
      setPage(1);
      await fetchStats();
    } catch {
      /* axios interceptor */
    } finally {
      setClearing(false);
    }
  };

  const shownColumns = COLUMNS.filter((c) => visibleColumns.has(c.id));
  const toggleColumn = (columnId) => {
    setVisibleColumns((prev) => {
      if (prev.has(columnId) && prev.size === 1) return prev; // keep at least one
      const next = new Set(prev);
      if (next.has(columnId)) next.delete(columnId);
      else next.add(columnId);
      return next;
    });
  };

  // While any blocking action is in-flight, lock the OTHER action buttons
  // so the user can't fire two destructive operations at once. This is
  // why the Remove/Clear buttons also disable during Export/Import.
  const anyActionBusy = exporting || importing || pruning || clearing;

  const hasFilters = Boolean(
    debouncedSearch || statusFilter || softwareFilter || signalFilter || qualityFilter,
  );
  const firstShown = total === 0 ? 0 : (page - 1) * PER_PAGE + 1;
  const lastShown = Math.min(page * PER_PAGE, total);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{
        height: "100%",
        display: "flex",
        flexDirection: "column",
        padding: "24px",
        gap: "16px",
      }}
    >
      {/* Header — title + page actions */}
      <div
        style={{
          display: "flex",
          alignItems: "flex-end",
          justifyContent: "space-between",
          gap: 16,
          flexWrap: "wrap",
        }}
      >
        <div>
          <h1
            style={{
              fontSize: 22,
              fontWeight: 700,
              color: "var(--color-text-primary)",
              letterSpacing: "-0.3px",
            }}
          >
            Leads
          </h1>
          <p style={{ fontSize: 13, color: "var(--color-text-tertiary)", marginTop: 2 }}>
            Every business your searches found. Click a lead for details and outreach.
          </p>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          {/* Import — works on an empty DB too (that's the typical first use:
              seed a fresh install from a previous export). */}
          <button
            type="button"
            className="btn btn-secondary"
            disabled={anyActionBusy}
            onClick={handleImportClick}
            title="Import leads from .xlsx or .csv (smart deduplication)"
          >
            <Upload size={14} />
            {importing ? "Importing…" : "Import"}
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx,.xlsm,.csv"
            style={{ display: "none" }}
            onChange={handleImportFile}
          />

          <button
            type="button"
            className="btn btn-secondary"
            disabled={anyActionBusy || total === 0}
            onClick={handleExport}
            title={total === 0 ? "No leads to export" : "Download all leads as Excel (.xlsx)"}
          >
            <Download size={14} />
            {exporting ? "Exporting…" : "Export"}
          </button>

          {/* Destructive / rare actions live behind "More" so they're never
              one stray click away. */}
          <div ref={moreMenuRef} style={{ position: "relative" }}>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ padding: "8px 10px" }}
              onClick={() => setOpenMenu((m) => (m === "more" ? null : "more"))}
              aria-expanded={openMenu === "more"}
              aria-haspopup="menu"
              aria-label="More actions"
              title="More actions"
            >
              {pruning || clearing ? <RefreshCw size={16} className="animate-spin" /> : <MoreHorizontal size={16} />}
            </button>
            {openMenu === "more" && (
              <div className="dropdown-menu" role="menu" style={{ minWidth: 260 }}>
                <button
                  type="button"
                  role="menuitem"
                  className="menu-item"
                  disabled={anyActionBusy || total === 0}
                  onClick={handleRemoveEmptyLeads}
                  title="Deletes leads with no website, email, phone or WhatsApp"
                >
                  <Filter size={14} />
                  Remove leads with no contact info
                </button>
                <div className="menu-divider" />
                <button
                  type="button"
                  role="menuitem"
                  className="menu-item is-danger"
                  disabled={anyActionBusy || total === 0}
                  onClick={handleClearAllData}
                >
                  <Trash2 size={14} />
                  Clear all data…
                </button>
              </div>
            )}
          </div>

          {softwareFilter === "software" && (
            <button
              type="button"
              className="btn"
              disabled={anyActionBusy}
              onClick={() => setBulkApplyOpen(true)}
              title="Send a tailored cover letter + your CV to every software/app-dev lead"
              style={{
                background: "linear-gradient(135deg, #0ea5e9, #6366f1)",
                color: "#fff",
                fontWeight: 700,
              }}
            >
              <FileText size={14} />
              Apply to all (CV + cover letter)
            </button>
          )}

          {/* SEND MAIL — fires the bulk-send modal scoped to whatever
              filter the user has currently set (status / search / etc).
              The modal does its own preflight (audience breakdown +
              tracking diagnostic) before any SMTP traffic. */}
          <button
            type="button"
            className="btn"
            disabled={anyActionBusy || total === 0}
            onClick={() => setBulkOpen(true)}
            title={total === 0 ? "No leads in scope" : "Send mail to every lead matching the current filter"}
            style={{
              background: "linear-gradient(135deg, var(--color-brand-500), var(--color-brand-400))",
              color: "#fff",
              fontWeight: 700,
              boxShadow: "0 4px 14px rgba(109, 40, 217, .35), inset 0 1px 0 rgba(255,255,255,.18)",
            }}
          >
            <Mail size={14} />
            Send Mail
          </button>
        </div>
      </div>

      {/* Stats Bar */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: "12px" }}>
        {[
          { label: "Total Leads", value: stats?.total_leads ?? "—", icon: Users, color: "var(--color-brand-500)" },
          { label: "Sent Today", value: stats?.emails_sent_today ?? "—", icon: Mail, color: "var(--color-accent-blue)" },
          { label: "Reply Rate", value: stats ? `${stats.reply_rate}%` : "—", icon: TrendingUp, color: "var(--color-accent-green)" },
          { label: "Active Pipelines", value: stats?.active_pipelines ?? "—", icon: Activity, color: "var(--color-accent-amber)" },
        ].map((s) => (
          <div
            key={s.label}
            className="glass-card"
            style={{ display: "flex", alignItems: "center", gap: "12px", padding: "14px 16px" }}
          >
            <div
              style={{
                width: 38,
                height: 38,
                borderRadius: "var(--radius-md)",
                background: `color-mix(in srgb, ${s.color} 14%, transparent)`,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: s.color,
                flexShrink: 0,
              }}
            >
              <s.icon size={18} />
            </div>
            <div>
              <div style={{ fontSize: "20px", fontWeight: 700, color: "var(--color-text-primary)", lineHeight: 1.2 }}>
                {s.value}
              </div>
              <div style={{ fontSize: "11.5px", color: "var(--color-text-tertiary)" }}>{s.label}</div>
            </div>
          </div>
        ))}
      </div>

      {/* Toolbar — search + filters + view controls */}
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <div style={{ position: "relative", flex: "1 1 260px", maxWidth: 380 }}>
          <Search
            size={14}
            style={{
              position: "absolute",
              left: "11px",
              top: "50%",
              transform: "translateY(-50%)",
              color: "var(--color-text-muted)",
            }}
          />
          <input
            id="leads-search"
            className="input"
            placeholder="Search by name, email or phone…"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            style={{ paddingLeft: "34px" }}
          />
        </div>
        <select
          className="select"
          style={{ width: "140px" }}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          aria-label="Email status"
        >
          <option value="">All Status</option>
          <option value="draft">Draft</option>
          <option value="sent">Sent</option>
          <option value="opened">Opened</option>
          <option value="replied">Replied</option>
          <option value="bounced">Bounced</option>
        </select>
        <select
          className="select"
          style={{ width: "170px" }}
          value={softwareFilter}
          onChange={(e) => setSoftwareFilter(e.target.value)}
          title="Separate software / app-dev leads"
          aria-label="Lead type"
        >
          <option value="">All Types</option>
          <option value="software">Software / App-Dev</option>
        </select>
        <select
          className="select"
          style={{ width: "150px" }}
          value={signalFilter}
          onChange={(e) => setSignalFilter(e.target.value)}
          title="Intent signals: leads that are hiring, recently funded, or otherwise worth reaching out to NOW"
          aria-label="Intent signals"
        >
          <option value="">All signals</option>
          <option value="hot">🔥 Hot signals</option>
        </select>
        <select
          className="select"
          style={{ width: "150px" }}
          value={qualityFilter}
          onChange={(e) => setQualityFilter(e.target.value)}
          title="Realness: filter out likely-fake/parked/placeholder leads by their 0-100 realness score"
          aria-label="Lead quality"
        >
          <option value="">All quality</option>
          <option value="hide-suspect">Hide suspect</option>
          <option value="strong">✅ Strong only</option>
        </select>

        <div style={{ flex: 1 }} />

        <div ref={columnMenuRef} style={{ position: "relative" }}>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => setOpenMenu((m) => (m === "columns" ? null : "columns"))}
            aria-expanded={openMenu === "columns"}
            aria-haspopup="menu"
            title="Show or hide columns"
          >
            <Columns3 size={14} />
            Columns
          </button>
          {openMenu === "columns" && (
            <div className="dropdown-menu" role="menu">
              {COLUMNS.map((column) => {
                const checked = visibleColumns.has(column.id);
                const locked = checked && visibleColumns.size === 1;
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
                      onChange={() => toggleColumn(column.id)}
                    />
                    {column.label}
                  </label>
                );
              })}
            </div>
          )}
        </div>
        <button
          type="button"
          className="icon-btn"
          style={{ width: 36, height: 36 }}
          onClick={() => {
            fetchLeads();
            fetchStats();
          }}
          aria-label="Refresh"
          title="Refresh"
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : undefined} />
        </button>
      </div>

      {/* Table card */}
      <div
        style={{
          flex: 1,
          minHeight: 0,
          display: "flex",
          flexDirection: "column",
          borderRadius: "var(--radius-lg)",
          border: "1px solid var(--color-surface-300)",
          background: "var(--color-surface-100)",
          overflow: "hidden",
        }}
      >
        <div style={{ flex: 1, overflow: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                {shownColumns.map((c) => (
                  <th key={c.id}>{c.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {loading && leads.length === 0 ? (
                Array.from({ length: 8 }).map((_, i) => (
                  <tr key={i}>
                    {shownColumns.map((c) => (
                      <td key={c.id}>
                        <div className="skeleton" style={{ height: 14, width: "80%" }} />
                      </td>
                    ))}
                  </tr>
                ))
              ) : leads.length === 0 ? (
                <tr style={{ cursor: "default" }}>
                  <td colSpan={shownColumns.length} style={{ textAlign: "center", padding: "64px 24px" }}>
                    <MapPin size={26} color="var(--color-brand-500)" />
                    <div style={{ fontSize: 14, fontWeight: 600, color: "var(--color-text-primary)", marginTop: 10 }}>
                      {hasFilters ? "No leads match these filters" : "No leads yet"}
                    </div>
                    <div style={{ fontSize: 13, color: "var(--color-text-tertiary)", margin: "4px 0 16px" }}>
                      {hasFilters
                        ? "Try a different search or clear a filter."
                        : "Run a search in New Pipeline to find businesses."}
                    </div>
                    {!hasFilters && (
                      <button className="btn btn-primary" onClick={() => navigate("/pipeline/new")}>
                        <MapPin size={14} />
                        Start a search
                      </button>
                    )}
                  </td>
                </tr>
              ) : (
                leads.map((lead) => (
                  <tr key={lead.id} onClick={() => navigate(`/leads/${lead.id}`)}>
                    {shownColumns.map((c) => (
                      <td key={c.id} style={{ paddingTop: 10, paddingBottom: 10 }}>
                        {c.render(lead)}
                      </td>
                    ))}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            padding: "10px 16px",
            borderTop: "1px solid var(--color-surface-300)",
            fontSize: "12.5px",
            color: "var(--color-text-tertiary)",
          }}
        >
          <span>
            Showing{" "}
            <strong style={{ color: "var(--color-text-primary)" }}>
              {firstShown}–{lastShown}
            </strong>{" "}
            of <strong style={{ color: "var(--color-text-primary)" }}>{total}</strong> leads
          </span>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              className="icon-btn"
              disabled={page <= 1}
              onClick={() => setPage((p) => p - 1)}
              aria-label="Previous page"
              title="Previous page"
              style={{ cursor: page <= 1 ? "not-allowed" : "pointer" }}
            >
              <ChevronLeft size={14} />
            </button>
            <span style={{ minWidth: 90, textAlign: "center" }}>
              Page {page} of {totalPages}
            </span>
            <button
              className="icon-btn"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => p + 1)}
              aria-label="Next page"
              title="Next page"
              style={{ cursor: page >= totalPages ? "not-allowed" : "pointer" }}
            >
              <ChevronRight size={14} />
            </button>
          </div>
        </div>
      </div>

      {/* BULK SEND MODAL — receives the dashboard's current filter so
          the audience preview matches what the user can see on screen. */}
      <BulkSendModal
        open={bulkOpen}
        onClose={() => setBulkOpen(false)}
        filter={params}
        onJobComplete={() => {
          fetchLeads();
          fetchStats();
        }}
      />

      {/* BULK APPLY — cover letter + CV to all eligible software leads. */}
      <BulkApplyModal
        open={bulkApplyOpen}
        onClose={() => setBulkApplyOpen(false)}
        onComplete={() => {
          fetchLeads();
          fetchStats();
        }}
      />
    </motion.div>
  );
}
