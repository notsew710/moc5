// MOC 5.0 block stream, written in the browser.
//
// The container is the one moc5_stream.py writes: magic "MOC5S1\n", a block
// size, records of stored or deflate bytes, and a trailer with the input length
// and its SHA-256.  Only deflate blocks are written here, because the MOC 5.0
// search needs the Python engine and minutes per 150 KB.
//
// Every block is independent, so a damaged or shortened file stops at the first
// bad record, and the trailer hash catches the rest.

export const MAGIC = new Uint8Array([0x4d, 0x4f, 0x43, 0x35, 0x53, 0x31, 0x0a]);
export const BLOCK = 1 << 20;
export const BIG_BLOCK = 4 << 20;   // fewer calls per block on a very large file
export const BLOCK_MAX = 64 << 20;  // verifyBlob refuses a larger declared block
export const TAG_STORED = 0;
export const TAG_DEFLATE = 1;
export const TAG_END = 0xff;

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
  0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
  0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
  0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
  0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
  0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
  0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
  0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
  0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
]);

export function toHex(bytes) {
  let out = "";
  for (const b of bytes) out += (b < 16 ? "0" : "") + b.toString(16);
  return out;
}

// Incremental SHA-256, so a large file is hashed block by block.
export class Sha256 {
  constructor() {
    this.h = new Uint32Array([
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19
    ]);
    this.buf = new Uint8Array(64);
    this.used = 0;
    this.total = 0;
    this.w = new Uint32Array(64);
  }
  update(bytes) {
    this.total += bytes.length;
    let i = 0;
    if (this.used) {
      const take = Math.min(64 - this.used, bytes.length);
      this.buf.set(bytes.subarray(0, take), this.used);
      this.used += take;
      i = take;
      if (this.used === 64) {
        this.block(this.buf, 0);
        this.used = 0;
      }
    }
    for (; i + 64 <= bytes.length; i += 64) this.block(bytes, i);
    if (i < bytes.length) {
      this.buf.set(bytes.subarray(i), 0);
      this.used = bytes.length - i;
    }
    return this;
  }
  block(b, o) {
    const w = this.w;
    for (let i = 0; i < 16; i++) {
      const j = o + i * 4;
      w[i] = ((b[j] << 24) | (b[j + 1] << 16) | (b[j + 2] << 8) | b[j + 3]) >>> 0;
    }
    for (let i = 16; i < 64; i++) {
      const x = w[i - 15], y = w[i - 2];
      const s0 = ((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3);
      const s1 = ((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    const h = this.h;
    let a = h[0], b2 = h[1], c = h[2], d = h[3];
    let e = h[4], f = h[5], g = h[6], hh = h[7];
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^
        ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const t1 = (hh + S1 + ch + K[i] + w[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^
        ((a >>> 22) | (a << 10));
      const maj = (a & b2) ^ (a & c) ^ (b2 & c);
      const t2 = (S0 + maj) >>> 0;
      hh = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b2; b2 = a; a = (t1 + t2) >>> 0;
    }
    h[0] = (h[0] + a) >>> 0;
    h[1] = (h[1] + b2) >>> 0;
    h[2] = (h[2] + c) >>> 0;
    h[3] = (h[3] + d) >>> 0;
    h[4] = (h[4] + e) >>> 0;
    h[5] = (h[5] + f) >>> 0;
    h[6] = (h[6] + g) >>> 0;
    h[7] = (h[7] + hh) >>> 0;
  }
  digest() {
    const bits = this.total * 8;
    const padLen = this.used < 56 ? 56 - this.used : 120 - this.used;
    const tail = new Uint8Array(padLen + 8);
    tail[0] = 0x80;
    const view = new DataView(tail.buffer);
    view.setUint32(tail.length - 8, Math.floor(bits / 0x100000000), false);
    view.setUint32(tail.length - 4, bits >>> 0, false);
    this.update(tail);
    const out = new Uint8Array(32);
    const dv = new DataView(out.buffer);
    for (let i = 0; i < 8; i++) dv.setUint32(i * 4, this.h[i], false);
    return out;
  }
}

export function sha256Hex(bytes) {
  return toHex(new Sha256().update(bytes).digest());
}

async function deflate(bytes) {
  const cs = new CompressionStream("deflate");
  const writer = cs.writable.getWriter();
  const feed = writer.write(bytes).then(() => writer.close());
  const out = new Uint8Array(await new Response(cs.readable).arrayBuffer());
  await feed;
  return out;
}

async function inflate(bytes) {
  const ds = new DecompressionStream("deflate");
  const writer = ds.writable.getWriter();
  const feed = writer.write(bytes).then(() => writer.close());
  feed.catch(() => {}); // the read below carries the error
  const out = new Uint8Array(await new Response(ds.readable).arrayBuffer());
  await feed;
  return out;
}

// One block up to 4 MiB, so a medium file is deflated as one stream and the
// ratio is the browser's own deflate.  Above that, 1 MiB blocks keep one block
// of memory in use; above 256 MiB the per-block call cost adds up and the block
// grows.  A smaller block can only lose matches across its boundary.
export function blockFor(size) {
  if (size <= (4 << 20)) return Math.max(1024, size);
  return size > (256 << 20) ? BIG_BLOCK : BLOCK;
}

// Compress a Blob (or File) into a MOC5S1 container, writing each block to a
// sink as it is made.  `sink.write(bytes)` may return a promise, so the sink
// can be a file on disk: then nothing bigger than one block is ever held.
export async function compressToSink(blob, sink, { onProgress, block = blockFor(blob.size) } = {}) {
  if (block < 1024) throw new Error("block size must be at least 1024 bytes");
  if (block > BLOCK_MAX) throw new Error("block size must be at most " + fmtBytes(BLOCK_MAX));
  const total = blob.size;
  const head = new Uint8Array(15);
  head.set(MAGIC, 0);
  const hv = new DataView(head.buffer);
  hv.setUint32(7, block, true);
  hv.setUint32(11, 0, true);
  await sink.write(head);
  let written = head.length;
  const digest = new Sha256();
  const counts = { stored: 0, deflate: 0 };
  const t0 = performance.now();
  let done = 0;
  while (done < total) {
    const end = Math.min(done + block, total);
    const raw = new Uint8Array(await blob.slice(done, end).arrayBuffer());
    digest.update(raw);
    let body = await deflate(raw);
    let tag = TAG_DEFLATE;
    if (body.length >= raw.length) {
      body = raw;
      tag = TAG_STORED;
    }
    if (tag === TAG_STORED) counts.stored++;
    else counts.deflate++;
    const rec = new Uint8Array(5);
    rec[0] = tag;
    new DataView(rec.buffer).setUint32(1, body.length, true);
    await sink.write(rec);
    await sink.write(body);
    written += rec.length + body.length;
    done = end;
    // A false return from onProgress is the caller's stop: the container is
    // incomplete, so this must throw rather than return a short stream.
    if (onProgress && onProgress(done, total, t0) === false) {
      throw new Error("stopped");
    }
  }
  const sum = digest.digest();
  const trailer = new Uint8Array(45);
  trailer[0] = TAG_END;
  const tv = new DataView(trailer.buffer);
  tv.setUint32(1, 0, true);
  tv.setBigUint64(5, BigInt(total), true);
  trailer.set(sum, 13);
  await sink.write(trailer);
  written += trailer.length;
  return {
    bytes: total,
    packed: written,
    ms: performance.now() - t0,
    blocks: counts,
    digest: toHex(sum)
  };
}

function fmtBytes(n) {
  if (n < 1048576) return n + " B";
  if (n < 1073741824) return (n / 1048576).toFixed(0) + " MiB";
  return (n / 1073741824).toFixed(1) + " GiB";
}

// The same stream, kept in memory.  Only for files whose container fits.
export async function compressBlob(blob, { onProgress, block = blockFor(blob.size) } = {}) {
  const parts = [];
  const out = await compressToSink(blob, {
    write(bytes) { parts.push(bytes); }
  }, { onProgress, block });
  return { ...out, blob: new Blob(parts, { type: "application/octet-stream" }) };
}

// The same stream, written straight to a file the user chose: 200 GB needs as
// much disk as the container takes, and one block of memory.
export async function compressToHandle(blob, handle, opts = {}) {
  const writable = await handle.createWritable();
  try {
    const out = await compressToSink(blob, {
      write: bytes => writable.write(bytes)
    }, opts);
    await writable.close();
    return out;
  } catch (error) {
    try { await writable.abort(); } catch (ignored) { /* already closed */ }
    throw error;
  }
}

// Decode a container and check it against the input it claims to hold.
export async function verifyBlob(container, expectBytes, expectDigest, { onProgress } = {}) {
  const t0 = performance.now();
  const head = new Uint8Array(await container.slice(0, 15).arrayBuffer());
  if (head.length !== 15) throw new Error("container header is short");
  for (let i = 0; i < MAGIC.length; i++) {
    if (head[i] !== MAGIC[i]) throw new Error("not a MOC5S1 stream");
  }
  const hv = new DataView(head.buffer);
  const block = hv.getUint32(7, true);
  if (block < 1024 || block > (1 << 26)) {
    throw new Error("bad block size in the header");
  }
  const digest = new Sha256();
  let pos = 15, total = 0, blocks = 0;
  for (;;) {
    if (pos + 5 > container.size) {
      throw new Error("truncated record header after " + total + " bytes");
    }
    const rec = new Uint8Array(await container.slice(pos, pos + 5).arrayBuffer());
    const tag = rec[0];
    const len = new DataView(rec.buffer).getUint32(1, true);
    pos += 5;
    if (tag === TAG_END) {
      if (len !== 0) throw new Error("bad trailer tag");
      const tail = new Uint8Array(await container.slice(pos, pos + 40).arrayBuffer());
      if (tail.length !== 40) throw new Error("truncated trailer");
      const n = Number(new DataView(tail.buffer).getBigUint64(0, true));
      if (n !== total) {
        throw new Error("stream declares " + n + " bytes, decoded " + total);
      }
      if (total !== expectBytes) throw new Error("decoded length differs from the input");
      if (toHex(digest.digest()) !== expectDigest) {
        throw new Error("sha256 of the rebuilt bytes differs from the input");
      }
      return { ok: true, bytes: total, blocks, ms: performance.now() - t0 };
    }
    if (tag !== TAG_STORED && tag !== TAG_DEFLATE) {
      throw new Error("unknown record tag " + tag);
    }
    if (len > block) throw new Error("record larger than the declared block");
    if (pos + len > container.size) throw new Error("truncated record body");
    const body = new Uint8Array(await container.slice(pos, pos + len).arrayBuffer());
    pos += len;
    const raw = tag === TAG_STORED ? body : await inflate(body);
    if (raw.length > block) throw new Error("block exceeds the declared block size");
    digest.update(raw);
    total += raw.length;
    blocks++;
    if (onProgress) onProgress(total, expectBytes);
  }
}
