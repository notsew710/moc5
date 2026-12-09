// Check site/public/stream.js against Python: sha256 vectors, then containers
// that `python3 moc5_stream.py decompress` must rebuild byte for byte.
//
//   node site/check_stream.mjs
//   python3 moc5_stream.py decompress /tmp/site_text.moc5s /tmp/site_text.back
//   cmp /tmp/site_text.orig /tmp/site_text.back
import crypto from "node:crypto";
import { writeFileSync } from "node:fs";
import { Sha256, compressBlob, verifyBlob, toHex } from "./public/stream.js";

const fail = (msg) => { console.error("FAIL " + msg); process.exit(1); };

// 1. sha256 against node:crypto, including odd chunk splits.
for (const n of [0, 1, 55, 56, 57, 63, 64, 65, 119, 120, 1000, 100000]) {
  const buf = crypto.randomBytes(n);
  const one = toHex(new Sha256().update(new Uint8Array(buf)).digest());
  const want = crypto.createHash("sha256").update(buf).digest("hex");
  if (one !== want) fail("sha256 single-shot at " + n + " bytes");
  const s = new Sha256();
  for (let i = 0; i < n;) {
    const step = Math.min(1 + (i % 97), n - i);
    s.update(new Uint8Array(buf.subarray(i, i + step)));
    i += step;
  }
  if (toHex(s.digest()) !== want) fail("sha256 chunked at " + n + " bytes");
}
console.log("sha256: vectors ok");

// 2. A 3 MiB text container and a 2 MiB random one.
const line = Buffer.from("Omni's Core keeps one block in memory at a time. ");
const text = Buffer.concat(Array(70000).fill(line));
const cases = [["text", text], ["random", crypto.randomBytes(2 * 1024 * 1024)]];
for (const [label, buf] of cases) {
  const out = await compressBlob(new Blob([buf]));
  const check = await verifyBlob(out.blob, out.bytes, out.digest);
  const stream = Buffer.from(await out.blob.arrayBuffer());
  writeFileSync("/tmp/site_" + label + ".moc5s", stream);
  writeFileSync("/tmp/site_" + label + ".orig", buf);
  const want = crypto.createHash("sha256").update(buf).digest("hex");
  if (out.digest !== want) fail(label + ": digest is not the input digest");
  if (stream.subarray(0, 7).toString("latin1") !== "MOC5S1\n") fail(label + ": magic");
  console.log(label, buf.length, "->", out.packed, "bytes", JSON.stringify(out.blocks),
    "verify", check.ok, "blocks", check.blocks);
  if (!check.ok) fail(label + ": verify");
  // A damaged container must not pass.
  const bad = Buffer.from(stream);
  bad[Math.floor(bad.length / 2)] ^= 0xff;
  let threw = false;
  try { await verifyBlob(new Blob([bad]), out.bytes, out.digest); } catch { threw = true; }
  if (!threw) fail(label + ": a flipped byte still verified");
}
console.log("browser stream: ok");
