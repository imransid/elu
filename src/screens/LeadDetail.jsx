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
} from "lucide-react";
import { getLeadDetail, deleteLead } from "../api/client.js";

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

  useEffect(() => {
    (async () => {
      setLoading(true);
      try {
        const result = await getLeadDetail(id);
        setData(result);
      } catch {
        /* ignore */
      }
      setLoading(false);
    })();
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

  const { lead, analysis, emails } = data;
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
                    }}
                  >
                    <span
                      style={{
                        fontWeight: 600,
                        fontSize: "14px",
                        color: "var(--color-text-primary)",
                      }}
                    >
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
