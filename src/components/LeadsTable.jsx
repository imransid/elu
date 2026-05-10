/**
 * EluInstnt — LeadsTable Component
 * Reusable table component for displaying leads.
 * Used in both Dashboard and Pipeline views.
 */

import { useNavigate } from "react-router-dom";
import { motion } from "framer-motion";

export default function LeadsTable({
  leads = [],
  loading = false,
  emptyMessage = "No leads found",
}) {
  const navigate = useNavigate();

  return (
    <div className="table-container">
      <table className="data-table">
        <thead>
          <tr>
            <th>Business</th>
            <th>Contact</th>
            <th>Email</th>
            <th>Compliment</th>
            <th>Location</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {loading ? (
            Array.from({ length: 5 }).map((_, i) => (
              <tr key={i}>
                {Array.from({ length: 6 }).map((_, j) => (
                  <td key={j}>
                    <div
                      className="skeleton"
                      style={{ height: 14, width: "70%" }}
                    />
                  </td>
                ))}
              </tr>
            ))
          ) : leads.length === 0 ? (
            <tr>
              <td
                colSpan={6}
                style={{
                  textAlign: "center",
                  padding: "40px",
                  color: "var(--color-text-muted)",
                }}
              >
                {emptyMessage}
              </td>
            </tr>
          ) : (
            leads.map((lead, idx) => (
              <motion.tr
                key={lead.id}
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ delay: idx * 0.02 }}
                onClick={() => navigate(`/leads/${lead.id}`)}
                style={{ cursor: "pointer" }}
              >
                <td
                  style={{
                    fontWeight: 500,
                    color: "var(--color-text-primary)",
                  }}
                >
                  {lead.business_name}
                </td>
                <td>{lead.name || "—"}</td>
                <td style={{ fontSize: "12px" }}>{lead.email || "—"}</td>
                <td
                  style={{
                    fontSize: "12px",
                    maxWidth: "300px",
                    color: "var(--color-text-secondary)",
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                  title={lead.compliment || ""}
                >
                  {lead.compliment || "—"}
                </td>
                <td>{lead.city ? `${lead.city}, ${lead.country}` : "—"}</td>
                <td>
                  <span
                    className={`badge badge-${lead.email_status || "draft"}`}
                  >
                    {lead.email_status || "new"}
                  </span>
                </td>
              </motion.tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
