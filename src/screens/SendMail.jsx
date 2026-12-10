/**
 * EluInstnt — Send Mail Screen
 * ==============================
 * Every search run from New Pipeline is saved as a lead list. From here the
 * user picks a list and sends its AI drafts or a saved message template in
 * bulk (whole list or a selection, via BulkSendModal) or one lead at a time
 * (editable). The Templates tab manages message templates; the SMTP Settings
 * tab manages the sending accounts (shared with Mailer).
 *
 * A list's table and its CSV download use the shared lead columns (the
 * Leads screen's Columns choice, src/lib/leadColumns.jsx).
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileText,
  ListChecks,
  Loader2,
  MapPin,
  Search,
  Send,
  Server,
  Trash2,
  X,
} from "lucide-react";
import {
  deleteSendMailList,
  exportLeadsCsv,
  getLeadDetail,
  getSendMailListLeads,
  getSendMailLists,
  accountLabel,
  listMailerAccounts,
  listMessageTemplates,
  renderMessageTemplate,
  sendOneLeadEmail,
  setActiveMailerAccount,
} from "../api/client.js";
import BulkSendModal from "../components/BulkSendModal.jsx";
import { useConfirm } from "../components/ConfirmDialog.jsx";
import MessageTemplatesTab from "../components/MessageTemplatesTab.jsx";
import RichTextEditor from "../components/RichTextEditor.jsx";
import { ColumnsMenu, useLeadColumns } from "../lib/leadColumns.jsx";
import { bodyText, looksLikeHtml } from "../lib/emailHtml.js";
import { AccountsManager } from "./Mailer.jsx";

const TABS = [
  { id: "lists", label: "Lists", icon: ListChecks },
  { id: "templates", label: "Templates", icon: FileText },
  { id: "smtp", label: "SMTP Settings", icon: Server },
];

const CONTACTED = new Set(["sent", "opened", "replied"]);

const errorText = (err) => err?.response?.data?.detail || err?.message || "Something went wrong.";

// Long geocoded locations ("Sirajganj, Sirajganj Sadar Upazila, …, Bangladesh")
// show their first part; the full text stays in a tooltip.
const shortPlace = (location) => (location || "").split(",")[0].trim();

const listTitle = (list) => `${capitalize(list.business_type)} · ${shortPlace(list.location)}`;

function capitalize(s) {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
}

// withTime: tells apart several searches made on the same day.
function formatDate(iso, withTime = false) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    ...(withTime ? { hour: "numeric", minute: "2-digit" } : null),
  });
}

// A lead can go out in a bulk send when it has a valid address, a draft,
// and hasn't unsubscribed. A draft whose send failed is retried from its
// row's Send button only — bulk sends skip it.
const isBulkSendable = (lead) =>
  lead.valid_email && !lead.suppressed && lead.draft_id && lead.draft_status === "draft";

// "Mail sent" filter. send_state comes from the backend: sent once any email
// reached the lead, failed if a send failed or bounced, else not_sent.
const SEND_FILTERS = [
  { id: "all", label: "All" },
  { id: "not_sent", label: "Not sent" },
  { id: "sent", label: "Sent" },
  { id: "failed", label: "Failed" },
];

const ROW_CLASS = { sent: "row-sent", failed: "row-failed" };

export default function SendMail() {
  const navigate = useNavigate();
  // ?tab=smtp (or templates) opens that tab directly, e.g. from Settings.
  const [searchParams] = useSearchParams();
  const [tab, setTab] = useState(() => {
    const requested = searchParams.get("tab");
    return TABS.some((t) => t.id === requested) ? requested : "lists";
  });

  // --- Sending accounts (same store + "active" choice as Mailer) ---
  const [accounts, setAccounts] = useState([]);
  const [accountId, setAccountId] = useState(0);

  const loadAccounts = useCallback(async () => {
    try {
      const data = await listMailerAccounts();
      const list = data.accounts || [];
      setAccounts(list);
      setAccountId((cur) => {
        const ids = new Set(list.map((a) => a.id));
        if (ids.has(cur) && cur !== 0) return cur;
        if (ids.has(data.active_id)) return data.active_id;
        return list.find((a) => a.configured)?.id ?? 0;
      });
    } catch {
      setAccounts([]);
    }
  }, []);

  const selectAccount = useCallback((id) => {
    setAccountId(id);
    setActiveMailerAccount(id).catch(() => {});
  }, []);

  useEffect(() => {
    loadAccounts();
  }, [loadAccounts]);

  const hasSender = accounts.some((a) => a.configured);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{ height: "100%", display: "flex", flexDirection: "column", padding: "24px", gap: 16 }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 16 }}>
        <h1
          style={{
            fontSize: 22,
            fontWeight: 700,
            color: "var(--color-text-primary)",
            display: "flex",
            alignItems: "center",
            gap: 10,
          }}
        >
          <Send size={20} />
          Send Mail
        </h1>
        <label style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 12, color: "var(--color-text-tertiary)", whiteSpace: "nowrap" }}>
          Send from
          <select
            className="select"
            value={accountId}
            onChange={(e) => selectAccount(Number(e.target.value))}
            style={{ minWidth: 220, maxWidth: 300 }}
          >
            {accounts.map((a) => (
              <option key={a.id} value={a.id} disabled={!a.configured}>
                {accountLabel(a)}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div style={{ display: "flex", gap: 2, borderBottom: "1px solid var(--color-surface-300)" }}>
        {TABS.map(({ id, label, icon: Icon }) => {
          const active = tab === id;
          return (
            <button
              key={id}
              onClick={() => setTab(id)}
              style={{
                padding: "8px 16px",
                fontSize: 13,
                fontWeight: active ? 600 : 400,
                color: active ? "var(--color-text-primary)" : "var(--color-text-tertiary)",
                background: "none",
                border: "none",
                cursor: "pointer",
                borderBottom: active ? "2px solid var(--color-brand-500)" : "2px solid transparent",
                fontFamily: "var(--font-sans)",
                display: "flex",
                alignItems: "center",
                gap: 6,
              }}
            >
              <Icon size={14} />
              {label}
            </button>
          );
        })}
      </div>

      <div style={{ flex: 1, minHeight: 0 }}>
        {tab === "lists" && (
          <ListsTab
            accounts={accounts}
            accountId={accountId}
            hasSender={hasSender}
            onOpenSmtp={() => setTab("smtp")}
            onNewSearch={() => navigate("/pipeline/new")}
          />
        )}
        {tab === "templates" && <MessageTemplatesTab />}
        {tab === "smtp" && (
          <div style={{ height: "100%", overflowY: "auto" }}>
            <div className="glass-card" style={{ maxWidth: 760 }}>
              <div style={{ fontSize: 15, fontWeight: 600, color: "var(--color-text-primary)" }}>
                SMTP accounts
              </div>
              <p style={{ fontSize: 12.5, color: "var(--color-text-tertiary)", marginTop: 6, lineHeight: 1.6 }}>
                Add the mailbox you send from. Server settings fill in automatically for Gmail, Outlook,
                Yahoo and Zoho — open Advanced for any other provider. Gmail needs an{" "}
                <strong>App Password</strong> (Google Account → Security → App passwords), not your normal
                password. Click an account to send from it.
              </p>
              <AccountsManager
                accounts={accounts}
                activeAccountId={accountId}
                onAccountsChanged={loadAccounts}
                onSelectAccount={selectAccount}
              />
            </div>
          </div>
        )}
      </div>
    </motion.div>
  );
}

/* ==========================================================================
   Lists tab — saved searches on the left, the selected list's leads right
   ========================================================================== */
function ListsTab({ accounts, accountId, hasSender, onOpenSmtp, onNewSearch }) {
  const [lists, setLists] = useState(null); // null = loading
  const [listsError, setListsError] = useState("");
  const [selectedId, setSelectedId] = useState(null);

  const [leads, setLeads] = useState([]);
  const [leadsLoading, setLeadsLoading] = useState(false);
  const [query, setQuery] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [sendFilter, setSendFilter] = useState("all");
  const [checked, setChecked] = useState(() => new Set());
  const columns = useLeadColumns();

  const confirm = useConfirm();
  const [bulk, setBulk] = useState(null); // { filter, title } while the modal is open
  const [single, setSingle] = useState(null); // lead being sent individually
  const [toast, setToast] = useState(null);

  const loadLists = useCallback(async () => {
    try {
      const data = await getSendMailLists();
      setLists(data);
      setListsError("");
      setSelectedId((cur) => (data.some((l) => l.id === cur) ? cur : data[0]?.id ?? null));
    } catch (err) {
      setLists([]);
      setListsError(errorText(err));
    }
  }, []);

  const loadLeads = useCallback(async (runId) => {
    if (!runId) return;
    setLeadsLoading(true);
    try {
      // The shared Status column reads email_status, as on the Leads screen.
      const rows = await getSendMailListLeads(runId);
      setLeads(rows.map((l) => ({ ...l, email_status: l.email_status ?? l.status })));
    } catch (err) {
      setLeads([]);
      setToast({ ok: false, text: errorText(err) });
    }
    setLeadsLoading(false);
  }, []);

  useEffect(() => {
    loadLists();
  }, [loadLists]);

  useEffect(() => {
    setChecked(new Set());
    setQuery("");
    loadLeads(selectedId);
  }, [selectedId, loadLeads]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 5000);
    return () => clearTimeout(t);
  }, [toast]);

  const refresh = useCallback(() => {
    loadLists();
    loadLeads(selectedId);
  }, [loadLists, loadLeads, selectedId]);

  const [deletingId, setDeletingId] = useState(null);
  const deleteList = async (l) => {
    const confirmed = await confirm({
      title: `Delete "${listTitle(l)}"?`,
      message:
        `This deletes the search and all ${l.leads} leads it found, with their drafts` +
        `${l.contacted ? " and email history" : ""}. This can't be undone.`,
      details: [
        { value: l.leads, label: "leads" },
        { value: l.with_email, label: "with email" },
        { value: l.contacted, label: "emailed" },
      ],
      confirmLabel: "Delete search",
      tone: "danger",
    });
    if (!confirmed) return;
    setDeletingId(l.id);
    try {
      const { deleted_leads } = await deleteSendMailList(l.id);
      setToast({ ok: true, text: `Deleted ${listTitle(l)} and ${deleted_leads} leads` });
      await loadLists(); // re-selects another list if this one was open
    } catch (err) {
      if (err?.response?.status === 404) {
        // Already gone (deleted elsewhere) — just drop the stale card.
        setToast({ ok: true, text: `${listTitle(l)} was already deleted` });
        await loadLists();
      } else {
        setToast({ ok: false, text: errorText(err) });
      }
    }
    setDeletingId(null);
  };

  const [downloadingId, setDownloadingId] = useState(null);
  const downloadCsv = async (l) => {
    setDownloadingId(l.id);
    try {
      const { filename } = await exportLeadsCsv({ pipelineRunId: l.id, columns: columns.ids });
      setToast({ ok: true, text: `Exported ${filename}` });
    } catch (err) {
      setToast({ ok: false, text: errorText(err) });
    }
    setDownloadingId(null);
  };

  const list = lists?.find((l) => l.id === selectedId) || null;

  // Leads the "without email" checkbox lets through; the send filter counts
  // are taken from these so they match what each option would show.
  const listedLeads = useMemo(() => leads.filter((l) => showAll || l.valid_email), [leads, showAll]);

  const sendCounts = useMemo(() => {
    const counts = { all: listedLeads.length, not_sent: 0, sent: 0, failed: 0 };
    listedLeads.forEach((l) => (counts[l.send_state] += 1));
    return counts;
  }, [listedLeads]);

  const visibleLeads = useMemo(() => {
    const q = query.trim().toLowerCase();
    return listedLeads.filter((l) => {
      if (sendFilter !== "all" && l.send_state !== sendFilter) return false;
      if (!q) return true;
      return [l.business_name, l.email, l.phone, l.name, l.draft_subject].some((v) => v?.toLowerCase().includes(q));
    });
  }, [listedLeads, query, sendFilter]);

  const emptyText = query
    ? "No leads match your search."
    : sendFilter !== "all"
      ? `No ${SEND_FILTERS.find((f) => f.id === sendFilter).label.toLowerCase()} leads in this list.`
      : "No leads with an email address in this list.";

  const visibleSendable = visibleLeads.filter(isBulkSendable);
  const allVisibleChecked = visibleSendable.length > 0 && visibleSendable.every((l) => checked.has(l.id));

  const toggleOne = (id) =>
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const toggleAllVisible = () =>
    setChecked((prev) => {
      const next = new Set(prev);
      visibleSendable.forEach((l) => (allVisibleChecked ? next.delete(l.id) : next.add(l.id)));
      return next;
    });

  if (lists === null) {
    return <CenterNote icon={<Loader2 size={16} className="animate-pulse-glow" />} text="Loading your lists…" />;
  }

  if (lists.length === 0) {
    return (
      <div className="glass-card" style={{ maxWidth: 520, margin: "40px auto", textAlign: "center", padding: 32 }}>
        <MapPin size={28} color="var(--color-brand-500)" />
        <div style={{ fontSize: 15, fontWeight: 600, color: "var(--color-text-primary)", marginTop: 12 }}>
          No lists yet
        </div>
        <p style={{ fontSize: 13, color: "var(--color-text-tertiary)", margin: "6px 0 18px" }}>
          {listsError || "Every search you run in New Pipeline is saved here as a list you can email."}
        </p>
        <button className="btn btn-primary" onClick={onNewSearch}>
          <MapPin size={14} />
          Start a search
        </button>
      </div>
    );
  }

  return (
    <div style={{ height: "100%", display: "flex", flexDirection: "column", gap: 12 }}>
      {!hasSender && (
        <div
          className="glass-card"
          style={{
            padding: "12px 16px",
            display: "flex",
            alignItems: "center",
            gap: 12,
            borderColor: "rgba(245, 158, 11, 0.35)",
            background: "rgba(245, 158, 11, 0.08)",
          }}
        >
          <AlertTriangle size={16} color="var(--color-accent-amber)" />
          <div style={{ flex: 1, fontSize: 13, color: "var(--color-text-secondary)" }}>
            No SMTP account is set up yet, so nothing can be sent.
          </div>
          <button className="btn btn-secondary" onClick={onOpenSmtp}>
            <Server size={14} />
            Open SMTP Settings
          </button>
        </div>
      )}

      <div style={{ flex: 1, minHeight: 0, display: "flex", gap: 16 }}>
        {/* Saved searches */}
        <div style={{ width: 290, flexShrink: 0, display: "flex", flexDirection: "column", gap: 8, overflowY: "auto" }}>
          <div style={{ fontSize: 11, fontWeight: 600, letterSpacing: 0.5, textTransform: "uppercase", color: "var(--color-text-tertiary)" }}>
            Saved searches · {lists.length}
          </div>
          {lists.map((l) => (
            <ListCard
              key={l.id}
              list={l}
              active={l.id === selectedId}
              onClick={() => setSelectedId(l.id)}
              onDownload={() => downloadCsv(l)}
              downloading={downloadingId === l.id}
              onDelete={() => deleteList(l)}
              deleting={deletingId === l.id}
            />
          ))}
        </div>

        {/* Selected list */}
        {list && (
          <div className="glass-card" style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", padding: 0, overflow: "hidden" }}>
            <div style={{ padding: "18px 20px 14px", borderBottom: "1px solid var(--color-surface-300)" }}>
              <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 16, flexWrap: "wrap" }}>
                <div>
                  <div style={{ fontSize: 17, fontWeight: 700, color: "var(--color-text-primary)" }} title={list.location}>
                    {listTitle(list)}
                  </div>
                  <div style={{ fontSize: 12, color: "var(--color-text-tertiary)", marginTop: 2 }}>
                    Searched {formatDate(list.started_at, true)} · {list.status}
                  </div>
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  {checked.size > 0 && (
                    <button
                      className="btn btn-secondary"
                      disabled={!hasSender}
                      style={hasSender ? undefined : { opacity: 0.5, cursor: "not-allowed" }}
                      onClick={() =>
                        setBulk({ filter: { lead_ids: [...checked] }, title: `${checked.size} selected · ${listTitle(list)}` })
                      }
                    >
                      <Send size={14} />
                      Send selected ({checked.size})
                    </button>
                  )}
                  <button
                    className="btn btn-primary"
                    disabled={!hasSender || list.ready === 0}
                    style={!hasSender || list.ready === 0 ? { opacity: 0.5, cursor: "not-allowed" } : undefined}
                    onClick={() => setBulk({ filter: { pipeline_run_id: list.id }, title: listTitle(list) })}
                  >
                    <Send size={14} />
                    Send to all ({list.ready})
                  </button>
                </div>
              </div>

              {/* Counts + search + filter on one row (wraps on narrow windows). */}
              <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 14, flexWrap: "wrap" }}>
                <StatChip label="Leads" value={list.leads} />
                <StatChip label="With email" value={list.with_email} />
                <StatChip label="Ready to send" value={list.ready} tone="brand" />
                <StatChip label="Contacted" value={list.contacted} tone="green" />
                <div style={{ position: "relative", flex: "1 1 220px", maxWidth: 340, marginLeft: 4 }}>
                  <Search size={14} color="var(--color-text-tertiary)" style={{ position: "absolute", left: 10, top: "50%", transform: "translateY(-50%)" }} />
                  <input
                    className="input"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="Search this list…"
                    style={{ paddingLeft: 32 }}
                  />
                </div>
                <select
                  className="select"
                  style={{ width: 150 }}
                  value={sendFilter}
                  onChange={(e) => setSendFilter(e.target.value)}
                  aria-label="Mail sent"
                  title="Filter by whether the email was sent"
                >
                  {SEND_FILTERS.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.id === "all" ? "All mail" : f.label} ({sendCounts[f.id]})
                    </option>
                  ))}
                </select>
                <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--color-text-secondary)", cursor: "pointer", whiteSpace: "nowrap" }}>
                  <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />
                  Show leads without email
                </label>
                <div style={{ marginLeft: "auto" }}>
                  <ColumnsMenu columns={columns} />
                </div>
              </div>
            </div>

            <div style={{ flex: 1, overflow: "auto" }}>
              {leadsLoading ? (
                <CenterNote icon={<Loader2 size={16} className="animate-pulse-glow" />} text="Loading leads…" />
              ) : visibleLeads.length === 0 ? (
                <CenterNote text={emptyText} />
              ) : (
                <table className="data-table">
                  <thead>
                    <tr>
                      <th style={{ width: 44 }}>
                        <input
                          type="checkbox"
                          aria-label="Select all sendable leads"
                          checked={allVisibleChecked}
                          disabled={visibleSendable.length === 0}
                          onChange={toggleAllVisible}
                        />
                      </th>
                      {columns.shown.map((c) => (
                        <th key={c.id}>{c.label}</th>
                      ))}
                      <th className="cell-sticky-end" style={{ width: 96 }} />
                    </tr>
                  </thead>
                  <tbody>
                    {visibleLeads.map((lead) => (
                      <LeadRow
                        key={lead.id}
                        lead={lead}
                        columns={columns.shown}
                        checked={checked.has(lead.id)}
                        onToggle={() => toggleOne(lead.id)}
                        canSend={hasSender}
                        onSend={() => setSingle(lead)}
                      />
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        )}
      </div>

      {bulk && (
        <BulkSendModal
          open
          filter={bulk.filter}
          title={bulk.title}
          accountId={accountId}
          onClose={() => {
            setBulk(null);
            setChecked(new Set());
            refresh();
          }}
          onJobComplete={refresh}
        />
      )}

      {single && (
        <SingleSendDialog
          lead={single}
          accounts={accounts}
          defaultAccountId={accountId}
          onClose={() => setSingle(null)}
          onSent={(to) => {
            setSingle(null);
            setToast({ ok: true, text: `Sent to ${to}` });
            refresh();
          }}
          onFailed={refresh}
        />
      )}

      {toast && (
        <div
          role="status"
          style={{
            position: "fixed",
            right: 24,
            bottom: 24,
            zIndex: 1100,
            display: "flex",
            alignItems: "center",
            gap: 8,
            padding: "10px 14px",
            borderRadius: "var(--radius-md)",
            background: "var(--color-surface-150)",
            border: `1px solid ${toast.ok ? "rgba(16, 185, 129, 0.4)" : "rgba(239, 68, 68, 0.4)"}`,
            boxShadow: "var(--shadow-lg)",
            fontSize: 13,
            color: "var(--color-text-primary)",
          }}
        >
          {toast.ok ? <CheckCircle2 size={16} color="var(--color-accent-green)" /> : <AlertTriangle size={16} color="var(--color-accent-red)" />}
          {toast.text}
        </div>
      )}
    </div>
  );
}

function ListCard({ list, active, onClick, onDownload, downloading, onDelete, deleting }) {
  // The action buttons sit beside (not inside) the card button — nested
  // buttons are invalid HTML and would also select the list on click.
  const running = list.status === "running";
  const name = `${capitalize(list.business_type)} · ${shortPlace(list.location)}`;
  return (
    <div style={{ position: "relative" }}>
      <button
        onClick={onClick}
        title={list.location}
        style={{
          width: "100%",
          textAlign: "left",
          padding: "12px 84px 12px 14px",
          borderRadius: "var(--radius-lg)",
          border: `1px solid ${active ? "var(--color-brand-500)" : "var(--color-surface-300)"}`,
          background: active ? "var(--color-surface-200)" : "var(--color-surface-150)",
          boxShadow: active ? "var(--shadow-glow)" : "none",
          cursor: "pointer",
          fontFamily: "var(--font-sans)",
          transition: "border-color 0.15s ease, background 0.15s ease",
        }}
      >
        <div style={{ fontSize: 13.5, fontWeight: 600, color: "var(--color-text-primary)" }}>{capitalize(list.business_type)}</div>
        <div style={{ display: "flex", alignItems: "center", gap: 4, fontSize: 12, color: "var(--color-text-tertiary)", marginTop: 2, minWidth: 0 }}>
          <MapPin size={11} style={{ flexShrink: 0 }} />
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {shortPlace(list.location)} ·{" "}
            {new Date(list.started_at).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })}
          </span>
        </div>
        <div style={{ display: "flex", gap: 12, marginTop: 10, fontSize: 11.5, color: "var(--color-text-secondary)" }}>
          <span>
            <strong style={{ color: "var(--color-brand-300)" }}>{list.ready}</strong> ready
          </span>
          <span>
            <strong style={{ color: "var(--color-text-primary)" }}>{list.leads}</strong> leads
          </span>
          <span>
            <strong style={{ color: "var(--color-accent-green)" }}>{list.contacted}</strong> sent
          </span>
        </div>
      </button>
      <div style={{ position: "absolute", top: 10, right: 10, display: "flex", gap: 6 }}>
        <button
          className="icon-btn"
          onClick={onDownload}
          disabled={downloading}
          title="Download this list as CSV"
          aria-label={`Download ${name} as CSV`}
        >
          {downloading ? <Loader2 size={14} className="animate-pulse-glow" /> : <Download size={14} />}
        </button>
        <button
          className="icon-btn is-danger"
          onClick={onDelete}
          disabled={deleting || running}
          title={running ? "Still running. Cancel it before deleting" : "Delete this search and its leads"}
          aria-label={`Delete ${name}`}
        >
          {deleting ? <Loader2 size={14} className="animate-pulse-glow" /> : <Trash2 size={14} />}
        </button>
      </div>
    </div>
  );
}

function StatChip({ label, value, tone }) {
  const color =
    tone === "brand" ? "var(--color-brand-300)" : tone === "green" ? "var(--color-accent-green)" : "var(--color-text-primary)";
  return (
    <div
      style={{
        display: "flex",
        alignItems: "baseline",
        gap: 6,
        padding: "6px 12px",
        borderRadius: 99,
        background: "var(--color-surface-200)",
        border: "1px solid var(--color-surface-300)",
        fontSize: 12,
        color: "var(--color-text-tertiary)",
      }}
    >
      <strong style={{ fontSize: 13, color }}>{value}</strong>
      {label}
    </div>
  );
}

function LeadRow({ lead, columns, checked, onToggle, canSend, onSend }) {
  const sendable = isBulkSendable(lead);

  return (
    <tr className={ROW_CLASS[lead.send_state]} style={{ cursor: "default" }}>
      <td>
        <input type="checkbox" aria-label={`Select ${lead.business_name}`} checked={checked} disabled={!sendable} onChange={onToggle} />
      </td>
      {columns.map((c) => (
        <td key={c.id} style={{ paddingTop: 10, paddingBottom: 10 }}>
          {c.render(lead)}
        </td>
      ))}
      <td className="cell-sticky-end" style={{ textAlign: "right" }}>
        <button
          className="btn btn-ghost"
          style={{ padding: "5px 10px", fontSize: 12, ...(!canSend || !lead.valid_email || lead.suppressed ? { opacity: 0.4, cursor: "not-allowed" } : null) }}
          disabled={!canSend || !lead.valid_email || lead.suppressed}
          onClick={onSend}
          title={lead.valid_email ? "Review and send this email" : "No valid email address"}
        >
          <Send size={12} />
          Send
        </button>
      </td>
    </tr>
  );
}

function CenterNote({ icon, text }) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        gap: 8,
        padding: 40,
        fontSize: 13,
        color: "var(--color-text-tertiary)",
      }}
    >
      {icon}
      {text}
    </div>
  );
}

/* ==========================================================================
   Single send — review / edit the lead's draft, then send it now
   ========================================================================== */
function SingleSendDialog({ lead, accounts, defaultAccountId, onClose, onSent, onFailed }) {
  const [accountId, setAccountId] = useState(defaultAccountId);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [loading, setLoading] = useState(Boolean(lead.draft_id));
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");

  // Message source: 0 = the lead's draft (or a blank message), else a template.
  const [templates, setTemplates] = useState([]);
  const [source, setSource] = useState(0);
  const [draft, setDraft] = useState({ subject: "", body: "" });

  useEffect(() => {
    listMessageTemplates()
      .then((data) => setTemplates(data.templates || []))
      .catch(() => setTemplates([]));
  }, []);

  // Prefill from the lead's latest draft (if it has one).
  useEffect(() => {
    if (!lead.draft_id) return;
    let cancelled = false;
    getLeadDetail(lead.id)
      .then((data) => {
        if (cancelled) return;
        const row = (data.emails || []).find((e) => e.id === lead.draft_id);
        if (row) {
          const loaded = { subject: row.subject || "", body: row.body || "" };
          setDraft(loaded);
          setSubject(loaded.subject);
          setBody(loaded.body);
        }
      })
      .catch((err) => !cancelled && setError(errorText(err)))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [lead.id, lead.draft_id]);

  const chooseSource = async (id) => {
    setSource(id);
    setError("");
    const template = templates.find((t) => t.id === id);
    if (!template) {
      setSubject(draft.subject);
      setBody(draft.body);
      return;
    }
    setLoading(true);
    try {
      const filled = await renderMessageTemplate({ subject: template.subject, body: template.body, leadId: lead.id });
      setSubject(filled.subject);
      setBody(filled.body);
    } catch (err) {
      setError(errorText(err));
    }
    setLoading(false);
  };

  const send = async () => {
    setSending(true);
    setError("");
    try {
      const res = await sendOneLeadEmail({
        leadId: lead.id,
        emailId: lead.draft_id || null,
        subject,
        body,
        accountId,
      });
      onSent(res.to);
    } catch (err) {
      setError(errorText(err));
      setSending(false);
      onFailed(); // a failed send is recorded — its row turns red behind the dialog
    }
  };

  const canSubmit = !loading && !sending && subject.trim() && bodyText(body).trim();
  const fieldLabel = { fontSize: 11, fontWeight: 600, letterSpacing: 0.5, textTransform: "uppercase", color: "var(--color-text-tertiary)", marginBottom: 6 };

  return (
    <div
      onMouseDown={onClose}
      style={{ position: "fixed", inset: 0, zIndex: 1000, background: "rgba(0, 0, 0, 0.55)", backdropFilter: "blur(4px)", display: "grid", placeItems: "center", padding: 24 }}
    >
      <motion.div
        initial={{ opacity: 0, y: 12, scale: 0.97 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ duration: 0.18 }}
        onMouseDown={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={`Send email to ${lead.business_name}`}
        style={{
          width: "min(680px, 100%)",
          maxHeight: "calc(100vh - 48px)",
          display: "flex",
          flexDirection: "column",
          background: "var(--color-surface-150)",
          border: "1px solid var(--color-surface-300)",
          borderRadius: "var(--radius-xl)",
          boxShadow: "var(--shadow-lg)",
          overflow: "hidden",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "16px 20px", borderBottom: "1px solid var(--color-surface-300)" }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 15, fontWeight: 600, color: "var(--color-text-primary)" }}>Send email</div>
            <div style={{ fontSize: 12, color: "var(--color-text-tertiary)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {lead.business_name}
            </div>
          </div>
          <button className="btn btn-ghost" style={{ padding: 6 }} onClick={onClose} aria-label="Close">
            <X size={16} />
          </button>
        </div>

        <div style={{ padding: 20, display: "flex", flexDirection: "column", gap: 14, overflowY: "auto" }}>
          {CONTACTED.has(lead.status) && (
            <div style={{ fontSize: 12, color: "var(--color-accent-amber)", display: "flex", alignItems: "center", gap: 6 }}>
              <AlertTriangle size={13} />
              Already emailed{lead.sent_at ? ` on ${formatDate(lead.sent_at)}` : ""} — this sends another message.
            </div>
          )}
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <div>
              <div style={fieldLabel}>To</div>
              <input className="input" value={lead.email || ""} readOnly />
            </div>
            <div>
              <div style={fieldLabel}>From</div>
              <select className="select" value={accountId} onChange={(e) => setAccountId(Number(e.target.value))}>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id} disabled={!a.configured}>
                    {accountLabel(a)}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <div style={fieldLabel}>Message</div>
            <select className="select" value={source} disabled={loading} onChange={(e) => chooseSource(Number(e.target.value))}>
              <option value={0}>{lead.draft_id ? "This lead's draft" : "Blank message"}</option>
              {templates.map((t) => (
                <option key={t.id} value={t.id}>
                  Template: {t.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <div style={fieldLabel}>Subject</div>
            <input className="input" value={subject} onChange={(e) => setSubject(e.target.value)} disabled={loading} placeholder={loading ? "Loading draft…" : "Subject"} />
          </div>
          <div>
            <div style={fieldLabel}>Message</div>
            {/* Rich templates keep their formatting (and send it); plain AI
                drafts stay plain text. */}
            {looksLikeHtml(body) ? (
              <RichTextEditor value={body} onChange={setBody} disabled={loading} minHeight={260} />
            ) : (
              <textarea
                className="input"
                value={body}
                onChange={(e) => setBody(e.target.value)}
                disabled={loading}
                rows={14}
                placeholder={loading ? "Loading draft…" : "Write your message…"}
                style={{ resize: "vertical", lineHeight: 1.55 }}
              />
            )}
          </div>
          {error && (
            <div style={{ fontSize: 12.5, color: "var(--color-accent-red)", display: "flex", alignItems: "center", gap: 6 }}>
              <AlertTriangle size={13} />
              {error}
            </div>
          )}
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, padding: "14px 20px", borderTop: "1px solid var(--color-surface-300)" }}>
          <button className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            onClick={send}
            disabled={!canSubmit}
            style={canSubmit ? undefined : { opacity: 0.5, cursor: "not-allowed" }}
          >
            {sending ? <Loader2 size={14} className="animate-pulse-glow" /> : <Send size={14} />}
            {sending ? "Sending…" : "Send now"}
          </button>
        </div>
      </motion.div>
    </div>
  );
}
