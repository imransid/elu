/**
 * EluInstnt — Leads Dashboard Screen
 * Main table view with filters, search, pagination, and stats bar.
 *
 * Toolbar (left to right):
 *   Search · Status filter · Refresh · Columns · Export · Import · Remove empty · Clear all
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
  Mail,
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

const PER_PAGE = 25;
const SEARCH_DEBOUNCE_MS = 300;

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
  return rawWebsite.replace(/^https?:\/\//i, "").replace(/\/$/, "");
}

// Intent-signal pill: shows the strongest "why now" trigger on a lead
// (hiring / funding-news / tech) with the score in the tooltip. The email
// writer opens on this same signal, so a green "Hiring" pill means the
// outreach for that lead already references their open roles.
const SIGNAL_PALETTE = {
  hiring: { bg: "#ecfdf5", fg: "#047857", label: "Hiring" },
  funding: { bg: "#eff6ff", fg: "#1d4ed8", label: "News" },
  tech: { bg: "#f5f3ff", fg: "#6d28d9", label: "Tech" },
};

function SignalBadge({ lead }) {
  const score = lead?.signal_score || 0;
  const top = lead?.signals?.top;
  if (!score || !top) {
    return <span style={{ color: "var(--color-text-tertiary, #9ca3af)" }}>—</span>;
  }
  const p = SIGNAL_PALETTE[top.type] || SIGNAL_PALETTE.tech;
  return (
    <span
      title={`${top.text} (signal score ${score}/100)`}
      style={{
        display: "inline-flex",
        alignItems: "center",
        padding: "2px 8px",
        borderRadius: 999,
        fontSize: 11,
        fontWeight: 700,
        background: p.bg,
        color: p.fg,
        whiteSpace: "nowrap",
      }}
    >
      {p.label}
    </span>
  );
}

// Realness score badge — is this a REAL business, not fake/parked? 0-100 with the
// factor breakdown in the tooltip so the user can trust + filter the list.
function RealnessBadge({ lead }) {
  const score = lead?.realness_score;
  if (score == null) {
    return <span style={{ color: "var(--color-text-tertiary, #9ca3af)" }}>—</span>;
  }
  const band = lead?.realness_factors?.band
    || (score >= 70 ? "strong" : score >= 45 ? "likely" : score >= 25 ? "weak" : "suspect");
  const c = score >= 70 ? { bg: "#dcfce7", fg: "#166534" }
    : score >= 45 ? { bg: "#fef9c3", fg: "#854d0e" }
      : score >= 25 ? { bg: "#ffedd5", fg: "#9a3412" }
        : { bg: "#fee2e2", fg: "#991b1b" };
  const factors = lead?.realness_factors?.factors || [];
  const hit = factors.filter((f) => f.points > 0).map((f) => `${f.name} +${f.points}`).join(", ");
  return (
    <span
      title={`Realness ${score}/100 (${band})${hit ? " — " + hit : ""}. Higher = more likely a real, active business.`}
      style={{
        display: "inline-flex", alignItems: "center", padding: "2px 8px", borderRadius: 999,
        fontSize: 11, fontWeight: 700, background: c.bg, color: c.fg, whiteSpace: "nowrap",
      }}
    >
      {score} · {band}
    </span>
  );
}

export default function LeadsDashboard() {
  const navigate = useNavigate();
  const columnConfig = useMemo(
    () => [
      { id: "business", label: "Business" },
      { id: "realness", label: "Realness" },
      { id: "signal", label: "Signal" },
      { id: "website", label: "Website" },
      { id: "contact", label: "Contact" },
      { id: "email", label: "Email" },
      { id: "whatsapp", label: "WhatsApp" },
      { id: "compliment", label: "Compliment" },
      { id: "location", label: "Location" },
      { id: "type", label: "Type" },
      { id: "status", label: "Status" },
      { id: "date", label: "Date" },
    ],
    [],
  );
  const columnIds = useMemo(
    () => columnConfig.map((column) => column.id),
    [columnConfig],
  );
  const defaultVisibleColumnIds = useMemo(
    () => new Set(["business", "signal", "website", "email"]),
    [],
  );
  const [visibleColumns, setVisibleColumns] = useState(() =>
    columnIds.reduce(
      (acc, columnId) => ({
        ...acc,
        [columnId]: defaultVisibleColumnIds.has(columnId),
      }),
      {},
    ),
  );
  const [showColumnMenu, setShowColumnMenu] = useState(false);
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

  useEffect(() => {
    const handleDocumentClick = (event) => {
      if (!columnMenuRef.current?.contains(event.target)) {
        setShowColumnMenu(false);
      }
    };
    document.addEventListener("mousedown", handleDocumentClick);
    return () => document.removeEventListener("mousedown", handleDocumentClick);
  }, []);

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
    // Confirm so a misclick can't silently nuke rows. Pipeline runs and
    // winning examples are preserved — only the leads themselves go.
    if (!window.confirm("Remove every lead with no website and no email?"))
      return;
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
    const msg =
      "Permanently delete ALL leads, emails, analyses, pipeline history, and winning examples?\n\nSettings are not removed.";
    if (!window.confirm(msg)) return;
    if (!window.confirm("This cannot be undone. Continue?")) return;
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

  const visibleColumnCount = columnIds.filter(
    (columnId) => visibleColumns[columnId],
  ).length;
  const toggleColumn = (columnId) => {
    if (visibleColumns[columnId] && visibleColumnCount === 1) return;
    setVisibleColumns((prev) => ({ ...prev, [columnId]: !prev[columnId] }));
  };

  // While any blocking action is in-flight, lock the OTHER action buttons
  // so the user can't fire two destructive operations at once. This is
  // why the Remove/Clear buttons also disable during Export/Import.
  const anyActionBusy = exporting || importing || pruning || clearing;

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
      {/* Stats Bar */}
      <div style={{ display: "flex", gap: "12px" }}>
        {[
          {
            label: "Total Leads",
            value: stats?.total_leads ?? "—",
            icon: Users,
            color: "var(--color-brand-500)",
          },
          {
            label: "Sent Today",
            value: stats?.emails_sent_today ?? "—",
            icon: Mail,
            color: "var(--color-accent-blue)",
          },
          {
            label: "Reply Rate",
            value: stats ? `${stats.reply_rate}%` : "—",
            icon: TrendingUp,
            color: "var(--color-accent-green)",
          },
          {
            label: "Active",
            value: stats?.active_pipelines ?? "—",
            icon: Activity,
            color: "var(--color-accent-amber)",
          },
        ].map((s) => (
          <div
            key={s.label}
            className="glass-card"
            style={{
              flex: 1,
              display: "flex",
              alignItems: "center",
              gap: "12px",
              padding: "14px 16px",
            }}
          >
            <div
              style={{
                width: 36,
                height: 36,
                borderRadius: "var(--radius-md)",
                background: `${s.color}15`,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: s.color,
              }}
            >
              <s.icon size={18} />
            </div>
            <div>
              <div
                style={{
                  fontSize: "20px",
                  fontWeight: 700,
                  color: "var(--color-text-primary)",
                }}
              >
                {s.value}
              </div>
              <div
                style={{
                  fontSize: "11px",
                  color: "var(--color-text-tertiary)",
                }}
              >
                {s.label}
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* Header + Filters */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "12px",
          flexWrap: "wrap",
        }}
      >
        <h1
          style={{
            fontSize: "20px",
            fontWeight: 700,
            flex: 1,
            color: "var(--color-text-primary)",
          }}
        >
          Leads
        </h1>
        <div style={{ position: "relative", width: "240px" }}>
          <Search
            size={14}
            style={{
              position: "absolute",
              left: "10px",
              top: "50%",
              transform: "translateY(-50%)",
              color: "var(--color-text-muted)",
            }}
          />
          <input
            id="leads-search"
            className="input"
            placeholder="Search leads…"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            style={{ paddingLeft: "32px" }}
          />
        </div>
        <select
          className="select"
          style={{ width: "140px" }}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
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
        >
          <option value="">All quality</option>
          <option value="hide-suspect">Hide suspect</option>
          <option value="strong">✅ Strong only</option>
        </select>
        {/* SEND MAIL — fires the bulk-send modal scoped to whatever
            filter the user has currently set (status / search / etc).
            The modal does its own preflight (audience breakdown +
            tracking diagnostic) before any SMTP traffic. */}
        <button
          type="button"
          className="btn"
          disabled={anyActionBusy || total === 0}
          onClick={() => setBulkOpen(true)}
          title={
            total === 0
              ? "No leads in scope"
              : "Send mail to every lead matching the current filter"
          }
          style={{
            background:
              "linear-gradient(135deg, var(--color-brand-500), var(--color-brand-400))",
            color: "#fff",
            fontWeight: 700,
            boxShadow:
              "0 4px 14px rgba(109, 40, 217, .35), inset 0 1px 0 rgba(255,255,255,.18)",
          }}
        >
          <Mail size={14} />
          Send Mail
        </button>
        {softwareFilter === "software" && (
          <button
            type="button"
            className="btn"
            disabled={anyActionBusy}
            onClick={() => setBulkApplyOpen(true)}
            title="Send a tailored cover letter + your CV to every software/app-dev lead"
            style={{
              background:
                "linear-gradient(135deg, #0ea5e9, #6366f1)",
              color: "#fff",
              fontWeight: 700,
            }}
          >
            <FileText size={14} />
            Apply to all (CV + cover letter)
          </button>
        )}
        <button
          className="btn btn-ghost"
          onClick={() => {
            fetchLeads();
            fetchStats();
          }}
          aria-label="Refresh"
          title="Refresh"
        >
          <RefreshCw size={14} />
        </button>
        <div ref={columnMenuRef} style={{ position: "relative" }}>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => setShowColumnMenu((prev) => !prev)}
            aria-expanded={showColumnMenu}
            title="Show or hide columns"
          >
            <Columns3 size={14} />
            Columns
          </button>
          {showColumnMenu && (
            <div
              className="glass-card"
              style={{
                position: "absolute",
                top: "calc(100% + 8px)",
                right: 0,
                width: "200px",
                padding: "10px",
                zIndex: 10,
                display: "flex",
                flexDirection: "column",
                gap: "8px",
                border: "1px solid var(--color-surface-300)",
              }}
            >
              {columnConfig.map((column) => {
                const checked = visibleColumns[column.id];
                const disabled = checked && visibleColumnCount === 1;
                return (
                  <label
                    key={column.id}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: "8px",
                      fontSize: "12px",
                      color: "var(--color-text-secondary)",
                      opacity: disabled ? 0.6 : 1,
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={disabled}
                      onChange={() => toggleColumn(column.id)}
                    />
                    {column.label}
                  </label>
                );
              })}
            </div>
          )}
        </div>

        {/* Export — disabled when DB is empty (nothing to export) and while
            any other destructive action is running. */}
        <button
          type="button"
          className="btn btn-ghost"
          disabled={anyActionBusy || total === 0}
          onClick={handleExport}
          title={
            total === 0
              ? "No leads to export"
              : "Download all leads as Excel (.xlsx)"
          }
        >
          <Download size={14} />
          {exporting ? "Exporting…" : "Export"}
        </button>

        {/* Import — works on an empty DB too (that's the typical first use:
            seed a fresh install from a previous export). Only blocked while
            another action is running. */}
        <button
          type="button"
          className="btn btn-ghost"
          disabled={anyActionBusy}
          onClick={handleImportClick}
          title="Import leads from .xlsx or .csv (smart deduplication)"
        >
          <Upload size={14} />
          {importing ? "Importing…" : "Import"}
        </button>

        {/* Hidden file input — driven by the Import button's click handler.
            Kept inside the toolbar (rather than at the body root) so React's
            render tree stays simple and the input is always live whenever
            the button next to it is rendered. */}
        <input
          ref={fileInputRef}
          type="file"
          accept=".xlsx,.xlsm,.csv"
          style={{ display: "none" }}
          onChange={handleImportFile}
        />

        <button
          type="button"
          className="btn btn-ghost"
          disabled={anyActionBusy || total === 0}
          onClick={handleRemoveEmptyLeads}
          title={
            total === 0
              ? "No leads loaded"
              : "Delete leads that have no website and no email"
          }
        >
          <Filter size={14} />
          {pruning ? "Removing…" : "Remove empty"}
        </button>
        <button
          type="button"
          className="btn btn-danger"
          disabled={anyActionBusy || total === 0}
          onClick={handleClearAllData}
          title={
            total === 0
              ? "No data to clear"
              : "Delete all leads and related data"
          }
        >
          <Trash2 size={14} />
          {clearing ? "Clearing…" : "Clear all data"}
        </button>
      </div>

      {/* Table */}
      <div
        style={{
          flex: 1,
          overflow: "auto",
          borderRadius: "var(--radius-lg)",
          border: "1px solid var(--color-surface-300)",
          background: "var(--color-surface-100)",
        }}
      >
        <table className="data-table">
          <thead>
            <tr>
              {visibleColumns.business && <th>Business</th>}
              {visibleColumns.realness && <th>Realness</th>}
              {visibleColumns.signal && <th>Signal</th>}
              {visibleColumns.website && <th>Website</th>}
              {visibleColumns.contact && <th>Contact</th>}
              {visibleColumns.email && <th>Email</th>}
              {visibleColumns.whatsapp && <th>WhatsApp</th>}
              {visibleColumns.compliment && <th>Compliment</th>}
              {visibleColumns.location && <th>Location</th>}
              {visibleColumns.type && <th>Type</th>}
              {visibleColumns.status && <th>Status</th>}
              {visibleColumns.date && <th>Date</th>}
            </tr>
          </thead>
          <tbody>
            {loading ? (
              Array.from({ length: 8 }).map((_, i) => (
                <tr key={i}>
                  {Array.from({ length: visibleColumnCount }).map((_, j) => (
                    <td key={j}>
                      <div
                        className="skeleton"
                        style={{ height: 14, width: "80%" }}
                      />
                    </td>
                  ))}
                </tr>
              ))
            ) : leads.length === 0 ? (
              <tr>
                <td
                  colSpan={visibleColumnCount}
                  style={{
                    textAlign: "center",
                    padding: "60px",
                    color: "var(--color-text-muted)",
                  }}
                >
                  No leads found. Start a pipeline to generate leads.
                </td>
              </tr>
            ) : (
              leads.map((lead) => (
                <tr key={lead.id} onClick={() => navigate(`/leads/${lead.id}`)}>
                  {visibleColumns.business && (
                    <td
                      style={{
                        fontWeight: 500,
                        color: "var(--color-text-primary)",
                        maxWidth: "200px",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {lead.business_name}
                    </td>
                  )}
                  {visibleColumns.realness && (
                    <td>
                      <RealnessBadge lead={lead} />
                    </td>
                  )}
                  {visibleColumns.signal && (
                    <td>
                      <SignalBadge lead={lead} />
                    </td>
                  )}
                  {visibleColumns.website && (
                    <td
                      style={{
                        fontSize: "12px",
                        maxWidth: "220px",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {(() => {
                        const websiteValue = getWebsiteValue(lead);
                        if (!websiteValue) return "—";
                        return (
                          <a
                            href={getWebsiteLink(websiteValue)}
                            target="_blank"
                            rel="noreferrer"
                            onClick={(e) => e.stopPropagation()}
                            style={{ color: "var(--color-accent-blue)" }}
                          >
                            {getWebsiteLabel(websiteValue)}
                          </a>
                        );
                      })()}
                    </td>
                  )}
                  {visibleColumns.contact && <td>{lead.name || "—"}</td>}
                  {visibleColumns.email && (
                    <td style={{ fontSize: "12px" }}>{lead.email || "—"}</td>
                  )}
                  {visibleColumns.whatsapp && (
                    <td style={{ fontSize: "12px" }}>
                      {lead.whatsapp ? (
                        <span style={{ color: "#25D366" }}>{lead.whatsapp}</span>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {visibleColumns.compliment && (
                    <td
                      style={{
                        fontSize: "12px",
                        maxWidth: "320px",
                        color: "var(--color-text-secondary)",
                        fontStyle: lead.compliment ? "normal" : "italic",
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                      }}
                      title={lead.compliment || ""}
                    >
                      {lead.compliment || "—"}
                    </td>
                  )}
                  {visibleColumns.location && (
                    <td>
                      {lead.city
                        ? `${lead.city}, ${lead.country}`
                        : lead.country || "—"}
                    </td>
                  )}
                  {visibleColumns.type && (
                    <td>
                      <span
                        style={{
                          fontSize: "12px",
                          textTransform: "capitalize",
                        }}
                      >
                        {lead.business_type || "—"}
                      </span>
                    </td>
                  )}
                  {visibleColumns.status && (
                    <td>
                      <span
                        className={`badge badge-${lead.email_status || "draft"}`}
                      >
                        {lead.email_status || "new"}
                      </span>
                    </td>
                  )}
                  {visibleColumns.date && (
                    <td
                      style={{
                        fontSize: "12px",
                        color: "var(--color-text-muted)",
                      }}
                    >
                      {lead.created_at
                        ? new Date(lead.created_at).toLocaleDateString()
                        : "—"}
                    </td>
                  )}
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
          fontSize: "12px",
          color: "var(--color-text-tertiary)",
        }}
      >
        <span>{total} leads total</span>
        <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
          <button
            className="btn btn-ghost"
            disabled={page <= 1}
            onClick={() => setPage((p) => p - 1)}
            style={{ padding: "4px 8px" }}
          >
            <ChevronLeft size={14} /> Prev
          </button>
          <span>
            Page {page} of {totalPages}
          </span>
          <button
            className="btn btn-ghost"
            disabled={page >= totalPages}
            onClick={() => setPage((p) => p + 1)}
            style={{ padding: "4px 8px" }}
          >
            Next <ChevronRight size={14} />
          </button>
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
