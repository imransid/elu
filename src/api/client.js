/**
 * EluInstnt — API Client
 * ========================
 * Centralized HTTP client for talking to the Python FastAPI backend.
 * All API calls go through this module so we have one place to
 * handle errors, loading states, and base URL configuration.
 *
 * The backend runs at http://127.0.0.1:8000
 */

import axios from "axios";

// Base URL for the FastAPI backend
const API_BASE = "http://127.0.0.1:8000";

// Create an axios instance with defaults
const api = axios.create({
  baseURL: API_BASE,
  timeout: 30000, // 30 second timeout (AI tasks can be slow)
  headers: {
    "Content-Type": "application/json",
  },
});

export async function exportLeadsXlsx({ pipelineRunId, status } = {}) {
  const params = new URLSearchParams();
  if (pipelineRunId != null)
    params.set("pipeline_run_id", String(pipelineRunId));
  if (status) params.set("status", status);
  const qs = params.toString() ? `?${params.toString()}` : "";

  // axios baseURL doesn't help us here — we need raw fetch for the blob.
  const baseURL = api.defaults.baseURL || "";
  const response = await fetch(`${baseURL}/api/leads/export${qs}`, {
    method: "GET",
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const err = await response.json();
      detail = err.detail || detail;
    } catch {
      /* response wasn't JSON, that's OK */
    }
    throw new Error(`Export failed: ${detail}`);
  }

  const blob = await response.blob();
  // Best-effort filename from the Content-Disposition header. Falls back
  // to a date-stamped default if the header is missing or malformed.
  const cd = response.headers.get("content-disposition") || "";
  const match = /filename="?([^"]+)"?/i.exec(cd);
  const filename = match
    ? match[1]
    : `eluinstnt_leads_${new Date().toISOString().slice(0, 10)}.xlsx`;

  // Synthetic download click — the only cross-environment way to save
  // a blob without a backend redirect. Cleanup the object URL after the
  // click so we don't leak memory.
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);

  return { filename, size: blob.size };
}

export async function importLeadsFile(file) {
  const fd = new FormData();
  fd.append("file", file, file.name);
  const { data } = await api.post("/api/leads/import", fd, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
}

// ==============================================
// HEALTH & STATUS
// ==============================================

/** Check if the backend is running and healthy */
export async function checkHealth() {
  const { data } = await api.get("/health");
  return data;
}

/** Test database connection */
export async function testDatabase() {
  const { data } = await api.get("/db-test");
  return data;
}

// ==============================================
// DASHBOARD STATS
// ==============================================

/** Get dashboard statistics (total leads, emails sent, reply rate, etc.) */
export async function getStats() {
  const { data } = await api.get("/api/stats");
  return data;
}

/** Get per-day email & lead counts for the last 7 days (Stats chart) */
export async function getWeeklyStats() {
  const { data } = await api.get("/api/stats/weekly");
  return data;
}

// ==============================================
// LEADS
// ==============================================

/** Get paginated leads list with optional filters */
export async function getLeads(params = {}) {
  const { data } = await api.get("/api/leads", { params });
  return data;
}

/** Get full detail for a single lead */
export async function getLeadDetail(leadId) {
  const { data } = await api.get(`/api/leads/${leadId}`);
  return data;
}

/** Delete a lead */
export async function deleteLead(leadId) {
  const { data } = await api.delete(`/api/leads/${leadId}`);
  return data;
}

/** Delete all leads, related records, pipeline runs, and winning examples */
export async function clearAllLeadsData() {
  const { data } = await api.post("/api/leads/clear-all");
  return data;
}

/**
 * Delete only the leads that have no website AND no email (i.e. nothing
 * the rest of the pipeline can act on). Pipeline runs and winning
 * examples are preserved. Returns `{ status, deleted }`.
 */
export async function cleanupEmptyLeads() {
  const { data } = await api.post("/api/leads/cleanup-empty");
  return data;
}

// ==============================================
// PIPELINE RUNS
// ==============================================

/** Get all pipeline runs */
export async function getPipelineRuns() {
  const { data } = await api.get("/api/pipeline-runs");
  return data;
}

/** Get a single pipeline run with its leads */
export async function getPipelineRun(runId) {
  const { data } = await api.get(`/api/pipeline-runs/${runId}`);
  return data;
}

/** Start a new pipeline run */
export async function startPipeline(location, businessType) {
  const { data } = await api.post("/api/pipeline/start", {
    location,
    business_type: businessType,
  });
  return data;
}

/** Cancel a running pipeline */
export async function cancelPipeline(runId) {
  const { data } = await api.post(`/api/pipeline/${runId}/cancel`);
  return data;
}

// ==============================================
// SETTINGS
// ==============================================

/** Get all app settings */
export async function getSettings() {
  const { data } = await api.get("/api/settings");
  return data;
}

/** Update a single setting */
export async function updateSetting(key, value) {
  const { data } = await api.put(`/api/settings/${key}`, { value });
  return data;
}

// ==============================================
// WINNING EXAMPLES (few-shot memory)
// ==============================================

/**
 * List recent winning outreach emails (ones that got replies).
 * Optionally filter by business_type.
 */
export async function getWinningExamples({ businessType, limit = 25 } = {}) {
  const params = { limit };
  if (businessType) params.business_type = businessType;
  const { data } = await api.get("/api/winning-examples", { params });
  return data;
}

/** Remove a bad winning example from the memory. */
export async function deleteWinningExample(id) {
  const { data } = await api.delete(`/api/winning-examples/${id}`);
  return data;
}

// ==============================================
// EMAILS
// ==============================================

/** Send test email (approval gate) */
export async function sendTestEmail(emailId) {
  const { data } = await api.post(`/api/emails/${emailId}/test-send`);
  return data;
}

/** Approve and continue bulk send */
export async function approveBulkSend(runId) {
  const { data } = await api.post(`/api/pipeline/${runId}/approve-send`);
  return data;
}

// ==============================================
// QUIRLBOT / HUMANFORGE
// ==============================================

/** Rewrite text using the HumanForge playbook (local Ollama) */
export async function quirlbotRewrite({ language, tone, intensity, text }) {
  const { data } = await api.post(
    "/api/quirlbot/rewrite",
    { language, tone, intensity, text },
    { timeout: 150000 },
  );
  return data;
}

/** Get the current HumanForge playbook (banned lists, techniques, etc.) */
export async function getQuirlbotPlaybook() {
  const { data } = await api.get("/api/quirlbot/playbook");
  return data;
}

/** Add one entry to a playbook category */
export async function addQuirlbotPlaybookEntry({ category, value }) {
  const { data } = await api.post("/api/quirlbot/playbook/entry", {
    category,
    value,
  });
  return data;
}

/** Remove an entry from a playbook category by index */
export async function removeQuirlbotPlaybookEntry({ category, index }) {
  const { data } = await api.post("/api/quirlbot/playbook/remove", {
    category,
    index,
  });
  return data;
}

/** Reset the playbook back to the built-in defaults */
export async function resetQuirlbotPlaybook() {
  const { data } = await api.post("/api/quirlbot/playbook/reset");
  return data;
}

/** Run one R&D research cycle (writes a new log entry) */
export async function runQuirlbotResearchCycle() {
  const { data } = await api.post(
    "/api/quirlbot/research",
    { has_web_access: false },
    { timeout: 180000 },
  );
  return data;
}

/** Get stored research logs (newest first) */
export async function getQuirlbotResearchLogs() {
  const { data } = await api.get("/api/quirlbot/research-logs");
  return data;
}

// ==============================================
// ERROR HANDLER
// ==============================================

// Intercept errors globally — log them and re-throw
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const message =
      error.response?.data?.detail || error.message || "Unknown error";
    console.error(`[EluInstnt API] Error: ${message}`);
    return Promise.reject(error);
  },
);

// =============================================================================
// AI Task Config (Phase 1)
// =============================================================================
// Read/write per-task LLM provider+model. Used by the "Email Writer LLM"
// section in Settings to let users pick Claude vs Ollama without code changes.

export async function getAITaskConfig(taskName) {
  const { data } = await api.get(`/api/ai-config/${taskName}`);
  return data; // { task_name, provider, model, temperature, max_tokens, enabled }
}

export async function updateAITaskConfig(taskName, patch) {
  // patch can include any subset of: provider, model, temperature, max_tokens, enabled
  const { data } = await api.put(`/api/ai-config/${taskName}`, patch);
  return data;
}

export async function getMailerStatus() {
  const { data } = await api.get("/api/mailer/status");
  return data;
}

export async function getMailerInbox(limit = 50) {
  const { data } = await api.get("/api/mailer/inbox", { params: { limit } });
  return data;
}

export async function getMailerMessage(uid) {
  const { data } = await api.get(
    `/api/mailer/inbox/${encodeURIComponent(uid)}`,
  );
  return data;
}

export async function sendManualEmail({
  to,
  subject,
  body,
  from_name,
  attachments = [],
  use_signature = true,
  signature_override = null,
}) {
  const fd = new FormData();
  fd.append("to", to);
  fd.append("subject", subject);
  fd.append("body", body);
  if (from_name) fd.append("from_name", from_name);

  // FastAPI's Form() coerces these strings to bool / Optional[str], so
  // we send them in the shape the backend expects.
  fd.append("use_signature", use_signature ? "true" : "false");
  if (signature_override !== null && signature_override !== undefined) {
    fd.append("signature_override", signature_override);
  }

  for (const file of attachments || []) {
    // The field name MUST be ``files`` (matches the FastAPI parameter).
    // FormData supports repeated keys, which is how multi-file uploads
    // work — every File becomes one ``files`` entry.
    fd.append("files", file, file.name);
  }

  const { data } = await api.post("/api/mailer/send", fd, {
    headers: { "Content-Type": "multipart/form-data" },
    // Attachments push payloads bigger and SMTP timeouts longer; bump
    // the axios timeout so a 10MB file upload doesn't hit the default
    // 0/30s axios limit. The backend hard-caps total at 25MB anyway.
    timeout: 120_000,
  });
  return data;
}

// Saved signature. Empty string from set means "clear and revert to the
// default config signature on next read" — useful when the user wants
// the cold-outreach signature to apply to manual mail too.
export async function getMailerSignature() {
  const { data } = await api.get("/api/mailer/signature");
  return data.signature || "";
}

export async function setMailerSignature(text) {
  const { data } = await api.put("/api/mailer/signature", { text });
  return data.signature || "";
}

// AI Usage dashboard — single round trip returns everything the
// Settings UI needs (totals + per-task breakdown + recent calls).
export async function getAiUsage() {
  const { data } = await api.get("/api/ai-usage");
  return data;
}

// Reset the budget counter. Doesn't delete the ai_calls history —
// just zeros out the spend so Claude becomes available again if
// it was capped. The UI confirms before calling this.
export async function resetAiUsage() {
  const { data } = await api.post("/api/ai-usage/reset");
  return data;
}

export default api;
