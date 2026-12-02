/**
 * EluInstnt — FreeZoner Conversations: filesystem store (main process)
 * ===================================================================
 * Local-first, unlimited storage for client conversations. Everything lives on
 * disk under `userData/freezoner/`, written and read ONLY here in the main
 * process. The renderer never touches Node or the filesystem; it talks to this
 * module exclusively through the IPC bridge in `freezoner-ipc.js` / `preload.cjs`.
 *
 * Layout:
 *   userData/freezoner/
 *     index.json                                  array of conversation summaries
 *     conversations/<id>/conversation.json        full thread (messages reference
 *                                                 image filenames, never inline bytes)
 *     conversations/<id>/images/<imageId>.<ext>   raw image bytes on disk
 *
 * No size cap: images are plain files, so 100+ across conversations is fine and
 * survives app restarts. Writes are atomic (temp file + rename) to avoid a
 * half-written index/thread on a crash.
 */

import { app } from 'electron';
import { promises as fsp } from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

// userData is only valid after app is ready, so resolve paths lazily.
function baseDir() {
  return path.join(app.getPath('userData'), 'freezoner');
}
function convDir(id) {
  return path.join(baseDir(), 'conversations', String(id));
}
function indexPath() {
  return path.join(baseDir(), 'index.json');
}

async function ensureBase() {
  await fsp.mkdir(path.join(baseDir(), 'conversations'), { recursive: true });
}

async function readJson(p, fallback) {
  try {
    return JSON.parse(await fsp.readFile(p, 'utf8'));
  } catch {
    return fallback;
  }
}

async function writeJsonAtomic(p, obj) {
  await fsp.mkdir(path.dirname(p), { recursive: true });
  const tmp = `${p}.${crypto.randomBytes(4).toString('hex')}.tmp`;
  await fsp.writeFile(tmp, JSON.stringify(obj, null, 2), 'utf8');
  await fsp.rename(tmp, p);
}

const EXT_BY_MIME = {
  'image/png': 'png',
  'image/jpeg': 'jpg',
  'image/jpg': 'jpg',
  'image/webp': 'webp',
  'image/gif': 'gif',
};
const MIME_BY_EXT = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif' };

function parseDataUrl(dataUrl) {
  const m = /^data:([^;]+);base64,(.*)$/s.exec(dataUrl || '');
  if (!m) throw new Error('Invalid image data URL');
  const mime = m[1].toLowerCase();
  return { mime, ext: EXT_BY_MIME[mime] || 'png', buf: Buffer.from(m[2], 'base64') };
}

// A short, human-scannable preview for the conversation list.
function previewOf(conv) {
  const msgs = conv.messages || [];
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i];
    if (m.role === 'client' && m.text) return String(m.text).slice(0, 140);
    if (m.role === 'assistant' && m.guidance?.clientReply) {
      return `You: ${String(m.guidance.clientReply).slice(0, 134)}`;
    }
  }
  return '';
}

export async function listConversations() {
  await ensureBase();
  const idx = await readJson(indexPath(), []);
  if (!Array.isArray(idx)) return [];
  return idx.slice().sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
}

export async function getConversation(id) {
  if (!id) return null;
  return readJson(path.join(convDir(id), 'conversation.json'), null);
}

export async function saveConversation(conv = {}) {
  await ensureBase();
  const now = Date.now();
  const id = conv.id || crypto.randomUUID();
  const existing = conv.id ? await getConversation(id) : null;
  const full = {
    ...conv,
    id,
    source: conv.source || existing?.source || 'upwork',
    name: (conv.name || existing?.name || 'Untitled client').trim() || 'Untitled client',
    createdAt: conv.createdAt || existing?.createdAt || now,
    updatedAt: now,
    messages: conv.messages || existing?.messages || [],
  };
  await writeJsonAtomic(path.join(convDir(id), 'conversation.json'), full);

  const idx = await readJson(indexPath(), []);
  const summary = {
    id,
    name: full.name,
    source: full.source,
    createdAt: full.createdAt,
    updatedAt: full.updatedAt,
    preview: previewOf(full),
  };
  const others = (Array.isArray(idx) ? idx : []).filter((e) => e.id !== id);
  await writeJsonAtomic(indexPath(), [summary, ...others]);
  return full;
}

export async function deleteConversation(id) {
  if (!id) return { ok: false };
  await fsp.rm(convDir(id), { recursive: true, force: true });
  const idx = await readJson(indexPath(), []);
  await writeJsonAtomic(indexPath(), (Array.isArray(idx) ? idx : []).filter((e) => e.id !== id));
  return { ok: true, id };
}

// Persist one image to disk and return a lightweight ref to store in a message.
export async function saveImage(convId, payload = {}) {
  if (!convId) throw new Error('saveImage: convId required');
  const { mime, ext, buf } = parseDataUrl(payload.dataUrl);
  const id = crypto.randomUUID();
  const dir = path.join(convDir(convId), 'images');
  await fsp.mkdir(dir, { recursive: true });
  await fsp.writeFile(path.join(dir, `${id}.${ext}`), buf);
  return { id, ext, mime, name: payload.name || null };
}

// Read one stored image back as a data URL for display in the renderer.
export async function loadImage(convId, imageId, ext) {
  if (!convId || !imageId) return null;
  const dir = path.join(convDir(convId), 'images');
  let file = ext ? `${imageId}.${ext}` : null;
  if (!file) {
    const files = await fsp.readdir(dir).catch(() => []);
    file = files.find((f) => f.startsWith(`${imageId}.`)) || null;
  }
  if (!file) return null;
  try {
    const buf = await fsp.readFile(path.join(dir, file));
    const e = file.split('.').pop().toLowerCase();
    const mime = MIME_BY_EXT[e] || 'image/png';
    return `data:${mime};base64,${buf.toString('base64')}`;
  } catch {
    return null;
  }
}
