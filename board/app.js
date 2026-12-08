/* MOC5 board -- renders results/*.txt and drives the live codec test. */
"use strict";

const $ = (id) => document.getElementById(id);
const fmt = (n) => n.toLocaleString("en-US").replace(/,/g, "\u2009");
const pct = (x, digits = 1) => `${x >= 0 ? "+" : "\u2212"}${Math.abs(x).toFixed(digits)}%`;
const MOC5 = "MOC5";
const SHORT = {"zlib -9": "zlib", "zstd -19": "zstd", "bzip2 -9": "bzip2",
  "xz -9e": "xz", "brotli -11": "brotli", "lpaq1 -8": "lpaq1",
  "paq8px -8": "paq8px", "MOC5": "MOC5"};
const short = (name) => SHORT[name] || name;

function fail(msg) {
  const box = $("error");
  box.hidden = false;
  box.textContent = msg;
}

async function getJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  const body = await r.json().catch(() => ({ error: `${r.status} ${r.statusText}` }));
  if (!r.ok || body.error) throw new Error(body.error || `${r.status} ${r.statusText}`);
  return body;
}

function renderKpis(d) {
  const totals = d.totals;
  const codecs = d.codecs;
  const order = [...codecs].sort((a, b) => totals[a] - totals[b]);
  const rank = order.indexOf(MOC5) + 1;
  const leader = order[0];
  const led = d.classes.filter((c) => {
    const vals = d.rows[c];
    return vals[codecs.indexOf(MOC5)] === Math.min(...vals);
  }).length;
  const size = (d.lz && d.lz.totals && d.lz.totals.size) || null;
  const gap = 100 * (totals[MOC5] / totals[leader] - 1);

  const cards = [
    { label: "MOC5 corpus total", value: fmt(totals[MOC5]) + " B",
      note: `${rank} of ${codecs.length} codecs measured`, good: rank === 1 },
    { label: "vs the leader", value: rank === 1 ? "leader" : pct(gap),
      note: rank === 1 ? "MOC5 has the smallest total"
                       : `${leader} · ${fmt(totals[leader])} B`, good: rank === 1 },
    { label: "Classes led", value: `${led} of ${d.classes.length}`,
      note: "classes where MOC5 is the smallest", good: led === d.classes.length },
    { label: "Size-grid total", value: size ? fmt(size.moc5) + " B" : "\u2014",
      note: size ? `12 candidates · ${pct(100 * (size.moc5 / totals[MOC5] - 1))} vs default`
                 : "run lzbench", good: false },
  ];
  $("kpis").innerHTML = cards.map((c) => `
    <div class="kpi ${c.good ? "good" : ""}">
      <div class="label">${c.label}</div>
      <div class="value">${c.value}</div>
      <div class="note">${c.note}</div>
    </div>`).join("");
}

function renderTotals(d) {
  const codecs = d.codecs;
  const order = [...codecs].sort((a, b) => d.totals[a] - d.totals[b]);
  const max = Math.max(...codecs.map((c) => d.totals[c]));
  const leader = order[0];
  $("totals").innerHTML = order.map((c) => {
    const v = d.totals[c];
    const cls = [c === MOC5 ? "moc5" : "", c === leader ? "lead" : ""].join(" ");
    const tag = c === leader ? '<span class="tag win">leader</span>' : "";
    return `<div class="bar ${cls}">
      <div class="name">${c}${tag}</div>
      <div class="track"><div class="fill" style="width:${(100 * v / max).toFixed(2)}%"></div></div>
      <div class="val">${fmt(v)}</div>
    </div>`;
  }).join("");
}

function renderClasses(d) {
  const codecs = d.codecs;
  const head = `<thead><tr><th>class</th><th>MOC5 vs best</th>` +
    codecs.map((c) => `<th title="${c}">${short(c)}</th>`).join("") + `</tr></thead>`;
  const body = d.classes.map((cls) => {
    const vals = d.rows[cls];
    const bestIdx = vals.indexOf(Math.min(...vals));
    const moc5Idx = codecs.indexOf(MOC5);
    const delta = 100 * (vals[moc5Idx] / vals[bestIdx] - 1);
    const cells = vals.map((v, i) => {
      const k = [i === bestIdx ? "best" : "", codecs[i] === MOC5 ? "moc5" : ""]
        .join(" ").trim();
      return `<td class="num ${k}">${v}</td>`;
    }).join("");
    const who = codecs[bestIdx] === MOC5 ? "best" : short(codecs[bestIdx]);
    const file = d.best[cls] ? d.best[cls].file : cls;
    return `<tr><td title="${file}">${cls}</td>
      <td class="num ${delta > 0 ? "worse" : "moc5"}">
        ${delta === 0 ? "best" : pct(delta)} <span class="tag">${who}</span></td>
      ${cells}</tr>`;
  }).join("");
  const sums = codecs.map((c) =>
    `<td class="num ${c === MOC5 ? "moc5" : ""}">${d.totals[c]}</td>`).join("");
  const total = `<tr class="total"><td>TOTAL</td><td></td>${sums}</tr>`;
  $("classes").innerHTML = head + `<tbody>${body}${total}</tbody>`;
}

function renderSpeeds(d) {
  if (!d.speeds.length) { $("speeds").closest(".card").hidden = true; return; }
  const rows = d.speeds;
  const encMax = Math.max(...rows.map((r) => r.enc));
  const decMax = Math.max(...rows.map((r) => r.dec));
  const head = `<thead><tr><th>codec</th><th>encode MB/s</th><th></th>
    <th>decode MB/s</th><th></th></tr></thead>`;
  const body = rows.map((r) => {
    const moc = r.codec === MOC5 ? "moc5" : "";
    return `<tr><td class="${moc}">${r.codec}</td>
      <td class="num ${moc}">${r.enc.toPrecision(4)}</td>
      <td style="width:22%"><div class="track" style="height:8px"><div class="fill"
        style="width:${(100 * r.enc / encMax).toFixed(1)}%;height:8px"></div></div></td>
      <td class="num ${moc}">${r.dec.toPrecision(4)}</td>
      <td style="width:22%"><div class="track" style="height:8px"><div class="fill"
        style="width:${(100 * r.dec / decMax).toFixed(1)}%;height:8px"></div></div></td>
    </tr>`;
  }).join("");
  $("speeds").innerHTML = head + `<tbody>${body}</tbody>`;
}

function renderLz(d) {
  const files = (d.lz && d.lz.files) || [];
  if (!files.length) { $("lz").closest(".card").hidden = true; return; }
  const head = `<thead><tr><th>file</th><th>grid</th><th>MOC5</th><th>deflate</th>
    <th>lzma</th><th>N/K/L/M</th><th>shifts</th><th>axis</th><th>shape</th>
    <th>vs lzma</th><th>ok</th></tr></thead>`;
  const body = files.map((f) => `<tr>
    <td title="${f.raw} bytes">${f.file}</td><td>${f.grid}</td>
    <td class="num moc5">${fmt(f.moc5)}</td>
    <td class="num">${fmt(f.deflate)}</td>
    <td class="num">${fmt(f.lzma)}</td>
    <td class="${f.combo === "-" ? "" : "num"}">${f.combo}</td>
    <td class="num">${f.shifts}</td><td>${f.axis}</td><td class="num">${f.shape}</td>
    <td class="num">${f.vs_lzma}%</td>
    <td class="${f.ok ? "best" : "worse"}">${f.ok ? "ok" : "FAIL"}</td>
  </tr>`).join("");
  const t = d.lz.totals || {};
  const tot = t.default ? `<tr class="total"><td>TOTAL</td><td>default</td>
      <td class="num moc5">${fmt(t.default.moc5)}</td>
      <td class="num">${fmt(t.default.deflate)}</td><td class="num">${fmt(t.default.lzma)}</td>
      <td colspan="7"></td></tr>
    ${t.size ? `<tr class="total"><td>TOTAL</td><td>size</td>
      <td class="num moc5">${fmt(t.size.moc5)}</td>
      <td class="num">${fmt(t.size.deflate)}</td><td class="num">${fmt(t.size.lzma)}</td>
      <td colspan="7"></td></tr>` : ""}` : "";
  $("lz").innerHTML = head + `<tbody>${body}${tot}</tbody>`;
}

/* ---- live test ------------------------------------------------------- */

let busy = false;

function engineLabel(r) {
  if (!r.config) return r.engine === "deflate" ? "deflate fallback" : r.engine;
  const c = r.config;
  return `ROLZ order ${c.order}, ${c.slots} candidates, literal model ${c.literal}` +
    (c.shifts ? `, shifts ${c.shifts.join("/")}` : "") +
    `, ${c.axis}${c.shape ? " " + c.shape : ""}`;
}

function renderTest(d) {
  const rows = [...d.results].sort((a, b) => (a.bytes || 1e12) - (b.bytes || 1e12));
  const best = d.winner;
  const head = `<thead><tr><th>codec</th><th>bytes</th><th>ratio</th>
    <th>time</th><th>round trip</th></tr></thead>`;
  const body = rows.map((r) => {
    if (r.error) {
      return `<tr><td>${r.codec}</td><td colspan="4" class="worse">${r.error}</td></tr>`;
    }
    const win = r.codec === best ? '<span class="tag win">smallest</span>' : "";
    const note = r.codec === MOC5 && r.engine === "rolz"
      ? `<div class="hint">${engineLabel(r)}</div>` : "";
    return `<tr><td class="${r.codec === MOC5 ? "moc5" : ""}">${r.codec}${win}${note}</td>
      <td class="num ${r.codec === MOC5 ? "moc5" : ""}">${fmt(r.bytes)}</td>
      <td class="num">${(100 * r.ratio).toFixed(1)}%</td>
      <td class="num">${r.seconds < 1 ? (r.seconds * 1000).toFixed(0) + " ms"
                                     : r.seconds.toFixed(2) + " s"}</td>
      <td class="${r.ok ? "best" : "worse"}">${r.ok ? "ok" : "FAIL"}</td></tr>`;
  }).join("");
  const table = $("test");
  table.innerHTML = head + `<tbody>${body}</tbody>`;
  table.hidden = false;
  $("testnote").textContent =
    `${d.name} · ${fmt(d.raw)} bytes · smallest here: ${best}` +
    (d.all_roundtrip ? " · every codec round-tripped its own output"
                     : " · a round trip FAILED, do not trust these sizes");
}

async function runTest({ file = null, sample = null } = {}) {
  if (busy) return;
  busy = true;
  const status = $("status");
  status.hidden = false;
  const name = sample || (file ? file.name : "file");
  const t0 = performance.now();
  const tick = () => {
    const s = (performance.now() - t0) / 1000;
    status.innerHTML = `<span class="spinner"></span>
      compressing <strong>${name}</strong> with MOC5 and the reference codecs
      \u2014 ${s.toFixed(0)} s`;
  };
  tick();
  const timer = setInterval(tick, 250);
  document.querySelectorAll("button.chip, #pick").forEach((b) => (b.disabled = true));
  try {
    const url = sample ? `/api/try?sample=${encodeURIComponent(sample)}` : "/api/try?name=";
    const r = await fetch(url, { method: "POST", body: sample ? "" : file });
    const body = await r.json().catch(() => ({ error: `${r.status} ${r.statusText}` }));
    if (!r.ok || body.error) throw new Error(body.error || `${r.status} ${r.statusText}`);
    renderTest(body);
    status.innerHTML = `<span class="tag win">done</span> ${name} in
      ${((performance.now() - t0) / 1000).toFixed(1)} s`;
  } catch (err) {
    status.innerHTML = `<span class="tag">error</span> ${err.message}`;
  } finally {
    clearInterval(timer);
    document.querySelectorAll("button.chip, #pick").forEach((b) => (b.disabled = false));
    busy = false;
  }
}

function initTester() {
  const drop = $("drop");
  const input = $("file");
  $("pick").addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    if (input.files && input.files[0]) runTest({ file: input.files[0] });
  });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault();
    drop.classList.add("over");
  }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault();
    drop.classList.remove("over");
  }));
  drop.addEventListener("drop", (e) => {
    const f = e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) runTest({ file: f });
  });
  getJSON("/api/samples").then((d) => {
    $("samples").innerHTML = d.samples.map((s) =>
      `<button class="chip" data-sample="${s.name}">${s.name}
        <span class="tag">${fmt(s.bytes)}</span></button>`).join("");
    document.querySelectorAll("button.chip").forEach((b) =>
      b.addEventListener("click", () => runTest({ sample: b.dataset.sample })));
  }).catch((e) => fail(`samples: ${e.message}`));
}

async function main() {
  try {
    const d = await getJSON("/api/board");
    renderKpis(d);
    renderTotals(d);
    renderClasses(d);
    renderSpeeds(d);
    renderLz(d);
  } catch (err) {
    fail(`could not load results: ${err.message}`);
  }
  initTester();
}

main();
