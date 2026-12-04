/**
 * EluInstnt — Provider API key panel
 * ====================================
 * Compact API-key + connection-test panel for a cloud provider (claude|gemini).
 * Reuses the app-wide, encrypted key endpoints — the key set here is the key
 * every task using that provider will use. Used by Settings and by screens
 * that need a key to work (e.g. Pronunciation → Gemini).
 *
 * onSaved — optional; called after the key is saved or tested, so the host
 * screen can re-check whether it's ready.
 */

import { useCallback, useEffect, useState } from "react";
import { AlertCircle, CheckCircle, KeyRound } from "lucide-react";
import { getProviderConnection, setProviderApiKey } from "../api/client.js";

export default function ProviderKeyPanel({ provider, onSaved }) {
  const label = provider === "gemini" ? "Gemini API key" : "Claude API key";
  const placeholder = provider === "gemini" ? "AIza..." : "sk-ant-...";
  const [status, setStatus] = useState(null);
  const [keyInput, setKeyInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await getProviderConnection(provider, false));
      setError(null);
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to read status");
    }
  }, [provider]);

  useEffect(() => {
    setKeyInput("");
    refresh();
  }, [refresh]);

  const saveKey = async () => {
    setSaving(true);
    setError(null);
    try {
      await setProviderApiKey(provider, keyInput.trim());
      setKeyInput("");
      await refresh();
      onSaved?.();
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Failed to save key");
    } finally {
      setSaving(false);
    }
  };

  const testConnection = async () => {
    setTesting(true);
    setError(null);
    try {
      setStatus(await getProviderConnection(provider, true));
      onSaved?.();
    } catch (e) {
      setError(e.response?.data?.detail || e.message || "Connection test failed");
    } finally {
      setTesting(false);
    }
  };

  const connected = !!status?.connected;
  const badgeColor = connected
    ? "var(--color-accent-green)"
    : status?.has_key
      ? "var(--color-accent-amber)"
      : "var(--color-text-muted)";
  const badgeText = connected ? "Connected" : status?.has_key ? "Key set" : "No key";

  return (
    <div
      style={{
        marginTop: 10,
        padding: "12px",
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-100)",
        border: "1px solid var(--color-surface-300)",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <KeyRound size={14} style={{ color: "var(--color-brand-500)" }} />
        <span style={{ fontSize: 13, fontWeight: 600, color: "var(--color-text-primary)" }}>
          {label}
        </span>
        <span
          style={{
            marginLeft: "auto",
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
            padding: "2px 10px",
            borderRadius: 999,
            fontSize: 11,
            fontWeight: 600,
            color: badgeColor,
            background: "var(--color-surface-200)",
            border: "1px solid var(--color-surface-300)",
          }}
        >
          <span style={{ width: 6, height: 6, borderRadius: "50%", background: badgeColor }} />
          {badgeText}
        </span>
      </div>

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <input
          className="input"
          type="password"
          value={keyInput}
          onChange={(e) => setKeyInput(e.target.value)}
          placeholder={status?.has_key ? "•••••••••• (set — type to replace)" : placeholder}
          style={{ flex: 1, minWidth: 220 }}
        />
        <button type="button" className="btn btn-primary" onClick={saveKey} disabled={saving}>
          {saving ? "Saving…" : "Save key"}
        </button>
        <button type="button" className="btn btn-secondary" onClick={testConnection} disabled={testing || !status?.has_key}>
          {testing ? "Testing…" : "Test connection"}
        </button>
      </div>

      {status?.detail && (
        <span
          style={{
            fontSize: 12,
            color: connected ? "var(--color-accent-green)" : "var(--color-text-secondary)",
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
          }}
        >
          {connected && <CheckCircle size={14} />}
          {status.detail}
        </span>
      )}
      {error && (
        <span style={{ fontSize: 12, color: "var(--color-accent-red)", display: "inline-flex", gap: 5, alignItems: "center" }}>
          <AlertCircle size={14} /> {error}
        </span>
      )}
      <span style={{ fontSize: 11, color: "var(--color-text-muted)" }}>
        Stored encrypted in the app database, used app-wide. Leave blank and save to clear.
      </span>
    </div>
  );
}
