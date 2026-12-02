/**
 * EluInstnt — Lead Detail Screen
 * Shows full details: scrape data, website analysis, email drafts, send history.
 */

import { useState, useEffect } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  ArrowLeft,
  RefreshCw,
  Trash2,
  Mail,
  Phone,
  Globe,
  MapPin,
  Briefcase,
  Brain,
  MessageCircle,
  FileText,
  Send,
  CheckCircle2,
  TrendingUp,
  Target,
} from "lucide-react";
import {
  getLeadDetail,
  deleteLead,
  listMailerAccounts,
  generateCoverLetter,
  sendLeadApplication,
  stopLeadSequence,
  refreshLeadSignals,
  refreshLeadStrategy,
  sendEmailReply,
} from "../api/client.js";

export default function LeadDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [activeTab, setActiveTab] = useState("overview");

  const [whatsappLoading, setWhatsappLoading] = useState(false);

  const handleWhatsApp = async () => {
    if (!lead.phone && !lead.whatsapp) return;
    setWhatsappLoading(true);
    try {
      const response = await fetch(`/api/leads/${lead.id}/generate-whatsapp`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      const data = await response.json();
      if (data.ok && data.wa_url) {
        // Open in default browser → hands off to WhatsApp Desktop / Web
        window.open(data.wa_url, "_blank", "noopener,noreferrer");
      } else {
        alert(data.error || "Could not generate WhatsApp message.");
      }
    } catch (err) {
      alert(`Error: ${err.message}`);
    }
    setWhatsappLoading(false);
  };

  const reload = async (showSpinner = true) => {
    if (showSpinner) setLoading(true);
    try {
      const result = await getLeadDetail(id);
      setData(result);
    } catch {
      /* ignore */
    }
    if (showSpinner) setLoading(false);
  };

  useEffect(() => {
    reload(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  const handleDelete = async () => {
    if (!confirm("Delete this lead and all associated data?")) return;
    try {
      await deleteLead(id);
      navigate("/leads");
    } catch {
      /* ignore */
    }
  };

  if (loading)
    return (
      <div style={{ padding: 40, color: "var(--color-text-muted)" }}>
        Loading...
      </div>
    );
  if (!data?.lead)
    return (
      <div style={{ padding: 40, color: "var(--color-text-muted)" }}>
        Lead not found
      </div>
    );

  const { lead, analysis, emails, sequence } = data;

  const handleStopSequence = async () => {
    if (!confirm("Stop sending follow-ups to this lead?")) return;
    try {
      await stopLeadSequence(id);
      await reload(false);
    } catch {
      /* ignore */
    }
  };
  const tabs = [
    { id: "overview", label: "Overview" },
    { id: "analysis", label: "Analysis", count: analysis ? 1 : 0 },
    { id: "emails", label: "Emails", count: emails?.length || 0 },
  ];

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      style={{
        height: "100%",
        display: "flex",
        flexDirection: "column",
        padding: "24px",
        gap: "20px",
      }}
    >
      {/* Header */}
      <div
        style={{
          display: "flex",
          alignItems: "flex-start",
          justifyContent: "space-between",
        }}
      >
        <div style={{ display: "flex", alignItems: "flex-start", gap: "12px" }}>
          <button
            className="btn btn-ghost"
            onClick={() => navigate("/leads")}
            style={{ padding: "6px", marginTop: "2px" }}
          >
            <ArrowLeft size={18} />
          </button>
          <div>
            <h1
              style={{
                fontSize: "22px",
                fontWeight: 700,
                color: "var(--color-text-primary)",
              }}
            >
              {lead.business_name}
            </h1>
            <p
              style={{
                fontSize: "13px",
                color: "var(--color-text-tertiary)",
                marginTop: "2px",
              }}
            >
              {lead.city}, {lead.country} · {lead.business_type}
            </p>
          </div>
        </div>

        <div style={{ display: "flex", gap: "8px" }}>
          {(lead.phone || lead.whatsapp) && (
            <button
              className="btn"
              onClick={handleWhatsApp}
              disabled={whatsappLoading}
              title={`Send WhatsApp message to ${lead.whatsapp || lead.phone}`}
              style={{
                background: "#25D366", // WhatsApp brand green
                color: "white",
                border: "none",
                padding: "6px 12px",
                fontWeight: 500,
                opacity: whatsappLoading ? 0.6 : 1,
              }}
            >
              <MessageCircle size={14} />
              {whatsappLoading ? "Generating…" : "Send WhatsApp"}
            </button>
          )}
          <button className="btn btn-ghost" title="Re-analyze">
            <RefreshCw size={14} /> Re-analyze
          </button>
          <button className="btn btn-danger" onClick={handleDelete}>
            <Trash2 size={14} /> Delete
          </button>
        </div>
      </div>

      {/* Job application (software / app-dev leads only) */}
      {lead.is_software_lead && (
        <JobApplicationPanel
          lead={lead}
          onSent={() =>
            setData((d) =>
              d
                ? {
                    ...d,
                    lead: {
                      ...d.lead,
                      application_sent_at: new Date().toISOString(),
                    },
                  }
                : d,
            )
          }
        />
      )}

      {/* Tabs */}
      <div
        style={{
          display: "flex",
          gap: "2px",
          borderBottom: "1px solid var(--color-surface-300)",
          paddingBottom: "0",
        }}
      >
        {tabs.map((tab) => (
          <button
            key={tab.id}
            onClick={() => setActiveTab(tab.id)}
            style={{
              padding: "8px 16px",
              fontSize: "13px",
              fontWeight: activeTab === tab.id ? 600 : 400,
              color:
                activeTab === tab.id
                  ? "var(--color-text-primary)"
                  : "var(--color-text-tertiary)",
              background: "none",
              border: "none",
              cursor: "pointer",
              borderBottom:
                activeTab === tab.id
                  ? "2px solid var(--color-brand-500)"
                  : "2px solid transparent",
              fontFamily: "var(--font-sans)",
              display: "flex",
              alignItems: "center",
              gap: "6px",
            }}
          >
            {tab.label}
            {tab.count !== undefined && (
              <span
                style={{
                  fontSize: "10px",
                  background: "var(--color-surface-300)",
                  padding: "1px 6px",
                  borderRadius: "99px",
                }}
              >
                {tab.count}
              </span>
            )}
          </button>
        ))}
      </div>

      {/* Tab Content */}
      <div style={{ flex: 1, overflow: "auto" }}>
        {activeTab === "overview" && (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 1fr",
              gap: "12px",
            }}
          >
            {[
              { icon: Globe, label: "Website", value: lead.website },
              { icon: Mail, label: "Email", value: lead.email },
              { icon: Phone, label: "Phone", value: lead.phone },
              { icon: MessageCircle, label: "WhatsApp", value: lead.whatsapp },
              { icon: MapPin, label: "Address", value: lead.address },
            ].map((item) => (
              <div
                key={item.label}
                className="glass-card"
                style={{
                  display: "flex",
                  alignItems: "flex-start",
                  gap: "10px",
                }}
              >
                <item.icon
                  size={16}
                  style={{
                    color: "var(--color-text-muted)",
                    marginTop: "2px",
                    flexShrink: 0,
                  }}
                />
                <div>
                  <div
                    style={{
                      fontSize: "11px",
                      color: "var(--color-text-muted)",
                      marginBottom: "2px",
                    }}
                  >
                    {item.label}
                  </div>
                  <div
                    style={{
                      fontSize: "13px",
                      color: "var(--color-text-primary)",
                      wordBreak: "break-all",
                    }}
                  >
                    {item.value || "—"}
                  </div>
                </div>
              </div>
            ))}
            <div style={{ gridColumn: "1 / -1" }}>
              <StrategyCard lead={lead} />
            </div>
            <div style={{ gridColumn: "1 / -1" }}>
              <SignalsCard lead={lead} />
            </div>
          </div>
        )}

        {activeTab === "analysis" &&
          (analysis ? (
            <div
              style={{ display: "flex", flexDirection: "column", gap: "16px" }}
            >
              {analysis.analyst_brief && (
                <div
                  className="glass-card"
                  style={{ borderLeft: "3px solid var(--color-brand-500)" }}
                >
                  <h3
                    style={{
                      fontSize: "14px",
                      fontWeight: 600,
                      color: "var(--color-brand-500)",
                      marginBottom: "12px",
                      display: "flex",
                      alignItems: "center",
                      gap: "6px",
                    }}
                  >
                    <Briefcase size={16} /> Analyst brief
                  </h3>
                  {[
                    ["executive_summary", "Executive"],
                    ["situation", "Situation"],
                    ["strengths", "Strengths"],
                    ["positioning_read", "Positioning"],
                    ["differentiation_clarity", "Differentiation"],
                    ["icp_signal", "ICP"],
                    ["trust_and_conversion", "Trust & conversion"],
                    ["key_gaps", "Gaps"],
                    ["next_best_action", "Next best action"],
                    ["risk_notes", "Risks"],
                    ["recommended_outreach_angle", "Outreach angle"],
                  ].map(([key, label]) => {
                    const v = analysis.analyst_brief[key];
                    if (!v) return null;
                    return (
                      <div key={key} style={{ marginBottom: "10px" }}>
                        <div
                          style={{
                            fontSize: "11px",
                            color: "var(--color-text-muted)",
                            textTransform: "uppercase",
                            letterSpacing: "0.3px",
                          }}
                        >
                          {label}
                        </div>
                        <div
                          style={{
                            fontSize: "13px",
                            color: "var(--color-text-primary)",
                            lineHeight: 1.55,
                            marginTop: "2px",
                          }}
                        >
                          {v}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
              <div className="glass-card">
                <h3
                  style={{
                    fontSize: "14px",
                    fontWeight: 600,
                    color: "var(--color-accent-red)",
                    marginBottom: "12px",
                    display: "flex",
                    alignItems: "center",
                    gap: "6px",
                  }}
                >
                  <Brain size={16} /> Problems Found
                </h3>
                {(analysis.problems || []).map((p, i) => (
                  <div
                    key={i}
                    style={{
                      marginBottom: "10px",
                      paddingLeft: "12px",
                      borderLeft: "2px solid var(--color-accent-red)",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        alignItems: "center",
                        gap: "6px",
                      }}
                    >
                      <span
                        style={{
                          fontWeight: 600,
                          fontSize: "13px",
                          color: "var(--color-text-primary)",
                        }}
                      >
                        {p.title}
                      </span>
                      {p.category && (
                        <span
                          className="badge"
                          style={{ fontSize: "10px", fontWeight: 500 }}
                        >
                          {p.category}
                        </span>
                      )}
                      {p.impact && (
                        <span
                          className="badge"
                          style={{
                            fontSize: "10px",
                            fontWeight: 500,
                            opacity: 0.9,
                          }}
                        >
                          impact: {p.impact}
                        </span>
                      )}
                      {p.severity != null && (
                        <span
                          className="badge"
                          style={{
                            fontSize: "10px",
                            fontWeight: 500,
                            opacity: 0.9,
                          }}
                        >
                          sev {p.severity}/5
                        </span>
                      )}
                    </div>
                    <div
                      style={{
                        fontSize: "12px",
                        color: "var(--color-text-secondary)",
                        marginTop: "2px",
                      }}
                    >
                      {p.description}
                    </div>
                    {p.evidence && (
                      <div
                        style={{
                          fontSize: "11px",
                          color: "var(--color-text-muted)",
                          marginTop: "4px",
                          fontStyle: "italic",
                        }}
                      >
                        Evidence: {p.evidence}
                      </div>
                    )}
                  </div>
                ))}
                {(!analysis.problems || analysis.problems.length === 0) && (
                  <div
                    style={{
                      color: "var(--color-text-muted)",
                      fontSize: "13px",
                    }}
                  >
                    No problems identified
                  </div>
                )}
              </div>
              <div className="glass-card">
                <h3
                  style={{
                    fontSize: "14px",
                    fontWeight: 600,
                    color: "var(--color-accent-green)",
                    marginBottom: "12px",
                    display: "flex",
                    alignItems: "center",
                    gap: "6px",
                  }}
                >
                  <Brain size={16} /> Opportunities
                </h3>
                {(analysis.opportunities || []).map((o, i) => (
                  <div
                    key={i}
                    style={{
                      marginBottom: "10px",
                      paddingLeft: "12px",
                      borderLeft: "2px solid var(--color-accent-green)",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        alignItems: "center",
                        gap: "6px",
                      }}
                    >
                      <span
                        style={{
                          fontWeight: 600,
                          fontSize: "13px",
                          color: "var(--color-text-primary)",
                        }}
                      >
                        {o.title}
                      </span>
                      {o.category && (
                        <span
                          className="badge"
                          style={{ fontSize: "10px", fontWeight: 500 }}
                        >
                          {o.category}
                        </span>
                      )}
                      {o.time_horizon && (
                        <span
                          className="badge"
                          style={{
                            fontSize: "10px",
                            fontWeight: 500,
                            opacity: 0.9,
                          }}
                        >
                          {o.time_horizon}
                        </span>
                      )}
                    </div>
                    <div
                      style={{
                        fontSize: "12px",
                        color: "var(--color-text-secondary)",
                        marginTop: "2px",
                      }}
                    >
                      {o.description}
                    </div>
                    {o.evidence && (
                      <div
                        style={{
                          fontSize: "11px",
                          color: "var(--color-text-muted)",
                          marginTop: "4px",
                          fontStyle: "italic",
                        }}
                      >
                        Grounding: {o.evidence}
                      </div>
                    )}
                  </div>
                ))}
                {(!analysis.opportunities ||
                  analysis.opportunities.length === 0) && (
                  <div
                    style={{
                      color: "var(--color-text-muted)",
                      fontSize: "13px",
                    }}
                  >
                    No opportunities identified
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div
              style={{
                padding: "40px",
                textAlign: "center",
                color: "var(--color-text-muted)",
              }}
            >
              No analysis yet. Run the analyzer on this lead.
            </div>
          ))}

        {activeTab === "emails" && (
          <SequencePanel sequence={sequence} onStop={handleStopSequence} />
        )}

        {activeTab === "emails" &&
          (emails && emails.length > 0 ? (
            <div
              style={{ display: "flex", flexDirection: "column", gap: "12px" }}
            >
              {emails.map((email) => (
                <div key={email.id} className="glass-card">
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      marginBottom: "8px",
                      gap: "8px",
                    }}
                  >
                    <span
                      style={{
                        fontWeight: 600,
                        fontSize: "14px",
                        color: "var(--color-text-primary)",
                        display: "flex",
                        alignItems: "center",
                        gap: "8px",
                      }}
                    >
                      {email.sequence_step > 1 && (
                        <span
                          style={{
                            fontSize: "10px",
                            fontWeight: 700,
                            textTransform: "uppercase",
                            letterSpacing: "0.04em",
                            padding: "2px 7px",
                            borderRadius: "999px",
                            background: "rgba(168, 85, 247, 0.14)",
                            color: "var(--color-brand-500, #a855f7)",
                          }}
                        >
                          Follow-up {email.sequence_step - 1}
                        </span>
                      )}
                      {email.subject}
                    </span>
                    <span className={`badge badge-${email.status}`}>
                      {email.status}
                    </span>
                  </div>
                  <div
                    style={{
                      fontSize: "13px",
                      color: "var(--color-text-secondary)",
                      lineHeight: "1.6",
                      whiteSpace: "pre-wrap",
                    }}
                  >
                    {email.body}
                  </div>
                  {email.sent_at && (
                    <div
                      style={{
                        fontSize: "11px",
                        color: "var(--color-text-muted)",
                        marginTop: "8px",
                      }}
                    >
                      Sent: {new Date(email.sent_at).toLocaleString()}
                    </div>
                  )}
                  <ReplyPanel email={email} onSent={() => reload(false)} />
                </div>
              ))}
            </div>
          ) : (
            <div
              style={{
                padding: "40px",
                textAlign: "center",
                color: "var(--color-text-muted)",
              }}
            >
              No emails drafted yet.
            </div>
          ))}
      </div>
    </motion.div>
  );
}

/**
 * Shows a lead's inbound reply (with classified sentiment) and, when the AI
 * pre-drafted a response, an editable box to review + send it in one click.
 */
function ReplyPanel({ email, onSent }) {
  const hasReply = !!(email.reply_body || email.suggested_reply);
  const [text, setText] = useState(email.suggested_reply || "");
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");

  if (!hasReply) return null;

  const sentimentColor =
    email.reply_sentiment === "positive"
      ? "#22c55e"
      : email.reply_sentiment === "negative"
        ? "#ef4444"
        : "var(--color-text-muted)";

  const handleSend = async () => {
    if (!text.trim()) return;
    setSending(true);
    setError("");
    try {
      const res = await sendEmailReply(email.id, text.trim());
      if (res && res.ok) {
        setSent(true);
        onSent && onSent();
      } else {
        setError((res && res.error) || "Send failed.");
      }
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || "Send failed.");
    }
    setSending(false);
  };

  return (
    <div
      style={{
        marginTop: "12px",
        paddingTop: "12px",
        borderTop: "1px solid var(--color-border, rgba(255,255,255,0.08))",
        display: "flex",
        flexDirection: "column",
        gap: "8px",
      }}
    >
      {email.reply_body && (
        <div>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: "8px",
              fontSize: "11px",
              fontWeight: 700,
              textTransform: "uppercase",
              letterSpacing: "0.04em",
              color: "var(--color-text-muted)",
              marginBottom: "4px",
            }}
          >
            <MessageCircle size={12} />
            Their reply
            {email.reply_sentiment && (
              <span style={{ color: sentimentColor, fontWeight: 700 }}>
                · {email.reply_sentiment}
                {email.reply_intent ? ` (${email.reply_intent})` : ""}
              </span>
            )}
          </div>
          <div
            style={{
              fontSize: "13px",
              color: "var(--color-text-secondary)",
              lineHeight: "1.6",
              whiteSpace: "pre-wrap",
              background: "rgba(255,255,255,0.03)",
              borderRadius: "8px",
              padding: "10px",
            }}
          >
            {email.reply_body}
          </div>
        </div>
      )}

      {email.suggested_reply && !sent && (
        <div>
          <div
            style={{
              fontSize: "11px",
              fontWeight: 700,
              textTransform: "uppercase",
              letterSpacing: "0.04em",
              color: "var(--color-brand-500, #a855f7)",
              marginBottom: "4px",
            }}
          >
            Suggested reply (edit before sending)
          </div>
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={5}
            style={{
              width: "100%",
              fontSize: "13px",
              lineHeight: "1.6",
              padding: "10px",
              borderRadius: "8px",
              border: "1px solid var(--color-border, rgba(255,255,255,0.12))",
              background: "var(--color-bg-input, rgba(255,255,255,0.04))",
              color: "var(--color-text-primary)",
              resize: "vertical",
            }}
          />
          {error && (
            <div style={{ color: "#ef4444", fontSize: "12px", marginTop: "6px" }}>
              {error}
            </div>
          )}
          <button
            className="btn btn-primary"
            onClick={handleSend}
            disabled={sending || !text.trim()}
            style={{ marginTop: "8px", display: "inline-flex", alignItems: "center", gap: "6px" }}
          >
            <Send size={14} />
            {sending ? "Sending…" : "Send reply"}
          </button>
        </div>
      )}

      {sent && (
        <div style={{ color: "#22c55e", fontSize: "13px", display: "flex", alignItems: "center", gap: "6px" }}>
          <CheckCircle2 size={14} /> Reply sent.
        </div>
      )}
    </div>
  );
}

// Strategy card (overview tab) — "what email this lead needs". Shows the
// outreach type/angle/hook the strategist decided and the writer renders.
// "Re-decide" reruns it; "Deep web research" reruns with live internet
// research (Claude Code). This is the visible face of the detect-then-write
// feature.
const STRATEGY_TYPE_LABELS = {
  trigger: "Trigger / timing",
  job_application: "Job application",
  pas: "Problem → solution",
  bab: "Before-after-bridge",
  audit_teardown: "Audit / teardown",
  competitor_comparison: "Competitor switch",
  social_proof: "Social proof",
  value_first: "Value-first",
  partnership_referral: "Partnership",
  question_led: "Question-led",
  aida: "Standard (AIDA)",
  nine_word: "9-word re-engage",
};

function StrategyCard({ lead }) {
  const [strategy, setStrategy] = useState(lead.outreach_strategy || {});
  const [busy, setBusy] = useState(false);

  const rerun = async (deep) => {
    setBusy(true);
    try {
      const r = await refreshLeadStrategy(lead.id, deep);
      setStrategy(r.outreach_strategy || {});
    } catch {
      /* handled by axios interceptor */
    }
    setBusy(false);
  };

  const et = strategy?.email_type;
  const conf = strategy?.confidence;
  const pct = conf != null ? Math.round(conf * 100) : null;
  const generic = strategy?.fallback_to_generic || (conf != null && conf < 0.4);

  return (
    <div className="glass-card" style={{ borderLeft: "3px solid #6d28d9" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          marginBottom: et ? 12 : 0,
          flexWrap: "wrap",
        }}
      >
        <h3
          style={{
            fontSize: 14,
            fontWeight: 600,
            color: "#6d28d9",
            display: "flex",
            alignItems: "center",
            gap: 6,
            margin: 0,
          }}
        >
          <Target size={16} /> What email this lead needs
          {et && (
            <span
              style={{
                fontSize: 11,
                fontWeight: 700,
                padding: "2px 8px",
                borderRadius: 999,
                background: generic ? "#f1f5f9" : "#f5f3ff",
                color: generic ? "#64748b" : "#6d28d9",
              }}
            >
              {STRATEGY_TYPE_LABELS[et] || et}
              {pct != null ? ` · ${pct}%` : ""}
            </span>
          )}
        </h3>
        <div style={{ display: "flex", gap: 6 }}>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => rerun(false)}
            disabled={busy}
            style={{ fontSize: 12 }}
            title="Re-decide the best email for this lead from gathered data"
          >
            <RefreshCw size={12} />
            {busy ? "Thinking…" : "Re-decide"}
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => rerun(true)}
            disabled={busy}
            style={{ fontSize: 12 }}
            title="Re-decide using live web research (needs Claude Code; slower)"
          >
            <Globe size={12} /> Deep research
          </button>
        </div>
      </div>

      {!et ? (
        <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>
          No strategy yet. It's decided automatically during the pipeline, or
          hit "Re-decide" to run it now.
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {generic && (
            <div style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
              No strong signal found — using a solid generic angle. Add a signal
              (Refresh signals) or run Deep research to sharpen it.
            </div>
          )}
          {strategy.hook && (
            <Row label="Hook" value={strategy.hook} strong />
          )}
          {strategy.angle && <Row label="Angle" value={strategy.angle} />}
          {strategy.offer && <Row label="Offer / CTA" value={strategy.offer} />}
          {strategy.proof && <Row label="Proof" value={strategy.proof} />}
          {strategy.tone && <Row label="Tone" value={strategy.tone} />}
          {strategy.rationale && (
            <div
              style={{
                fontSize: 11,
                color: "var(--color-text-muted)",
                fontStyle: "italic",
                marginTop: 2,
              }}
            >
              Why: {strategy.rationale}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function Row({ label, value, strong }) {
  return (
    <div style={{ fontSize: 13, color: "var(--color-text-primary)" }}>
      <span style={{ color: "#6d28d9", fontWeight: 600 }}>{label}:</span>{" "}
      <span style={{ fontWeight: strong ? 600 : 400 }}>{value}</span>
    </div>
  );
}

// Intent-signal card (overview tab). Shows the "why now" triggers detected
// for this lead — hiring, recent funding/news, tech stack — and lets the
// user re-detect on demand. The email writer opens on the strongest of
// these, so this card is also "what the outreach is built around".
function SignalsCard({ lead }) {
  const [signals, setSignals] = useState(lead.signals || {});
  const [score, setScore] = useState(lead.signal_score || 0);
  const [busy, setBusy] = useState(false);

  const refresh = async () => {
    setBusy(true);
    try {
      const r = await refreshLeadSignals(lead.id);
      setSignals(r.signals || {});
      setScore(r.signal_score || 0);
    } catch {
      /* handled by axios interceptor */
    }
    setBusy(false);
  };

  const hiring = signals?.hiring;
  const news = signals?.news || [];
  const tech = signals?.tech || [];
  const hasAny = score > 0 || (hiring && hiring.found) || news.length > 0 || tech.length > 0;

  return (
    <div className="glass-card" style={{ borderLeft: "3px solid #f59e0b" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          marginBottom: hasAny ? 12 : 0,
        }}
      >
        <h3
          style={{
            fontSize: 14,
            fontWeight: 600,
            color: "#b45309",
            display: "flex",
            alignItems: "center",
            gap: 6,
            margin: 0,
          }}
        >
          <TrendingUp size={16} /> Intent signals
          {score > 0 && (
            <span
              style={{
                fontSize: 11,
                fontWeight: 700,
                padding: "2px 8px",
                borderRadius: 999,
                background: "#fffbeb",
                color: "#b45309",
              }}
            >
              {score}/100
            </span>
          )}
        </h3>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={refresh}
          disabled={busy}
          style={{ fontSize: 12 }}
          title="Re-detect hiring / funding / tech signals for this lead"
        >
          <RefreshCw size={12} />
          {busy ? "Checking…" : "Refresh"}
        </button>
      </div>

      {!hasAny ? (
        <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>
          No fresh signal detected. The lead isn't visibly hiring and no recent
          news surfaced — the email falls back to the website-audit angle.
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {hiring && hiring.found && (
            <div style={{ fontSize: 13, color: "var(--color-text-primary)" }}>
              <strong style={{ color: "#047857" }}>Hiring</strong>
              {hiring.roles && hiring.roles.length > 0
                ? `: ${hiring.roles.join(", ")}`
                : " — actively recruiting"}
              {hiring.url && (
                <>
                  {" "}
                  <a
                    href={hiring.url}
                    target="_blank"
                    rel="noreferrer"
                    style={{ color: "var(--color-accent-blue)", fontSize: 12 }}
                  >
                    careers page
                  </a>
                </>
              )}
            </div>
          )}
          {news.length > 0 && (
            <div style={{ fontSize: 13, color: "var(--color-text-primary)" }}>
              <strong style={{ color: "#1d4ed8" }}>Recent news</strong>
              <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
                {news.map((n, i) => (
                  <li key={i} style={{ fontSize: 12, marginBottom: 2 }}>
                    {n.url ? (
                      <a
                        href={n.url}
                        target="_blank"
                        rel="noreferrer"
                        style={{ color: "var(--color-text-secondary)" }}
                      >
                        {n.title}
                      </a>
                    ) : (
                      n.title
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {tech.length > 0 && (
            <div style={{ fontSize: 13, color: "var(--color-text-primary)" }}>
              <strong style={{ color: "#6d28d9" }}>Tech stack</strong>:{" "}
              <span style={{ color: "var(--color-text-secondary)", fontSize: 12 }}>
                {tech.join(", ")}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// Follow-up sequence status banner shown above the email thread. Renders
// nothing until the lead has been enrolled (i.e. its first email was sent).
function SequencePanel({ sequence, onStop }) {
  if (!sequence) return null;

  const STATUS_META = {
    active: { label: "Following up", color: "#a855f7", bg: "rgba(168,85,247,0.10)" },
    replied: { label: "Replied 🎉", color: "#22c55e", bg: "rgba(34,197,94,0.10)" },
    completed: { label: "Sequence finished", color: "#64748b", bg: "rgba(100,116,139,0.10)" },
    stopped: { label: "Stopped", color: "#ef4444", bg: "rgba(239,68,68,0.10)" },
  };
  const meta = STATUS_META[sequence.status] || STATUS_META.completed;
  const sent = sequence.current_step || 1;
  const total = sequence.max_steps || 1;
  const nextAt = sequence.next_run_at ? new Date(sequence.next_run_at) : null;

  return (
    <div
      className="glass-card"
      style={{
        marginBottom: "12px",
        borderLeft: `3px solid ${meta.color}`,
        background: meta.bg,
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "12px",
        flexWrap: "wrap",
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "3px" }}>
        <div
          style={{
            fontSize: "13px",
            fontWeight: 700,
            color: meta.color,
          }}
        >
          {meta.label}
        </div>
        <div style={{ fontSize: "12px", color: "var(--color-text-secondary)" }}>
          {sent} of {total} touches sent
          {sequence.status === "active" && nextAt && (
            <> · next on {nextAt.toLocaleDateString()} {nextAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</>
          )}
          {sequence.stop_reason === "max_reached" && <> · all touches used</>}
        </div>
      </div>
      {sequence.status === "active" && (
        <button className="btn btn-ghost" onClick={onStop} style={{ fontSize: "12px" }}>
          Stop follow-ups
        </button>
      )}
    </div>
  );
}

// ----- Job application panel (software / app-dev leads) --------------------
// Generate a tailored cover letter, review/edit it, then send it with the CV
// attached from a personal account. Only rendered for is_software_lead leads.
function JobApplicationPanel({ lead, onSent }) {
  const [accounts, setAccounts] = useState([]); // personal accounts with a CV
  const [accountId, setAccountId] = useState(0);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [generating, setGenerating] = useState(false);
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState(null);
  const [sentAt, setSentAt] = useState(lead.application_sent_at || null);

  useEffect(() => {
    let alive = true;
    listMailerAccounts()
      .then((data) => {
        if (!alive) return;
        const personal = (data.accounts || []).filter(
          (a) => a.is_personal && a.has_cv,
        );
        setAccounts(personal);
        if (personal.length) setAccountId(personal[0].id);
      })
      .catch(() => setAccounts([]));
    return () => {
      alive = false;
    };
  }, []);

  const account = accounts.find((a) => a.id === accountId);

  const generate = async () => {
    setGenerating(true);
    setResult(null);
    try {
      const letter = await generateCoverLetter(lead.id, accountId);
      setSubject(letter.subject || "");
      setBody(letter.body || "");
    } catch (err) {
      setResult({
        ok: false,
        error: err.response?.data?.detail || err.message,
      });
    }
    setGenerating(false);
  };

  const send = async () => {
    if (!subject.trim() || !body.trim()) {
      setResult({ ok: false, error: "Generate or write the letter first." });
      return;
    }
    setSending(true);
    setResult(null);
    try {
      const r = await sendLeadApplication(lead.id, {
        account_id: accountId,
        subject,
        body,
      });
      setResult(r);
      if (r.ok) {
        setSentAt(new Date().toISOString());
        onSent?.();
      }
    } catch (err) {
      setResult({
        ok: false,
        error: err.response?.data?.detail || err.message,
      });
    }
    setSending(false);
  };

  const inputStyle = {
    width: "100%",
    padding: "8px 10px",
    borderRadius: "var(--radius-sm)",
    border: "1px solid var(--color-surface-300)",
    background: "var(--color-surface-150)",
    color: "var(--color-text-primary)",
    fontSize: 13,
    fontFamily: "var(--font-sans)",
  };

  const noPersonal = accounts.length === 0;

  return (
    <div
      className="glass-card"
      style={{ padding: 16, display: "flex", flexDirection: "column", gap: 12 }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            fontSize: 14,
            fontWeight: 600,
            color: "var(--color-text-primary)",
          }}
        >
          <FileText size={16} />
          Job application (CV + cover letter)
        </div>
        {sentAt && (
          <span
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              fontSize: 12,
              color: "#22c55e",
            }}
          >
            <CheckCircle2 size={14} /> Applied{" "}
            {new Date(sentAt).toLocaleDateString()}
          </span>
        )}
      </div>

      {noPersonal ? (
        <div style={{ fontSize: 12, color: "var(--color-text-muted)" }}>
          Set up a <strong>personal account with a CV</strong> first: Mailer →
          Status → Email accounts (mark one "Personal" and upload your CV).
        </div>
      ) : (
        <>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 10,
              flexWrap: "wrap",
            }}
          >
            <span style={{ fontSize: 12, color: "var(--color-text-secondary)" }}>
              From
            </span>
            <select
              className="select"
              value={accountId}
              onChange={(e) => setAccountId(Number(e.target.value))}
              style={{ fontSize: 12, maxWidth: 240, padding: "4px 8px" }}
            >
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.label} · {a.email}
                </option>
              ))}
            </select>
            {account && (
              <span
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  fontSize: 12,
                  color: "var(--color-text-tertiary)",
                }}
              >
                <FileText size={12} /> {account.cv_filename}
              </span>
            )}
            <button
              type="button"
              className="btn btn-ghost"
              onClick={generate}
              disabled={generating || sending || !lead.email}
              style={{ fontSize: 12 }}
            >
              <RefreshCw size={12} />
              {generating ? "Generating…" : subject ? "Regenerate" : "Generate cover letter"}
            </button>
          </div>

          {!lead.email && (
            <div style={{ fontSize: 12, color: "var(--color-accent-red)" }}>
              This lead has no email address to send to.
            </div>
          )}

          {(subject || body) && (
            <>
              <input
                style={inputStyle}
                value={subject}
                onChange={(e) => setSubject(e.target.value)}
                placeholder="Subject"
              />
              <textarea
                style={{ ...inputStyle, minHeight: 180, resize: "vertical" }}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                placeholder="Cover letter body (your signature is appended automatically)"
              />
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 12,
                  flexWrap: "wrap",
                }}
              >
                <button
                  type="button"
                  className="btn"
                  onClick={send}
                  disabled={sending || !lead.email}
                  style={{
                    background: "var(--color-brand-500)",
                    color: "#fff",
                    border: "none",
                    padding: "8px 16px",
                    fontWeight: 600,
                  }}
                >
                  <Send size={14} />
                  {sending ? "Sending…" : "Send application"}
                </button>
                <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
                  Attaches {account?.cv_filename}. Shows in the Mailer Sent tab.
                </span>
              </div>
            </>
          )}

          {result && result.ok && (
            <span style={{ color: "#22c55e", fontSize: 13 }}>
              ✓ Application sent to {lead.email}
            </span>
          )}
          {result && !result.ok && (
            <span style={{ color: "#ef4444", fontSize: 13 }}>
              ✗ {result.error || "Send failed"}
            </span>
          )}
        </>
      )}
    </div>
  );
}
