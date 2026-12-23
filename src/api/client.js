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

// `columns` = lead-table column ids (src/lib/leadColumns.jsx) so the file
// matches the table; omitted → the full round-trip column set.
export async function exportLeadsXlsx({ pipelineRunId, status, columns } = {}) {
  return downloadLeadsExport({ pipelineRunId, status, columns, format: "xlsx" });
}

// Same columns as the .xlsx export; UTF-8 CSV that opens cleanly in Excel.
export async function exportLeadsCsv({ pipelineRunId, status, columns } = {}) {
  return downloadLeadsExport({ pipelineRunId, status, columns, format: "csv" });
}

async function downloadLeadsExport({ pipelineRunId, status, columns, format }) {
  const params = new URLSearchParams({ format });
  if (pipelineRunId != null)
    params.set("pipeline_run_id", String(pipelineRunId));
  if (status) params.set("status", status);
  if (columns?.length) params.set("columns", columns.join(","));
  const qs = `?${params.toString()}`;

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
    : `eluinstnt_leads_${new Date().toISOString().slice(0, 10)}.${format}`;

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
// DATABASE BACKUP & RESTORE (full pg_dump / pg_restore)
// ==============================================

export async function getBackupStatus() {
  const { data } = await api.get("/api/backup/status");
  return data; // { pg_dump, pg_restore, target }
}

/** Download a full database backup (.dump) via a synthetic download click. */
export async function exportDatabaseBackup() {
  const baseURL = api.defaults.baseURL || "";
  const response = await fetch(`${baseURL}/api/backup/export`, { method: "GET" });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      detail = (await response.json()).detail || detail;
    } catch {
      /* not JSON */
    }
    throw new Error(`Backup failed: ${detail}`);
  }
  const blob = await response.blob();
  const cd = response.headers.get("content-disposition") || "";
  const match = /filename="?([^"]+)"?/i.exec(cd);
  const filename = match
    ? match[1]
    : `eluinstnt_backup_${new Date().toISOString().slice(0, 10)}.dump`;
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

/** Restore the whole database from an uploaded backup file (DESTRUCTIVE). */
export async function importDatabaseBackup(file) {
  const fd = new FormData();
  fd.append("file", file, file.name);
  const { data } = await api.post("/api/backup/import", fd, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 300000,
  });
  return data; // { status, detail, warnings }
}

// ==============================================
// CRM SHEET SYNC (Google Sheets)
// ==============================================

export async function getCrmConfig() {
  const { data } = await api.get("/api/crm/config");
  return data; // { sheet_url, sheet_tab, has_credentials, service_account_email, llm }
}

export async function updateCrmConfig(patch) {
  const { data } = await api.post("/api/crm/config", patch);
  return data; // updated config
}

export async function testCrmConnection() {
  const { data } = await api.post("/api/crm/test", {}, { timeout: 40000 });
  return data; // { ok, detail, title?, worksheets?, service_account_email? }
}

export async function runCrmSync() {
  const { data } = await api.post("/api/crm/sync", {}, { timeout: 600000 });
  return data; // { ok, detail, written?, tab? }
}

export async function getEncryptionKeyStatus() {
  const { data } = await api.get("/api/backup/key/status");
  return data; // { has_key, source }
}

/** Download the encryption master key so it can be stored safely. */
export async function exportEncryptionKey() {
  const baseURL = api.defaults.baseURL || "";
  const response = await fetch(`${baseURL}/api/backup/key/export`, { method: "GET" });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      detail = (await response.json()).detail || detail;
    } catch {
      /* not JSON */
    }
    throw new Error(`Key export failed: ${detail}`);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "eluinstnt_secret.key";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return { size: blob.size };
}

/** Install an uploaded encryption master key (e.g. restoring on a new machine). */
export async function importEncryptionKey(file) {
  const fd = new FormData();
  fd.append("file", file, file.name);
  const { data } = await api.post("/api/backup/key/import", fd, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data; // { status, detail }
}

// ==============================================
// HEALTH & STATUS
// ==============================================

/** Check if the backend is running and healthy */
export async function checkHealth() {
  const { data } = await api.get("/health");
  return data;
}

// ==============================================
// AUTH (sign-in for the dashboard — backend/routers/auth.py)
// ==============================================

/** Send (or stop sending) the session token on every request. */
export function setAuthToken(token) {
  if (token) api.defaults.headers.common.Authorization = `Bearer ${token}`;
  else delete api.defaults.headers.common.Authorization;
}

export async function loginRequest(email, password, remember) {
  const { data } = await api.post("/api/auth/login", { email, password, remember });
  return data; // { token, user: { id, email, name, role } }
}

export async function getCurrentUser() {
  const { data } = await api.get("/api/auth/me");
  return data.user;
}

export async function logoutRequest() {
  await api.post("/api/auth/logout");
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
// Everything the Analytics screen draws: totals, per-day activity for the
// last `days` days, per-search contact mix, sources and quality bands.
export async function getStatsOverview(days = 14) {
  const { data } = await api.get("/api/stats/overview", { params: { days } });
  return data;
}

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

/** Business types present in the leads table: [{ value, count }], most common first. */
export async function getLeadTypes() {
  try {
    const { data } = await api.get("/api/leads/types");
    return data.types || [];
  } catch {
    // Backend from before /api/leads/types: fall back to the searched types.
    const { runs } = await getPipelineRuns();
    const seen = new Map();
    for (const r of runs || []) {
      const value = (r.business_type || "").trim().toLowerCase();
      if (value && !seen.has(value)) seen.set(value, { value, count: null });
    }
    return [...seen.values()];
  }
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

/** Re-detect intent signals (hiring / tech / funding-news) for one lead */
export async function refreshLeadSignals(leadId) {
  const { data } = await api.post(`/api/leads/${leadId}/refresh-signals`);
  return data;
}

/** Re-decide the outreach strategy (what email this lead needs) for one lead.
 *  Pass deep=true for live web research (Claude Code). */
export async function refreshLeadStrategy(leadId, deep = false) {
  const { data } = await api.post(
    `/api/leads/${leadId}/refresh-strategy`,
    null,
    { params: { deep } },
  );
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
// FOLLOW-UP SEQUENCES (multi-touch outreach)
// ==============================================

/** Aggregate sequence health for the dashboard (active / replied / etc.) */
export async function getSequenceStats() {
  const { data } = await api.get("/api/sequences/stats");
  return data; // { active, replied, completed, stopped, due_soon }
}

/** Manually stop a lead's follow-up sequence (e.g. you replied by hand). */
export async function stopLeadSequence(leadId) {
  const { data } = await api.post(`/api/sequences/${leadId}/stop`);
  return data; // { stopped: bool }
}

/** Send the operator-approved reply to a lead's inbound reply, threaded to the
 *  original email. `body` is the edited suggested_reply text. */
export async function sendEmailReply(emailId, body) {
  const { data } = await api.post(`/api/emails/${emailId}/send-reply`, { body });
  return data; // { ok, to, message_id }
}

// ==============================================
// PRONUNCIATION COACH (voice → AI accent feedback)
// ==============================================

/** Is the audio coach ready (Gemini key configured)? */
export async function getPronunciationStatus() {
  const { data } = await api.get("/api/pronunciation/status");
  return data; // { ready, engine, detail }
}

/** A small starter word/phrase list for quick practice. */
export async function getPronunciationWords() {
  const { data } = await api.get("/api/pronunciation/words");
  return data; // { words: [{ text, hint }] }
}

/**
 * Send a recorded clip for coaching. ``audioBase64`` is raw base64 of a
 * 16-bit PCM WAV (no data: prefix). AI work is slow-ish, so allow 60s.
 */
export async function checkPronunciation({
  target,
  audioBase64,
  mimeType = "audio/wav",
  accent = "American",
}) {
  const { data } = await api.post(
    "/api/pronunciation/check",
    {
      target,
      audio_base64: audioBase64,
      mime_type: mimeType,
      accent,
    },
    // The backend caps one analysis (retries included) at ~70s.
    { timeout: 90000 },
  );
  // { target, accent, model, heard, syllables_heard, is_correct, score, verdict,
  //   errors[], correct_phonetic, ipa, stress, accent_note, tip }
  return data;
}

/** Recent attempts + progress stats (avg, best, today, improvement trend). */
export async function getPronunciationHistory() {
  const { data } = await api.get("/api/pronunciation/history");
  return data; // { recent[], per_word[], stats:{ total, avg_score, best_score, today, trend } }
}

// ==============================================
// DELIVERABILITY / INBOX HEALTH
// ==============================================

/** Check SPF/DKIM/DMARC for the sending domain (defaults to configured email). */
export async function checkDomainAuth(email) {
  const { data } = await api.get("/api/deliverability/domain-auth", {
    params: email ? { email } : {},
    timeout: 20000,
  });
  return data; // { domain, checked, overall, checks:[{state,title,detail,fix}] }
}

/** Score a draft's inbox-friendliness (0-100, higher better). */
export async function spamCheck({ subject = "", body = "" }) {
  const { data } = await api.post("/api/deliverability/spam-check", { subject, body });
  return data; // { score, rating, issues:[{severity,title,fix}] }
}

/** Bounce rate, suppression count, and safe-volume advice. */
export async function getInboxHealth() {
  const { data } = await api.get("/api/deliverability/health");
  return data;
}

export async function getSuppressions(limit = 200) {
  const { data } = await api.get("/api/deliverability/suppressions", {
    params: { limit },
  });
  return data; // { suppressions: [{ email, reason, created_at }] }
}

export async function addSuppression(email, reason = "manual") {
  const { data } = await api.post("/api/deliverability/suppressions", { email, reason });
  return data;
}

export async function removeSuppression(email) {
  const { data } = await api.delete(
    `/api/deliverability/suppressions/${encodeURIComponent(email)}`,
  );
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

// Provider API keys + connection test are app-wide (stored encrypted). These
// thin aliases reuse the same backend endpoints the AutoPP screen uses, so the
// key set here is the key every Claude/Gemini task uses.
export async function setProviderApiKey(provider, apiKey) {
  return setAutoPPApiKey(apiKey, provider); // { provider, has_key }
}

export async function getProviderConnection(provider, test = false) {
  return getAutoPPConnection(test, provider); // { provider, has_key, connected, detail }
}

// =============================================================================
// AUTOPP — daily social-post engine
// =============================================================================
// run/preview can exceed the default 30s timeout (best-of-N + image), so those
// two calls pass a longer per-request timeout instead of polling.

export async function getAutoPPStats() {
  const { data } = await api.get("/api/autopp/stats");
  return data; // { today, total, next_run, enabled }
}

export async function getAutoPPPosts(limit = 20) {
  const { data } = await api.get("/api/autopp/posts", { params: { limit } });
  return data; // { posts: [{ id, topic, status, mode, created_at, preview }] }
}

export async function getAutoPPSettings() {
  const { data } = await api.get("/api/autopp/settings");
  return data; // { enabled, post_time, post_mode, content_mode, writer:{provider,model} }
}

export async function updateAutoPPSettings(patch) {
  const { data } = await api.post("/api/autopp/settings", patch);
  return data; // updated settings object
}

// Fire a sample post at the configured Make/Zapier webhook to confirm the pipe.
export async function testAutoPPWebhook(provider = "make") {
  const { data } = await api.post("/api/autopp/test-webhook", { provider });
  return data; // { status, detail, error }
}

export async function runAutoPPNow(dryRun = false) {
  const { data } = await api.post(
    "/api/autopp/run",
    { dry_run: dryRun },
    { timeout: 180000 },
  );
  return data; // { topic, body, image_path, status, post_id, mode, engine, detail, error }
}

export async function previewAutoPPWeek(n = 7) {
  const { data } = await api.post(
    "/api/autopp/preview",
    { n },
    { timeout: 300000 },
  );
  return data; // { posts: [{ topic, body }] }
}

export async function setAutoPPApiKey(apiKey, provider = "claude") {
  const { data } = await api.post("/api/autopp/apikey", { api_key: apiKey, provider });
  return data; // { provider, has_key }
}

// test=true makes a live ping (a few seconds); default is a cheap check.
export async function getAutoPPConnection(test = false, provider = "claude") {
  const { data } = await api.get("/api/autopp/connection", {
    params: { test, provider },
    timeout: test ? 30000 : 10000,
  });
  return data; // { provider, has_key, connected, detail, model? }
}

export async function getAutoPPLibrary() {
  const { data } = await api.get("/api/autopp/library");
  return data; // { total, posted, remaining, recent: [...] }
}

export async function uploadAutoPPLibrary(posts) {
  const { data } = await api.post(
    "/api/autopp/library/upload",
    { posts },
    { timeout: 60000 },
  );
  return data; // { total, posted, remaining, added, skipped }
}

// --- AutoPP social connections (LinkedIn + Facebook OAuth login) -----------
// The /connect/* endpoints back the "official" post mode. Connect status drives
// the Settings panels; the actual login happens in a popup pointed at the
// backend /start endpoint (which 302s to LinkedIn/Facebook).

export async function getAutoPPConnections() {
  const { data } = await api.get("/api/autopp/connect/status");
  return data; // { linkedin: {...}, facebook: {...} }
}

export async function saveLinkedInConfig(patch) {
  const { data } = await api.post("/api/autopp/connect/linkedin/config", patch);
  return data; // connection status
}

export async function getLinkedInTargets() {
  const { data } = await api.get("/api/autopp/connect/linkedin/targets");
  return data; // { targets: [{ type, urn, org_id, name }] }
}

export async function setLinkedInTarget(target) {
  const { data } = await api.post("/api/autopp/connect/linkedin/target", target);
  return data; // connection status
}

export async function disconnectLinkedIn() {
  const { data } = await api.post("/api/autopp/connect/linkedin/disconnect");
  return data; // connection status
}

export async function saveFacebookConfig(patch) {
  const { data } = await api.post("/api/autopp/connect/facebook/config", patch);
  return data; // connection status
}

export async function getFacebookPages() {
  const { data } = await api.get("/api/autopp/connect/facebook/pages");
  return data; // { pages: [{ id, name }] }
}

export async function setFacebookPage(pageId) {
  const { data } = await api.post("/api/autopp/connect/facebook/page", { page_id: pageId });
  return data; // connection status
}

export async function disconnectFacebook() {
  const { data } = await api.post("/api/autopp/connect/facebook/disconnect");
  return data; // connection status
}

// The OAuth login popup must hit the backend directly (it 302s to the provider).
// Returns the absolute URL to open in a popup window.
export function autoPPConnectStartUrl(provider) {
  return `${api.defaults.baseURL}/api/autopp/connect/${provider}/start`;
}

// All Mailer reads/sends take an optional account_id (0 = the .env Default
// account). The Mailer screen passes whichever account the user picked.
export async function getMailerStatus(accountId = 0) {
  const { data } = await api.get("/api/mailer/status", {
    params: { account_id: accountId },
  });
  return data;
}

export async function getMailerInbox(limit = 50, accountId = 0, unreadOnly = false) {
  const { data } = await api.get("/api/mailer/inbox", {
    params: { limit, account_id: accountId, ...(unreadOnly ? { unread_only: true } : {}) },
  });
  return data;
}

export async function getMailerSent(limit = 50, accountId = 0) {
  const { data } = await api.get("/api/mailer/sent", {
    params: { limit, account_id: accountId },
  });
  return data;
}

export async function getMailerMessage(uid, accountId = 0, folder = "inbox") {
  const { data } = await api.get(
    `/api/mailer/inbox/${encodeURIComponent(uid)}`,
    { params: { account_id: accountId, folder } },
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
  account_id = 0,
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
  fd.append("account_id", String(account_id ?? 0));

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

// --- Signature templates + per-account default ---
// Returns { templates: [{id,name,body}], account_defaults: {accId: sigId},
// default_signature: "<global signature text>" }.
export async function listSignatureTemplates() {
  const { data } = await api.get("/api/mailer/signatures");
  return data;
}

export async function createSignatureTemplate(name, body) {
  const { data } = await api.post("/api/mailer/signatures", { name, body });
  return data.template;
}

export async function updateSignatureTemplate(id, name, body) {
  const { data } = await api.put(`/api/mailer/signatures/${id}`, { name, body });
  return data.template;
}

export async function deleteSignatureTemplate(id) {
  const { data } = await api.delete(`/api/mailer/signatures/${id}`);
  return data;
}

// signatureId 0 = use the Default/global signature for this account.
export async function setAccountSignature(accountId, signatureId) {
  const { data } = await api.put(
    `/api/mailer/accounts/${accountId}/signature`,
    { signature_id: signatureId },
  );
  return data.account_defaults;
}

// --- Personal accounts + CV (job applications) ---
export async function setAccountPersonal(accountId, isPersonal) {
  const { data } = await api.put(`/api/mailer/accounts/${accountId}/personal`, {
    is_personal: isPersonal,
  });
  return data;
}

export async function uploadAccountCv(accountId, file) {
  const fd = new FormData();
  fd.append("file", file, file.name);
  const { data } = await api.post(`/api/mailer/accounts/${accountId}/cv`, fd, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
}

// Generate a tailored cover letter for a software lead (preview, not sent).
export async function generateCoverLetter(leadId, accountId) {
  const { data } = await api.post(`/api/leads/${leadId}/cover-letter`, {
    account_id: accountId,
  });
  return data; // { subject, body }
}

// Send the cover letter + CV to the lead from a personal account.
export async function sendLeadApplication(leadId, { account_id, subject, body }) {
  const { data } = await api.post(`/api/leads/${leadId}/send-application`, {
    account_id,
    subject,
    body,
  });
  return data; // { ok, error, message_id }
}

// Send a sample cover letter (CV attached) to your own inbox to preview the
// writer. Returns { ok, error, to, subject, body }.
export async function sendTestApplication(accountId, toEmail) {
  const { data } = await api.post("/api/applications/test", {
    account_id: accountId,
    to_email: toEmail || null,
  });
  return data;
}

// Bulk apply to all eligible software leads.
export async function getApplicationsPreview() {
  const { data } = await api.get("/api/applications/preview");
  return data; // { eligible }
}

export async function startBulkApply(accountId, ratePerMin = 20) {
  const { data } = await api.post("/api/applications/bulk/start", {
    account_id: accountId,
    rate_per_min: ratePerMin,
  });
  return data; // { job_id, job }
}

export async function getBulkApplyProgress(jobId, sinceSeq = 0) {
  const { data } = await api.get(`/api/applications/bulk/${jobId}`, {
    params: { since_seq: sinceSeq },
  });
  return data;
}

export async function cancelBulkApply(jobId) {
  const { data } = await api.post(`/api/applications/bulk/${jobId}/cancel`);
  return data;
}

// --- Multiple sending/reading accounts ---
// Returns { accounts: [{id, label, email, is_env, configured, ...}], active_id }.
// id 0 is the read-only ".env Default" account.
export async function listMailerAccounts() {
  const { data } = await api.get("/api/mailer/accounts");
  return data;
}

// "Label · email" for a From picker (single and bulk send).
export const accountLabel = (a) =>
  `${a.label === a.email ? a.email : `${a.label} · ${a.email}`}${a.is_env ? " (Default)" : ""}`;

// Verify SMTP+IMAP login for credentials WITHOUT saving. Returns the same
// shape as the status endpoint ({ smtp_ok, imap_ok, smtp_error, ... }).
export async function testMailerAccount(account) {
  const { data } = await api.post("/api/mailer/accounts/test", account);
  return data;
}

// Only email + password are required; host/port auto-detect server-side.
export async function addMailerAccount(account) {
  const { data } = await api.post("/api/mailer/accounts", account);
  return data.account;
}

export async function deleteMailerAccount(accountId) {
  const { data } = await api.delete(`/api/mailer/accounts/${accountId}`);
  return data;
}

export async function setActiveMailerAccount(accountId) {
  const { data } = await api.post("/api/mailer/accounts/active", {
    account_id: accountId,
  });
  return data.active_id;
}

// --- Send Mail screen: every saved search is a lead list ---
// Returns { lists: [{id, location, business_type, status, started_at,
//   leads, with_email, ready, contacted}] }, newest first.
export async function getSendMailLists() {
  const { data } = await api.get("/api/send-mail/lists");
  return data.lists;
}

// Delete a saved search and all its leads. Returns { ok, deleted_leads }.
export async function deleteSendMailList(runId) {
  const { data } = await api.delete(`/api/send-mail/lists/${runId}`);
  return data;
}

// Leads of one list: [{id, business_name, email, valid_email, draft_id,
//   draft_subject, status, sent_at, suppressed, ...}].
export async function getSendMailListLeads(runId) {
  const { data } = await api.get(`/api/send-mail/lists/${runId}/leads`);
  return data.leads;
}

// --- Message templates (subject/body with {placeholders}) ---
// Returns { templates: [{id, name, subject, body, updated_at}], placeholders: [{key, description}] }.
export async function listMessageTemplates() {
  const { data } = await api.get("/api/send-mail/templates");
  return data;
}

export async function createMessageTemplate({ name, subject, body }) {
  const { data } = await api.post("/api/send-mail/templates", { name, subject, body });
  return data.template;
}

export async function updateMessageTemplate(id, { name, subject, body }) {
  const { data } = await api.put(`/api/send-mail/templates/${id}`, { name, subject, body });
  return data.template;
}

export async function deleteMessageTemplate(id) {
  await api.delete(`/api/send-mail/templates/${id}`);
}

// Fill {placeholders} for one lead (leadId null = a recent lead as sample).
// Returns { subject, body, lead: {id, business_name} }.
export async function renderMessageTemplate({ subject, body, leadId = null }) {
  const { data } = await api.post("/api/send-mail/templates/render", {
    subject,
    body,
    lead_id: leadId,
  });
  return data;
}

// Send one lead's email now. emailId = the draft being sent (null = new email).
export async function sendOneLeadEmail({ leadId, emailId = null, subject, body, accountId = 0 }) {
  const { data } = await api.post("/api/send-mail/send-one", {
    lead_id: leadId,
    email_id: emailId,
    subject,
    body,
    account_id: accountId,
  });
  return data;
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

// =============================================================================
// BULK SEND (status-aware)  +  TRACKING DIAGNOSTIC
// =============================================================================

export async function bulkSendPreview(filter = {}) {
  const { data } = await api.post("/api/bulk-send/preview", filter);
  return data;
}

// One message exactly as the bulk send will build it, for the modal preview.
export async function bulkSendSample(filter = {}, index = 0, accountId = 0) {
  const { data } = await api.post("/api/bulk-send/sample", {
    filter,
    index,
    account_id: accountId,
  });
  return data; // { total, index, item: {to, business_name, subject, body} | null, from_email }
}

export async function bulkSendStart({
  filter = {},
  ratePerMin = 30,
  dailyCap = null,
  trackOpen = true,
  trackReply = true,
  fromName = null, // null → backend default (COMPANY_SENDER_NAME), as single send does
  accountId = 0,
} = {}) {
  const { data } = await api.post("/api/bulk-send/start", {
    filter,
    rate_per_min: ratePerMin,
    daily_cap: dailyCap,
    track_open: trackOpen,
    track_reply: trackReply,
    from_name: fromName,
    account_id: accountId,
  });
  return data;
}

export async function bulkSendProgress(jobId, sinceSeq = 0) {
  const { data } = await api.get(
    `/api/bulk-send/${encodeURIComponent(jobId)}/progress`,
    { params: { since_seq: sinceSeq } },
  );
  return data;
}

export async function bulkSendCancel(jobId) {
  const { data } = await api.post(
    `/api/bulk-send/${encodeURIComponent(jobId)}/cancel`,
  );
  return data;
}

// accountId: which sending account to probe (0 = .env Default).
export async function getTrackingDiagnostic(accountId = 0) {
  const { data } = await api.get("/api/tracking/diagnostic", {
    params: { account_id: accountId },
  });
  return data;
}

export async function repairTracking() {
  const { data } = await api.post("/api/tracking/repair");
  return data;
}

// =============================================================================
// FREEZONER — Upwork analyzer + proposal writer
// =============================================================================

export async function freezonerListProfiles() {
  const { data } = await api.get("/api/freezoner/profiles");
  return data.profiles;
}

export async function freezonerCreateProfile(body) {
  const { data } = await api.post("/api/freezoner/profiles", body);
  return data;
}

export async function freezonerUpdateProfile(id, body) {
  const { data } = await api.put(`/api/freezoner/profiles/${id}`, body);
  return data;
}

export async function freezonerDeleteProfile(id) {
  const { data } = await api.delete(`/api/freezoner/profiles/${id}`);
  return data;
}

export async function freezonerUploadCv(id, file) {
  const fd = new FormData();
  fd.append("file", file, file.name);
  const { data } = await api.post(`/api/freezoner/profiles/${id}/cv`, fd, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 120_000, // extraction + OCR for a scanned PDF can take a while
  });
  return data; // serialized profile; data.extract_error set when unreadable
}

export async function freezonerDeleteCv(id) {
  const { data } = await api.delete(`/api/freezoner/profiles/${id}/cv`);
  return data;
}

export async function freezonerAnalyze(profileId, imageBlobs) {
  const fd = new FormData();
  fd.append("profile_id", String(profileId));
  // Accepts one blob or an array of them (several screenshots of one job).
  const blobs = Array.isArray(imageBlobs) ? imageBlobs : [imageBlobs];
  blobs.forEach((b, i) =>
    fd.append("images", b, b.name || `upwork-job-${i + 1}.png`),
  );
  const { data } = await api.post("/api/freezoner/analyze", fd, {
    headers: { "Content-Type": "multipart/form-data" },
    // Convinea (Claude Code / Opus, reads the screenshot via the Read tool) can run longer
    // than the API path — match the backend's 240s ceiling.
    timeout: 250_000,
  });
  return data;
}

export async function freezonerGenerateProposal({
  profileId,
  parsedJob,
  fitReasons = [],
  strategy = null,
  mirrorPhrases = [],
  bidRecommendation = null,
  tone = "warm-direct",
  length = "auto",
  saveAnalysisId = null,
}) {
  const { data } = await api.post(
    "/api/freezoner/proposal",
    {
      profile_id: profileId,
      parsed_job: parsedJob,
      fit_reasons: fitReasons,
      strategy,
      mirror_phrases: mirrorPhrases,
      bid_recommendation: bidRecommendation,
      tone,
      length,
      save_analysis_id: saveAnalysisId,
    },
    { timeout: 200_000 },
  );
  return data;
}

export async function freezonerGenerateMilestones({
  profileId,
  parsedJob,
  fitReasons = [],
  proposal = "",
  saveAnalysisId = null,
}) {
  const { data } = await api.post(
    "/api/freezoner/milestones",
    {
      profile_id: profileId,
      parsed_job: parsedJob,
      fit_reasons: fitReasons,
      proposal,
      save_analysis_id: saveAnalysisId,
    },
    { timeout: 200_000 },
  );
  return data; // { ok, currency, total, approach, milestones:[...], model_used }
}

export async function freezonerHistory({ profileId = null, limit = 30 } = {}) {
  const params = { limit };
  if (profileId) params.profile_id = profileId;
  const { data } = await api.get("/api/freezoner/history", { params });
  return data.history;
}

/** Mark a sent proposal's outcome. Pass any subset of
 * { applied, got_reply, got_interview, got_hire }. */
export async function freezonerSetOutcome(analysisId, outcome) {
  const { data } = await api.patch(
    `/api/freezoner/analyses/${analysisId}/outcome`,
    outcome,
  );
  return data;
}

/** End-to-end Claude reachability check. Returns { ok, checks: [{name, ok, message}, ...] } */
export async function freezonerDiagnose() {
  const { data } = await api.get("/api/freezoner/diagnose", {
    timeout: 30_000,
  });
  return data;
}

/** Which engine FreeZoner uses. Returns
 *  { engine, claude_code_available, api_key_set, options }. */
export async function freezonerGetEngine() {
  const { data } = await api.get("/api/freezoner/engine");
  return data;
}

/** Switch engine ("claude_code" | "api"). Returns the updated status. */
export async function freezonerSetEngine(engine) {
  const { data } = await api.put("/api/freezoner/engine", { engine });
  return data;
}

// ==============================================
// FIMA — AI UI/UX design assistant (Phase 1: inputs)
// ==============================================

export async function fimaGetEngine() {
  const { data } = await api.get("/api/fima/engine");
  return data; // { engine, claude_code_available, api_key_set, options }
}

export async function fimaSetEngine(engine) {
  const { data } = await api.put("/api/fima/engine", { engine });
  return data;
}

export async function fimaListRuns() {
  const { data } = await api.get("/api/fima/runs");
  return data.runs;
}

export async function fimaCreateRun(fields = {}) {
  const { data } = await api.post("/api/fima/runs", fields);
  return data.run;
}

/** FimaOP: turn a Figma link into a production-grade, runnable project in the
 *  chosen framework. Creates a NEW run and runs the staged acquire -> plan ->
 *  build -> visual-verify pipeline in the background. Poll fimaGetThread. */
export async function fimaOpRun({ figmaUrl, nodeId = "", platform = "web", target = "nextjs", figmaToken = null, faithful = false, refresh = false, pixelPerfect = false, figmaMcp = false }) {
  const { data } = await api.post("/api/fima/runs/fimaop", {
    figma_url: figmaUrl,
    node_id: nodeId,
    platform,
    target,
    figma_token: figmaToken,
    faithful,
    refresh,
    pixel_perfect: pixelPerfect,
    figma_mcp: figmaMcp,
  });
  return data; // { run, status }
}

/** FimaOP from an uploaded export bundle (plugin .fimaop.json or a decoded .fig).
 *  No token, no Figma API. `bundle` is a fimaop-export-v1 object. */
export async function fimaOpBundle({ bundle, platform = "web", target = "react" }) {
  const fd = new FormData();
  fd.append("file", new Blob([JSON.stringify(bundle)], { type: "application/json" }), "bundle.fimaop.json");
  fd.append("platform", platform);
  fd.append("target", target);
  const { data } = await api.post("/api/fima/runs/fimaop-bundle", fd, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 300_000,
  });
  return data; // { run, status }
}

/** Quick Generate: one item + platform ("web" | "mobile") creates a NEW design
 *  and starts building it in FIMA's house style. mode "flow" (default) plans the
 *  full multi-screen set and assembles one artboard; "single" builds one screen.
 *  Returns the new run; poll the thread (fimaGetThread) for the live build. */
export async function fimaQuickGenerate(item, platform = "web", mode = "flow") {
  const { data } = await api.post("/api/fima/runs/quick", { item, platform, mode });
  return data; // { run, status }
}

export async function fimaGetRun(runId) {
  const { data } = await api.get(`/api/fima/runs/${runId}`);
  return data; // { run, inputs }
}

export async function fimaPatchRun(runId, fields) {
  const { data } = await api.patch(`/api/fima/runs/${runId}`, fields);
  return data.run;
}

export async function fimaDeleteRun(runId) {
  const { data } = await api.delete(`/api/fima/runs/${runId}`);
  return data;
}

/** Upload one or more input files (screenshots, HTML/CSS, others). */
export async function fimaUploadInputs(runId, files) {
  const fd = new FormData();
  for (const f of files || []) fd.append("files", f, f.name);
  const { data } = await api.post(`/api/fima/runs/${runId}/inputs`, fd, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 120_000,
  });
  return data.inputs;
}

export async function fimaDeleteInput(inputId) {
  const { data } = await api.delete(`/api/fima/inputs/${inputId}`);
  return data;
}

/** <img src> URL for an uploaded image input. */
export function fimaInputImageUrl(inputId) {
  const base = api.defaults.baseURL || "";
  return `${base}/api/fima/inputs/${inputId}/image`;
}

/** Generate a fresh HTML design for a run (returns the new output version). */
export async function fimaGenerate(runId, matchExactly = false) {
  const { data } = await api.post(
    `/api/fima/runs/${runId}/generate`,
    {},
    { params: { match_exactly: matchExactly }, timeout: 620_000 }, // > backend 600s ceiling
  );
  return data; // { output, engine, model }
}

/** All generated versions for a run, newest first. */
export async function fimaGetOutputs(runId) {
  const { data } = await api.get(`/api/fima/runs/${runId}/outputs`);
  return data.outputs;
}

/**
 * Update an existing version with a change instruction (surgical edit, keeps
 * the rest intact). Returns the new version.
 */
/** FIMA's editable design playbook (injected into every generation). */
export async function fimaGetPlaybook() {
  const { data } = await api.get("/api/fima/playbook");
  return data; // { playbook, default, customized }
}

export async function fimaSavePlaybook(playbook) {
  const { data } = await api.put("/api/fima/playbook", { playbook });
  return data;
}

export async function fimaResetPlaybook() {
  const { data } = await api.post("/api/fima/playbook/reset");
  return data;
}

export async function fimaRefine(runId, instruction, baseVersionId = null, files = [], matchExactly = false) {
  const fd = new FormData();
  fd.append("instruction", instruction);
  if (baseVersionId != null) fd.append("base_version_id", String(baseVersionId));
  fd.append("match_exactly", String(matchExactly));
  for (const f of files || []) fd.append("files", f, f.name);
  const { data } = await api.post(`/api/fima/runs/${runId}/refine`, fd, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 620_000,
  });
  return data; // { output, engine, model, applied }
}

/** Instant PNG export of the latest design via a synthetic download click.
 *  mode "artboard" -> one full-page 2x PNG; mode "screens" -> a .zip of one
 *  cropped PNG per screen. No project scaffold, no gh, no Convinea/Opus. */
export async function fimaExportPng(runId, mode = "artboard") {
  const baseURL = api.defaults.baseURL || "";
  const response = await fetch(`${baseURL}/api/fima/runs/${runId}/export/png`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode }),
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      detail = (await response.json()).detail || detail;
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }

  const blob = await response.blob();
  const cd = response.headers.get("content-disposition") || "";
  const match = /filename="?([^"]+)"?/i.exec(cd);
  const filename = match
    ? match[1]
    : mode === "screens"
      ? "fima-screens.zip"
      : "fima.png";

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

// --- Conversational FIMA (chat + self-screenshot agent) ---

/** Send a chat message; the agent builds/refines + self-corrects in the
 *  background. Poll fimaGetThread for the live thread + status. */
export async function fimaSendChat(runId, message, matchExactly = false) {
  const { data } = await api.post(`/api/fima/runs/${runId}/chat`, {
    message,
    match_exactly: matchExactly,
  });
  return data; // { status: "running", run_id }
}

/** The full chat thread + live turn status + all design versions, in one call. */
export async function fimaGetThread(runId) {
  const { data } = await api.get(`/api/fima/runs/${runId}/messages`);
  return data; // { messages, status, status_detail, outputs }
}

/** URL for a self-screenshot the agent took (chat thumbnail). */
export function fimaMessageShotUrl(messageId) {
  const base = api.defaults.baseURL || "";
  return `${base}/api/fima/messages/${messageId}/shot`;
}

// --- FIMA IMPORT (bring an existing design in) ---

/** Import an existing design into a run (kind: 'html' | 'url' | 'figma'). */
export async function fimaImport(runId, source) {
  const { data } = await api.post(`/api/fima/runs/${runId}/import`, source);
  return data; // { status: "running", run_id }
}

/** Import a .zip (safely unpacked + detected server-side). */
export async function fimaImportZip(runId, file, mode = "faithful") {
  const fd = new FormData();
  fd.append("file", file, file.name);
  fd.append("mode", mode);
  const { data } = await api.post(`/api/fima/runs/${runId}/import-zip`, fd, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 620_000,
  });
  return data; // { status: "running", run_id }
}

/** Whether a Figma token is saved (+ last 4 chars for a masked display). */
export async function fimaFigmaStatus() {
  const { data } = await api.get("/api/fima/figma/status");
  return data; // { connected, last4 }
}

/** Save a Figma personal access token (stored encrypted). */
export async function fimaSetFigmaToken(token) {
  const { data } = await api.put("/api/fima/figma/token", { token });
  return data; // { connected, last4 }
}

/** Clear the saved Figma token. */
export async function fimaDeleteFigmaToken() {
  const { data } = await api.delete("/api/fima/figma/token");
  return data; // { connected:false }
}

/** Validate a token via GET /v1/me. Pass a pasted token, or omit to check the
 *  saved one. Returns { status: valid|invalid|ratelimited|unreachable|none, handle, email }. */
export async function fimaFigmaVerify(token) {
  const { data } = await api.post("/api/fima/figma/verify", { token: token || null });
  return data;
}

// --- FIMA OUTPUT (real projects) + GitHub ---

/** Output formats FIMA can produce. */
export async function fimaListFormats() {
  const { data } = await api.get("/api/fima/formats");
  return data.formats;
}

/** Whether the gh CLI is installed + signed in, and as who. */
export async function fimaGithubStatus() {
  const { data } = await api.get("/api/fima/github/status");
  return data; // { gh_available, connected, user, error }
}

/** Scaffold a real project from a finished design in a chosen format. */
export async function fimaExport(runId, format, sourceOutputId = null) {
  const { data } = await api.post(`/api/fima/runs/${runId}/export`, {
    format,
    source_output_id: sourceOutputId,
  });
  return data.project;
}

/** All generated projects for a run (poll for status). */
export async function fimaListProjects(runId) {
  const { data } = await api.get(`/api/fima/runs/${runId}/projects`);
  return data.projects;
}

/** One project + its file tree. */
export async function fimaGetProject(projectId) {
  const { data } = await api.get(`/api/fima/projects/${projectId}`);
  return data; // { project, files }
}

/** Save the project to GitHub (create repo first time, PR after). */
export async function fimaPushProject(projectId) {
  const { data } = await api.post(`/api/fima/projects/${projectId}/push`);
  return data; // { status: "pushing", project_id }
}

export async function fimaDeleteProject(projectId) {
  const { data } = await api.delete(`/api/fima/projects/${projectId}`);
  return data;
}

/** URL to download a generated project as a .zip. */
export function fimaProjectDownloadUrl(projectId) {
  const base = api.defaults.baseURL || "";
  return `${base}/api/fima/projects/${projectId}/download`;
}

export default api;

// =============================================================================
// AI CONFIGURATION — providers, per-module routing, usage (/api/ai)
// =============================================================================
// Keys are verified, encrypted and stored once per provider on the backend;
// responses only ever carry masked keys.

export async function getAiOverview() {
  const { data } = await api.get("/api/ai/overview");
  return data; // { providers: {gemini, claude, claude_code, ollama}, modules, paused }
}

export async function saveGeminiKey(apiKey) {
  const { data } = await api.put("/api/ai/gemini/key", { api_key: apiKey });
  return data; // { ok, verified, masked_key, detail }
}

export async function removeGeminiKey() {
  const { data } = await api.delete("/api/ai/gemini/key");
  return data;
}

export async function testGemini() {
  const { data } = await api.post("/api/ai/gemini/test");
  return data; // { ok, detail, last_ok_at }
}

export async function testGeminiAudio(model) {
  const { data } = await api.post("/api/ai/gemini/test-audio", { model: model || null }, { timeout: 120000 });
  return data; // { ok, model, detail, duration_ms, error }
}

export async function getGeminiModels(refresh = false) {
  const { data } = await api.get("/api/ai/gemini/models", { params: { refresh } });
  return data; // { fetched_at, stale, models: [{ id, display_name, text, audio, free_quota, selectable }] }
}

export async function saveGeminiConfig(patch) {
  const { data } = await api.put("/api/ai/gemini/config", patch);
  return data; // gemini overview
}

export async function saveClaudeKey(apiKey) {
  const { data } = await api.put("/api/ai/claude/key", { api_key: apiKey });
  return data;
}

export async function removeClaudeKey() {
  const { data } = await api.delete("/api/ai/claude/key");
  return data;
}

export async function testClaude() {
  const { data } = await api.post("/api/ai/claude/test");
  return data;
}

export async function getClaudeModels() {
  const { data } = await api.get("/api/ai/claude/models");
  return data; // { live, models: [{ id, display_name }], detail? }
}

export async function getClaudeCodeStatus(refresh = false) {
  const { data } = await api.get("/api/ai/claude-code/status", { params: { refresh } });
  return data;
}

export async function saveClaudeCodeConfig(patch) {
  const { data } = await api.put("/api/ai/claude-code/config", patch);
  return data; // fresh status
}

export async function testClaudeCode(model) {
  const { data } = await api.post("/api/ai/claude-code/test", { model: model || null }, { timeout: 180000 });
  return data; // { ok, reply?, error?, duration_ms }
}

export async function saveAiModule(moduleId, patch) {
  const { data } = await api.put(`/api/ai/modules/${moduleId}`, patch);
  return data; // the module row
}

export async function getAiUsageDashboard(days = 30) {
  const { data } = await api.get("/api/ai/usage", { params: { days } });
  return data;
}

export async function getAiUsageHistory(params = {}) {
  const { data } = await api.get("/api/ai/usage/history", { params });
  return data; // { items, next_before_id }
}

/** Human message from an AI error response (the backend sends `detail`). */
export function aiErrorText(err, fallback = "Something went wrong.") {
  const d = err?.response?.data;
  if (typeof d?.detail === "string") return d.detail;
  if (Array.isArray(d?.detail)) return d.detail.map((x) => x.msg).join("; ");
  if (err?.code === "ECONNABORTED") return "The request timed out.";
  if (!err?.response) return "The backend isn't reachable.";
  return fallback;
}
