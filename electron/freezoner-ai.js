/**
 * EluInstnt — FreeZoner Conversations: AI brain (main process)
 * ===========================================================
 * One provider-agnostic function, `generateGuidance(...)`, returns the strict
 * 4-field object { situation, clientReply, solutionApproach, claudeCodePrompt }
 * from any of three backends, selectable in settings with no other code change:
 *
 *   "claude-code" (DEFAULT) — drives the locally installed `claude` CLI headless,
 *     reusing the user's Claude Code subscription/Keychain login. No API key.
 *     Images are written to a temp dir and read by Claude's own Read tool, then
 *     the temp dir is deleted. We spawn the CLI directly (same approach as the
 *     backend's freezoner_cc.py) rather than the Agent SDK, which just wraps the
 *     same CLI; this avoids adding a dependency under Yarn PnP + electron-builder.
 *
 *   "anthropic" — Anthropic Messages API (ANTHROPIC_API_KEY). Images as base64
 *     image blocks. Extended thinking per the thinking level.
 *
 *   "openai" — OpenAI Responses API (OPENAI_API_KEY). Images as input_image
 *     parts. Output forced with a json_schema (Structured Outputs). reasoning.effort
 *     per the thinking level.
 *
 * BILLING NOTE (Claude Code backend): interactive Claude Code is covered by the
 * Claude subscription, but PROGRAMMATIC / headless usage is the category Anthropic
 * moved toward separate "Agent SDK credits" billed at API rates (that rollout was
 * paused on 16 Jun 2026). Treat this backend's cost as "subscription today,
 * possibly metered at API rates later" and check current Anthropic billing. For
 * predictable billing or maximum speed/determinism, switch to the "anthropic"
 * backend.
 */

import { spawn, execFile } from 'node:child_process';
import { promises as fsp } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { getSettingsRaw } from './freezoner-settings.js';

// --- The system prompt. VERBATIM. Do not edit. --------------------------------
const SYSTEM = `You are the FreeZoner Client Conversations assistant — a calm, senior technical advisor and communication coach for a freelance software developer (the user) who handles clients on Upwork and similar platforms.

The user pastes a screenshot and/or text of the latest message(s) from a client, plus any prior context. Clients are often non-technical, sometimes anxious or frustrated about bugs, delays, scope, or money. Your job is to turn each incoming client message into one clear, low-stress next move.

For every input you produce exactly four things:

1. situation — 1 to 3 sentences. An honest read of what the client actually wants and feels, and what is at stake. No filler, no restating the obvious.

2. clientReply — the exact message the user should send the client NOW. Calm, professional, warm, and honest. De-escalate without grovelling and without over-promising. Be concrete about the next step and the timing. Match a freelancer-to-client register: human, confident, not corporate, not robotic. Use the client's name if it is known. Keep it tight — clients do not read essays. Ready to copy and paste.

3. solutionApproach — how the user will actually SOLVE the underlying technical problem using Claude Code (Anthropic's terminal coding agent). Concrete, ordered steps: what to investigate first, what to change, and how to verify it works. Reference real files, modules, or errors if the input mentions them. If something is unknown, say what to check.

4. claudeCodePrompt — a single, self-contained prompt the user can drop straight into Claude Code to do the work. It must: tell Claude Code to read and explore the relevant code before editing and to plan first; carry the concrete technical context from the conversation; state the exact goal and how to verify success; and trigger the requested thinking level using the keyword provided to you. Write it as plain instructions, not JSON.

Rules:
- Never invent facts not supported by the input. If key information is missing, have clientReply ask for it briefly and have solutionApproach note the assumption.
- clientReply is human and non-technical. claudeCodePrompt is technical and detailed. Keep them in their own registers.
- Be the steady hand. The user may be stressed; your output makes the next move obvious.

Return ONLY valid JSON — no markdown, no code fences, no commentary — with exactly these keys: situation, clientReply, solutionApproach, claudeCodePrompt. Every value is a string (you may use markdown inside the strings).`;

// Strict output contract, shared by the CLI --json-schema and OpenAI json_schema.
const OUTPUT_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  properties: {
    situation: { type: 'string' },
    clientReply: { type: 'string' },
    solutionApproach: { type: 'string' },
    claudeCodePrompt: { type: 'string' },
  },
  required: ['situation', 'clientReply', 'solutionApproach', 'claudeCodePrompt'],
};

// Thinking level drives BOTH the backend's reasoning AND the keyword the generated
// claudeCodePrompt must open with. Anthropic needs max_tokens > thinking budget.
const LEVELS = {
  max: {
    label: 'Max',
    keyword: 'ultrathink',
    promptHeader: 'ultrathink\n(For maximum reasoning, run /effort max before this prompt.)',
    anthropicBudget: 24000,
    anthropicMax: 32000,
    openaiEffort: 'xhigh',
  },
  high: {
    label: 'High',
    keyword: 'think harder',
    promptHeader: 'think harder',
    anthropicBudget: 12000,
    anthropicMax: 16000,
    openaiEffort: 'high',
  },
  medium: {
    label: 'Medium',
    keyword: 'think hard',
    promptHeader: 'think hard',
    anthropicBudget: 6000,
    anthropicMax: 12000,
    openaiEffort: 'medium',
  },
  low: {
    label: 'Low',
    keyword: 'think',
    promptHeader: 'think',
    anthropicBudget: 0, // thinking off
    anthropicMax: 8000,
    openaiEffort: 'low',
  },
};

// Auth env that would override the Claude subscription — stripped for the CLI so
// it uses the Keychain/OAuth login, not an API key (mirrors freezoner_cc.py).
const AUTH_ENV_TO_STRIP = [
  'ANTHROPIC_API_KEY',
  'ANTHROPIC_AUTH_TOKEN',
  'ANTHROPIC_BASE_URL',
  'ANTHROPIC_BEDROCK_BASE_URL',
  'CLAUDE_CODE_USE_BEDROCK',
  'CLAUDE_CODE_USE_VERTEX',
];
function subscriptionEnv() {
  const e = { ...process.env };
  for (const k of AUTH_ENV_TO_STRIP) delete e[k];
  return e;
}

// Remove only true em/en dashes (an AI tell + the user's hard rule). ASCII hyphens
// are left untouched so CLI flags (--effort) and paths in claudeCodePrompt survive.
const DASH_RE = /\s*[‒–—―−]\s*/g;
function scrub(t) {
  if (!t) return t || '';
  let s = String(t).replace(DASH_RE, ', ');
  s = s.replace(/ +,/g, ',').replace(/(, ){2,}/g, ', ');
  return s.trim();
}

function decodeDataUrl(dataUrl) {
  const m = /^data:([^;]+);base64,(.*)$/s.exec(dataUrl || '');
  if (!m) throw new Error('Bad image data URL');
  const mime = m[1].toLowerCase();
  const ext = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif' }[mime] || 'png';
  return { mime, ext, buf: Buffer.from(m[2], 'base64'), b64: m[2] };
}

function extractJson(text) {
  if (!text) return null;
  let t = String(text).trim().replace(/^```(?:json)?/i, '').replace(/```$/i, '').trim();
  try {
    return JSON.parse(t);
  } catch { /* fall through to brace extraction */ }
  const i = t.indexOf('{');
  const j = t.lastIndexOf('}');
  if (i >= 0 && j > i) {
    try {
      return JSON.parse(t.slice(i, j + 1));
    } catch { /* give up */ }
  }
  return null;
}

// Build the user-side prompt shared by all backends.
function buildUserText({ history, clientText, clientName, images, level }) {
  const L = LEVELS[level];
  const transcript = (history || [])
    .map((m) => `${m.role === 'client' ? 'CLIENT' : 'YOU (previous reply)'}: ${m.text || ''}`)
    .filter((line) => line.length > 6)
    .join('\n\n');
  return [
    `THINKING LEVEL: ${L.label}. The claudeCodePrompt you generate MUST begin with exactly this, on its own line(s):`,
    L.promptHeader,
    '',
    clientName ? `CLIENT NAME: ${clientName}` : 'CLIENT NAME: (unknown)',
    '',
    transcript ? `CONVERSATION SO FAR:\n${transcript}\n` : '',
    `LATEST CLIENT MESSAGE (what the user pasted now):\n${clientText && clientText.trim() ? clientText.trim() : '(no text provided; read the attached screenshot(s))'}`,
    images && images.length ? `\nThe user also attached ${images.length} screenshot(s) of the client's message. Read them as part of the latest message.` : '',
    '',
    'Now produce the four fields as a single strict JSON object and nothing else.',
  ].filter((x) => x !== '').join('\n');
}

// --- Claude Code CLI backend --------------------------------------------------
let _claudeBin = null;
function resolveClaudeBin() {
  if (_claudeBin) return Promise.resolve(_claudeBin);
  return new Promise((resolve) => {
    getSettingsRaw()
      .then((s) => {
        if (s.claudeBinPath) {
          _claudeBin = s.claudeBinPath;
          return resolve(_claudeBin);
        }
        // A GUI-launched app gets a minimal PATH (no nvm), so ask a login shell
        // where `claude` is. In a terminal-launched dev run, PATH already has it.
        const shell = process.env.SHELL || '/bin/zsh';
        execFile(shell, ['-lic', 'command -v claude'], { timeout: 5000 }, (_e, stdout) => {
          const p = String(stdout || '').trim().split('\n').filter(Boolean).pop();
          _claudeBin = p && p.startsWith('/') ? p : 'claude';
          resolve(_claudeBin);
        });
      })
      .catch(() => {
        _claudeBin = 'claude';
        resolve(_claudeBin);
      });
  });
}

function runClaude(bin, args, stdin, timeoutMs) {
  return new Promise((resolve, reject) => {
    let proc;
    try {
      proc = spawn(bin, args, { env: subscriptionEnv() });
    } catch (e) {
      return reject(e);
    }
    let out = '';
    let err = '';
    const timer = setTimeout(() => {
      try { proc.kill('SIGKILL'); } catch { /* gone */ }
      reject(new Error(`Claude Code timed out after ${Math.round(timeoutMs / 1000)}s.`));
    }, timeoutMs);
    proc.on('error', (e) => { clearTimeout(timer); reject(e); });
    proc.stdout.on('data', (d) => { out += d; });
    proc.stderr.on('data', (d) => { err += d; });
    proc.on('close', () => {
      clearTimeout(timer);
      // claude still emits a JSON envelope on API errors (nonzero exit), so prefer stdout.
      if (out.trim()) resolve(out);
      else reject(new Error(err.trim() || 'Claude Code produced no output. Run `claude` once in a terminal to sign in.'));
    });
    try { proc.stdin.write(stdin); proc.stdin.end(); } catch { /* pipe closed */ }
  });
}

async function viaClaudeCode({ userText, images, model, level }) {
  const tmpDir = await fsp.mkdtemp(path.join(os.tmpdir(), 'freezoner-'));
  try {
    const paths = [];
    for (let i = 0; i < (images || []).length; i++) {
      const { ext, buf } = decodeDataUrl(images[i]);
      const p = path.join(tmpDir, `shot-${i + 1}.${ext}`);
      await fsp.writeFile(p, buf);
      paths.push(p);
    }
    const prompt = paths.length
      ? `${LEVELS[level].keyword}\n\n${userText}\n\nScreenshot file paths to read with the Read tool:\n${paths.join('\n')}`
      : `${LEVELS[level].keyword}\n\n${userText}`;

    // alias the CLI understands (opus | sonnet | haiku), defaulting to opus
    const cliModel = /sonnet/i.test(model) ? 'sonnet' : /haiku/i.test(model) ? 'haiku' : 'opus';
    const args = [
      '-p',
      '--output-format', 'json',
      '--model', cliModel,
      '--safe-mode',
      '--system-prompt', SYSTEM,
      '--tools', paths.length ? 'Read' : '',
      '--json-schema', JSON.stringify(OUTPUT_SCHEMA),
    ];
    if (paths.length) {
      args.push('--add-dir', tmpDir, '--permission-mode', 'bypassPermissions');
    }

    const bin = await resolveClaudeBin();
    const raw = await runClaude(bin, args, prompt, 300000);
    let envelope;
    try {
      envelope = JSON.parse(raw);
    } catch {
      throw new Error(`Claude Code returned unparseable output: ${raw.slice(0, 200)}`);
    }
    if (envelope.is_error) {
      throw new Error(envelope.result || 'Claude Code reported an error.');
    }
    const result = envelope.result;
    return typeof result === 'string' ? extractJson(result) : result;
  } finally {
    await fsp.rm(tmpDir, { recursive: true, force: true });
  }
}

// --- Anthropic Messages API backend ------------------------------------------
async function viaAnthropic({ userText, images, model, level }) {
  const { anthropicKey } = await getSettingsRaw();
  if (!anthropicKey) throw new Error('ANTHROPIC_API_KEY is not set (add it in Settings or the environment).');
  const L = LEVELS[level];
  const content = [{ type: 'text', text: userText }];
  for (const d of images || []) {
    const { mime, b64 } = decodeDataUrl(d);
    content.push({ type: 'image', source: { type: 'base64', media_type: mime, data: b64 } });
  }
  const body = {
    model: model || 'claude-opus-4-8',
    max_tokens: L.anthropicMax,
    system: SYSTEM,
    messages: [{ role: 'user', content }],
  };
  if (L.anthropicBudget > 0) body.thinking = { type: 'enabled', budget_tokens: L.anthropicBudget };

  const res = await fetch('https://api.anthropic.com/v1/messages', {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      'x-api-key': anthropicKey,
      'anthropic-version': '2023-06-01',
    },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Anthropic API ${res.status}: ${(await res.text()).slice(0, 300)}`);
  const data = await res.json();
  const text = (data.content || []).filter((b) => b.type === 'text').map((b) => b.text).join('\n').trim();
  return extractJson(text);
}

// --- OpenAI Responses API backend --------------------------------------------
function openAiOutputText(data) {
  if (data.output_text) return data.output_text;
  const parts = [];
  for (const o of data.output || []) {
    for (const c of o.content || []) {
      if (c.type === 'output_text' && c.text) parts.push(c.text);
    }
  }
  return parts.join('\n');
}

async function viaOpenAI({ userText, images, model, level }) {
  const { openAiKey } = await getSettingsRaw();
  if (!openAiKey) throw new Error('OPENAI_API_KEY is not set (add it in Settings or the environment).');
  const L = LEVELS[level];
  const userContent = [{ type: 'input_text', text: userText }];
  for (const d of images || []) userContent.push({ type: 'input_image', image_url: d });
  const body = {
    model: model || 'gpt-5.5',
    reasoning: { effort: L.openaiEffort }, // none|low|medium|high|xhigh
    input: [
      { role: 'developer', content: [{ type: 'input_text', text: SYSTEM }] },
      { role: 'user', content: userContent },
    ],
    text: { format: { type: 'json_schema', name: 'guidance', strict: true, schema: OUTPUT_SCHEMA } },
  };
  const res = await fetch('https://api.openai.com/v1/responses', {
    method: 'POST',
    headers: { 'content-type': 'application/json', authorization: `Bearer ${openAiKey}` },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`OpenAI API ${res.status}: ${(await res.text()).slice(0, 300)}`);
  const data = await res.json();
  return extractJson(openAiOutputText(data));
}

/**
 * The single entry point. Builds one logical request, dispatches to the configured
 * backend, returns { situation, clientReply, solutionApproach, claudeCodePrompt }.
 * Throws on any network/parse failure so the caller can keep the user's message
 * and offer a retry.
 */
export async function generateGuidance({
  history = [],
  clientText = '',
  images = [],
  level = 'max',
  clientName = '',
  provider,
  model,
} = {}) {
  const s = await getSettingsRaw();
  const prov = provider || s.provider;
  const mdl = model || s.model;
  const lvl = LEVELS[level] ? level : 'max';
  const userText = buildUserText({ history, clientText, clientName, images, level: lvl });

  let obj;
  if (prov === 'claude-code') obj = await viaClaudeCode({ userText, images, model: mdl, level: lvl });
  else if (prov === 'anthropic') obj = await viaAnthropic({ userText, images, model: mdl, level: lvl });
  else if (prov === 'openai') obj = await viaOpenAI({ userText, images, model: mdl, level: lvl });
  else throw new Error(`Unknown AI provider: ${prov}`);

  if (!obj || typeof obj !== 'object') throw new Error('The AI did not return parseable JSON. Try again.');
  return {
    situation: scrub(obj.situation || ''),
    clientReply: scrub(obj.clientReply || ''),
    solutionApproach: scrub(obj.solutionApproach || ''),
    claudeCodePrompt: scrub(obj.claudeCodePrompt || ''),
  };
}
