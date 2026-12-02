/**
 * EluInstnt — FreeZoner Conversations: AI settings (main process)
 * ==============================================================
 * Stores the chosen AI backend + per-provider model, and (optionally) the API
 * keys. Keys live ONLY here in the main process: read from process.env first,
 * then from this file. `getSettings()` (the renderer-facing shape) never returns
 * key VALUES, only booleans for whether a key is present, so no secret ever
 * crosses the IPC bridge or lands in the renderer bundle.
 */

import { app } from 'electron';
import { promises as fsp } from 'node:fs';
import path from 'node:path';

function file() {
  return path.join(app.getPath('userData'), 'freezoner', 'settings.json');
}

const PROVIDERS = ['claude-code', 'anthropic', 'openai'];
const DEFAULT_MODELS = {
  'claude-code': 'claude-opus-4-8',
  anthropic: 'claude-opus-4-8',
  openai: 'gpt-5.5',
};

async function readAll() {
  try {
    return JSON.parse(await fsp.readFile(file(), 'utf8'));
  } catch {
    return {};
  }
}

async function writeAll(obj) {
  await fsp.mkdir(path.dirname(file()), { recursive: true });
  await fsp.writeFile(file(), JSON.stringify(obj, null, 2), 'utf8');
}

// Full settings incl. secrets — main-process use only (never sent to renderer).
export async function getSettingsRaw() {
  const s = await readAll();
  const provider = PROVIDERS.includes(s.provider) ? s.provider : 'claude-code';
  const models = { ...DEFAULT_MODELS, ...(s.models || {}) };
  return {
    provider,
    model: models[provider] || DEFAULT_MODELS[provider],
    models,
    anthropicKey: (process.env.ANTHROPIC_API_KEY || s.anthropicKey || '').trim(),
    openAiKey: (process.env.OPENAI_API_KEY || s.openAiKey || '').trim(),
    claudeBinPath: (s.claudeBinPath || process.env.CLAUDE_BIN || '').trim(),
  };
}

// Renderer-safe shape: no key values, just presence flags.
export async function getSettings() {
  const r = await getSettingsRaw();
  return {
    provider: r.provider,
    model: r.model,
    models: r.models,
    defaults: DEFAULT_MODELS,
    hasAnthropicKey: !!r.anthropicKey,
    hasOpenAiKey: !!r.openAiKey,
    claudeBinPath: r.claudeBinPath || null,
  };
}

export async function setSettings(patch = {}) {
  const s = await readAll();
  if (PROVIDERS.includes(patch.provider)) s.provider = patch.provider;
  if (typeof patch.model === 'string' && patch.model.trim()) {
    const prov = PROVIDERS.includes(patch.provider) ? patch.provider : (s.provider || 'claude-code');
    s.models = { ...(s.models || {}), [prov]: patch.model.trim() };
  }
  if (typeof patch.anthropicKey === 'string') s.anthropicKey = patch.anthropicKey.trim();
  if (typeof patch.openAiKey === 'string') s.openAiKey = patch.openAiKey.trim();
  if (typeof patch.claudeBinPath === 'string') s.claudeBinPath = patch.claudeBinPath.trim();
  await writeAll(s);
  return getSettings();
}
