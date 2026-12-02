/**
 * zipWriter.js — minimal ZIP writer (STORE method, no compression). No deps.
 * Browser + Node. Packages a { path -> text|bytes } map into one .zip.
 */
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; }
  return t;
})();
function crc32(u8) { let c = 0xFFFFFFFF; for (let i = 0; i < u8.length; i++) c = CRC_TABLE[(c ^ u8[i]) & 0xFF] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; }
const enc = (s) => new TextEncoder().encode(s);

export function makeZip(files) {
  const w16 = (a, v) => a.push(v & 0xFF, (v >>> 8) & 0xFF);
  const w32 = (a, v) => a.push(v & 0xFF, (v >>> 8) & 0xFF, (v >>> 16) & 0xFF, (v >>> 24) & 0xFF);
  const chunks = [], entries = [];
  let offset = 0;
  for (const [name, content] of Object.entries(files)) {
    const data = typeof content === "string" ? enc(content) : content;
    const nameBytes = enc(name);
    const crc = crc32(data);
    const local = [];
    w32(local, 0x04034b50); w16(local, 20); w16(local, 0); w16(local, 0); w16(local, 0); w16(local, 0);
    w32(local, crc); w32(local, data.length); w32(local, data.length); w16(local, nameBytes.length); w16(local, 0);
    const lh = Uint8Array.from(local);
    entries.push({ nameBytes, crc, size: data.length, offset });
    chunks.push(lh, nameBytes, data);
    offset += lh.length + nameBytes.length + data.length;
  }
  const cdStart = offset; let cdSize = 0;
  for (const e of entries) {
    const h = [];
    w32(h, 0x02014b50); w16(h, 20); w16(h, 20); w16(h, 0); w16(h, 0); w16(h, 0); w16(h, 0);
    w32(h, e.crc); w32(h, e.size); w32(h, e.size); w16(h, e.nameBytes.length); w16(h, 0); w16(h, 0); w16(h, 0); w16(h, 0); w32(h, 0); w32(h, e.offset);
    const ch = Uint8Array.from(h);
    chunks.push(ch, e.nameBytes); cdSize += ch.length + e.nameBytes.length;
  }
  const eocd = [];
  w32(eocd, 0x06054b50); w16(eocd, 0); w16(eocd, 0); w16(eocd, entries.length); w16(eocd, entries.length); w32(eocd, cdSize); w32(eocd, cdStart); w16(eocd, 0);
  chunks.push(Uint8Array.from(eocd));
  const total = chunks.reduce((a, c) => a + c.length, 0);
  const out = new Uint8Array(total); let p = 0;
  for (const c of chunks) { out.set(c, p); p += c.length; }
  return out;
}
