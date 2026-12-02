// Unit tests for the verified .fig geometry decoders.
// Run: `node scripts/figVector.test.mjs`. Proves the public API
// (decodeCommandsBlob, decodeVectorNetworkBlob, synthesizeShape, isVectorLike)
// on synthetic blobs. The REAL .fig must still be confirmed by rendering it.
import { decodeCommandsBlob, decodeVectorNetworkBlob, synthesizeShape, isVectorLike } from "../src/lib/figVector.js";

let pass = 0, fail = 0;
const eq = (name, got, want) => {
  if (got === want) { pass++; console.log(`  ok  ${name}`); }
  else { fail++; console.log(`FAIL  ${name}\n       got:  ${got}\n       want: ${want}`); }
};

// build little-endian f32 command blobs
function blob(...cmds) {
  const buf = [];
  const f32 = (v) => { const b = new Uint8Array(4); new DataView(b.buffer).setFloat32(0, v, true); buf.push(...b); };
  for (const c of cmds) {
    if (c.op === "M") { buf.push(0x01); f32(c.x); f32(c.y); }
    else if (c.op === "L") { buf.push(0x02); f32(c.x); f32(c.y); }
    else if (c.op === "C") { buf.push(0x04); f32(c.x1); f32(c.y1); f32(c.x2); f32(c.y2); f32(c.x); f32(c.y); }
    else if (c.op === "Z") { buf.push(0x03); }
    else if (c.op === "SEP") { buf.push(0x00); }
  }
  return Uint8Array.from(buf);
}

console.log("commandsBlob:");
// REQUIRED: a known triangle proves the byte layout.
eq("triangle M 0 100 L 100 100 L 50 0 Z",
  decodeCommandsBlob(blob({ op: "M", x: 0, y: 100 }, { op: "L", x: 100, y: 100 }, { op: "L", x: 50, y: 0 }, { op: "Z" })),
  "M0 100 L100 100 L50 0 Z");
eq("cubic curve",
  decodeCommandsBlob(blob({ op: "M", x: 0, y: 0 }, { op: "C", x1: 0, y1: 10, x2: 10, y2: 20, x: 20, y: 20 })),
  "M0 0 C0 10 10 20 20 20");
eq("subpath separator (0x00) joins subpaths",
  decodeCommandsBlob(blob({ op: "M", x: 0, y: 0 }, { op: "L", x: 5, y: 5 }, { op: "Z" }, { op: "SEP" }, { op: "M", x: 9, y: 9 }, { op: "L", x: 1, y: 1 }, { op: "Z" })),
  "M0 0 L5 5 Z M9 9 L1 1 Z");
eq("unknown opcode stops cleanly",
  decodeCommandsBlob(Uint8Array.from([0x01, ...new Uint8Array(new Float32Array([1, 2]).buffer), 0x7f])),
  "M1 2");
eq("empty blob -> empty string", decodeCommandsBlob(new Uint8Array()), "");
eq("null blob -> empty string", decodeCommandsBlob(null), "");

console.log("vectorNetworkBlob:");
function vnBlob() {
  const buf = [];
  const u32 = (v) => { const b = new Uint8Array(4); new DataView(b.buffer).setUint32(0, v, true); buf.push(...b); };
  const f32 = (v) => { const b = new Uint8Array(4); new DataView(b.buffer).setFloat32(0, v, true); buf.push(...b); };
  u32(2); u32(1); u32(0);                 // vertexCount, segmentCount, regionCount
  u32(0); f32(0); f32(0);                 // vertex 0 (0,0)  [flags, x, y]
  u32(0); f32(40); f32(0);                // vertex 1 (40,0)
  u32(0); u32(0); f32(0); f32(0); u32(1); f32(0); f32(0); // segment v0->v1, no tangents
  return Uint8Array.from(buf);
}
eq("straight segment -> line", decodeVectorNetworkBlob(vnBlob()), "M0 0 L40 0");

console.log("synthesized shapes:");
eq("ellipse 100x100 (bezier)",
  synthesizeShape({ type: "ELLIPSE", size: { x: 100, y: 100 } }),
  "M50 0 C77.61 0 100 22.39 100 50 C100 77.61 77.61 100 50 100 C22.39 100 0 77.61 0 50 C0 22.39 22.39 0 50 0 Z");
eq("plain rect", synthesizeShape({ type: "RECTANGLE", size: { x: 20, y: 10 } }), "M0 0 L20 0 L20 10 L0 10 Z");
eq("line", synthesizeShape({ type: "LINE", size: { x: 30, y: 0 } }), "M0 0 L30 0");
eq("triangle polygon (count 3) starts at top", synthesizeShape({ type: "REGULAR_POLYGON", count: 3, size: { x: 100, y: 100 } }).startsWith("M50 0"), true);

console.log("gate:");
eq("isVectorLike VECTOR", isVectorLike({ type: "VECTOR" }), true);
eq("isVectorLike fillGeometry node", isVectorLike({ type: "RECTANGLE", fillGeometry: [{ commandsBlob: 0 }] }), true);
eq("isVectorLike plain frame", isVectorLike({ type: "FRAME" }), false);

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
