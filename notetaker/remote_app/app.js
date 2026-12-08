"use strict";
// Notetaker phone remote. Served by the hub on your Mac; talks only to that same origin.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get token() { return localStorage.getItem("nt.token"); },
  set token(v) { v ? localStorage.setItem("nt.token", v) : localStorage.removeItem("nt.token"); },
  get speaker() { return localStorage.getItem("nt.speaker") || ""; },
  set speaker(v) { localStorage.setItem("nt.speaker", v); },
};
const S = { me: null, session: null, history: [], sel: -1, live: true, stream: null, pending: [], status: {} };

// ------------------------------------------------------------------ API
async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (store.token) headers.Authorization = "Bearer " + store.token;
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.json); }
  const r = await fetch(path, { method: opts.method || (opts.body ? "POST" : "GET"), headers, body: opts.body,
    signal: opts.signal, cache: "no-store" });
  if (r.status === 401) { store.token = null; show("locked"); throw new Error("not registered"); }
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error || m; } catch {} throw new Error(m); }
  const ct = r.headers.get("Content-Type") || "";
  return ct.includes("json") ? r.json() : r.text();
}

function show(view) {
  for (const v of document.querySelectorAll(".view")) v.hidden = v.id !== "v-" + view;
}

// ------------------------------------------------------------------ pairing
function guessName() {
  const ua = navigator.userAgent;
  return /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android phone" : "Browser";
}

async function boot() {
  const hash = new URLSearchParams(location.hash.slice(1));
  const code = hash.get("code");
  if (code) {
    history.replaceState(null, "", location.pathname);  // keep the code out of history/bookmarks
    const hello = await fetch("api/hello").then((r) => r.json()).catch(() => ({}));
    $("pairHub").textContent = hello.name ? `with ${hello.name}` : "";
    $("pairName").value = guessName();
    show("pair");
    $("pairBtn").onclick = async () => {
      $("pairBtn").disabled = true; $("pairErr").textContent = "";
      try {
        const r = await api("api/pair", { json: { code, device: $("pairName").value.trim() || guessName() } });
        store.token = r.token;
        if (!store.speaker) store.speaker = $("pairName").value.trim().replace(/['’]s (iPhone|iPad|phone)$/i, "") || "Me";
        home();
      } catch (e) { $("pairErr").textContent = e.message; $("pairBtn").disabled = false; }
    };
    return;
  }
  if (!store.token) {
    const r = await fetch("api/hello").catch(() => null);
    if (r && !r.ok) $("lockedErr").textContent = (await r.json().catch(() => ({}))).error || "";
    return show("locked");
  }
  home();
}

// ------------------------------------------------------------------ home
async function home() {
  closeStream(); stopMic();
  S.session = null;
  show("home");
  try {
    S.me = await api("api/me");
    $("hubName").textContent = "· " + S.me.hub;
    const hs = await api("api/harnesses");
    $("newHarness").innerHTML = hs.map((h) => `<option value="${esc(h.name)}" ${h.default ? "selected" : ""} ${h.available ? "" : "disabled"}>
      ${esc(h.name)}${h.available ? "" : " (not installed)"}</option>`).join("");
    await listSessions();
  } catch (e) { $("startErr").textContent = e.message; }
}

async function listSessions() {
  const ss = await api("api/sessions");
  $("sessions").innerHTML = ss.length ? ss.map((s) => `<button class="row" data-name="${esc(s.name)}">
      <div class="t"><b>${esc(s.title)}</b><span>${esc(s.name)} · ${s.steps} step${s.steps === 1 ? "" : "s"} · ${new Date(s.updated * 1000).toLocaleString()}</span></div>
      ${s.live ? '<span class="live">LIVE</span>' : ""}</button>`).join("")
    : '<p class="muted">No boards yet.</p>';
}

$("sessions").addEventListener("click", (e) => { const b = e.target.closest("[data-name]"); if (b) openSession(b.dataset.name); });
$("startBtn").onclick = async () => {
  $("startBtn").disabled = true; $("startErr").textContent = "";
  try {
    const r = await api("api/sessions", { json: { name: $("newName").value.trim() || undefined, harness: $("newHarness").value } });
    $("newName").value = "";
    await openSession(r.name, true);
  } catch (e) { $("startErr").textContent = e.message; } finally { $("startBtn").disabled = false; }
};
$("menuBtn").onclick = () => sheet(`
  <h2>This device</h2><p>${esc(S.me?.name || "")} <span class="muted">· ${esc(S.me?.id || "")}</span></p>
  <button class="item" id="shSpeaker">Speaking as: <b>${esc(store.speaker || S.me?.name || "")}</b></button>
  <button class="item" id="shInstall">Add to Home Screen…</button>
  <button class="item danger" id="shForget">Unregister this device</button>`, {
  shSpeaker: () => { askSpeaker(); },
  shInstall: () => alert("iPhone: tap Share → Add to Home Screen.\nAndroid: tap ⋮ → Add to Home screen / Install app."),
  shForget: async () => {
    if (!confirm("Unregister this device? You'll need a new pairing link from the Mac.")) return;
    await api("api/me", { method: "DELETE" }).catch(() => {});
    store.token = null; show("locked");
  },
});

function askSpeaker() {
  const v = prompt("Name to label what this device hears:", store.speaker || S.me?.name || "");
  if (v !== null && v.trim()) store.speaker = v.trim().slice(0, 40);
  $("speakerLink").textContent = store.speaker || S.me?.name || "me";
}

function sheet(html, handlers = {}) {
  $("sheetBody").innerHTML = html;
  for (const [id, fn] of Object.entries(handlers)) { const el = $(id); if (el) el.onclick = () => { $("sheet").close(); fn(); }; }
  $("sheet").showModal();
}
$("sheetClose").onclick = () => $("sheet").close();

// ------------------------------------------------------------------ session
async function openSession(name, startMic = false) {
  S.session = name; S.history = []; S.sel = -1; S.live = true; S.pending = [];
  $("sTitle").textContent = name; $("said").innerHTML = ""; $("steps").innerHTML = ""; $("svg").innerHTML = "";
  $("speakerLink").textContent = store.speaker || S.me?.name || "me";
  tab("board");
  show("session");
  const st = await api(`api/sessions/${encodeURIComponent(name)}/state?cols=1`);
  S.history = st.history;
  S.preread = st.preread || [];
  for (const s of S.history) for (const u of s.transcript) addSaid(u, false);
  setStatus(st.live ? st.status : { state: "ended" });
  $("dock").hidden = !st.live;
  select(S.history.length - 1, false);
  if (st.live) { openStream(name); if (startMic) startMic_(); }
}

function setStatus(st) {
  S.status = st;
  const el = $("sStatus");
  const state = st.state || "idle";
  el.className = "pill " + (st.source_error || st.error ? "error" : state);
  el.textContent = state === "ended" ? "ended · read only" : state === "thinking" ? `${st.agent} is updating the board…`
    : st.error ? `${st.agent} failed, used fallback` : `${st.agent || ""} · ${state}`;
}

function addSaid(u, pending = true) {
  const p = document.createElement("p");
  p.className = "utt" + (pending ? " pending" : "");
  p.innerHTML = `<b>${esc(u.speaker || "?")}:</b> ${esc(u.text)}`;
  $("said").appendChild(p);
  if (pending) S.pending.push(p);
  const box = $("tab-said"); box.scrollTop = box.scrollHeight;
}

function select(i, animate = true) {
  if (!S.history.length) { $("empty").hidden = false; drawSteps(); return; }
  i = Math.max(0, Math.min(S.history.length - 1, i));
  S.sel = i;
  S.live = i === S.history.length - 1;
  $("empty").hidden = true;
  draw(S.history[i], animate);
  drawSteps();
}

const n = (v) => Math.round(v * 100);
// Squeeze only the lines that really overflow their space once the browser has measured them.
function fitText(svg) {
  for (const t of svg.querySelectorAll("text[data-maxw]")) {
    const max = +t.dataset.maxw;
    try { if (t.getComputedTextLength() > max) { t.setAttribute("textLength", max); t.setAttribute("lengthAdjust", "spacingAndGlyphs"); } } catch {}
  }
}

function drawSteps() {
  const pr = (S.preread || []).length ? `<div class="step"><b>Pre-read</b>${S.preread.map((d) => esc(d.title)).join(" · ")}</div>` : "";
  $("steps").innerHTML = pr + S.history.map((s, i) => `<button class="step ${i === S.sel ? "sel" : ""}" data-i="${i}">
    <b>Step ${i + 1} · ${new Date(s.ts * 1000).toLocaleTimeString()}</b>${esc(s.summary || (s.changes || []).slice(0, 2).join("; ").replace(/\*\*/g, ""))}</button>`).reverse().join("")
    || (pr ? "" : '<p class="muted">No steps yet.</p>');
}
$("steps").addEventListener("click", (e) => { const b = e.target.closest("[data-i]"); if (b) { select(+b.dataset.i); tab("board"); } });

function draw(step, animate) {
  const svg = $("svg"), L = step.layout;
  if (!L) return;
  svg.setAttribute("viewBox", `0 0 ${n(L.w)} ${n(L.h)}`);
  svg.style.background = L.bg;
  const d = step.diff || {};
  const added = new Set((d.added || []).map((k) => k.startsWith("links:") ? "link:" + k.slice(6) : k));
  const changed = new Set(d.changed || []);
  const groups = new Map();
  for (const p of L.prims) { if (!groups.has(p.g)) groups.set(p.g, []); groups.get(p.g).push(p); }
  let out = `<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0,0L10,5L0,10z" fill="context-stroke"/></marker></defs>`;
  for (const [g, prims] of groups) {
    const isAdded = animate && [...added].some((a) => g === a || g.startsWith(a + ":"));
    const isChanged = animate && !isAdded && changed.has(g);
    out += `<g class="${isAdded ? "added" : isChanged ? "changed" : ""}">`;
    for (const p of prims) {
      if (p.t === "text") {
        const fit = p.maxw ? `data-maxw="${n(p.maxw)}"` : "";
        out += `<text x="${n(p.x)}" y="${n(p.y + p.size * 0.92)}" font-size="${n(p.size)}" fill="${esc(p.color)}" font-weight="${p.bold ? 700 : 400}" font-style="${p.italic ? "italic" : "normal"}" ${fit}>${esc(p.text)}</text>`;
      } else if (p.t === "rect") {
        out += `<rect x="${n(p.x)}" y="${n(p.y)}" width="${n(p.w)}" height="${n(p.h)}" rx="${n(p.r)}" fill="${esc(p.fill)}" stroke="${esc(p.stroke)}" stroke-width="${n(p.sw * 0.03)}" ${p.dash ? 'stroke-dasharray="15 10"' : ""}/>`;
      } else {
        out += `<line x1="${n(p.x1)}" y1="${n(p.y1)}" x2="${n(p.x2)}" y2="${n(p.y2)}" stroke="${esc(p.color)}" stroke-width="${n(p.sw * 0.03)}" ${p.arrow ? 'marker-end="url(#arrow)"' : ""} ${p.dash ? 'stroke-dasharray="15 10"' : ""}/>`;
      }
    }
    out += "</g>";
  }
  svg.innerHTML = out;
  fitText(svg);
}

function tab(name) {
  for (const b of document.querySelectorAll(".tabs button")) b.classList.toggle("on", b.dataset.tab === name);
  for (const t of ["board", "said", "steps"]) $("tab-" + t).hidden = t !== name;
}
document.querySelector(".tabs").addEventListener("click", (e) => { const b = e.target.closest("[data-tab]"); if (b) tab(b.dataset.tab); });
$("backBtn").onclick = () => home();
$("speakerLink").onclick = (e) => { e.preventDefault(); askSpeaker(); };
$("sMenuBtn").onclick = () => sheet(`<h2>${esc(S.session)}</h2>
  ${$("dock").hidden ? "" : '<button class="item" id="shPreread">Add pre-read (agenda, brief…)</button>'}
  <button class="item" id="shExport">Share board as Markdown</button>
  ${$("dock").hidden ? "" : '<button class="item danger" id="shStop">End session for everyone</button>'}`, {
  shPreread: () => prereadSheet(),
  shExport: async () => {
    const md = await api(`api/sessions/${encodeURIComponent(S.session)}/markdown`);
    if (navigator.share) navigator.share({ title: S.session, text: md }).catch(() => {});
    else { await navigator.clipboard.writeText(md); alert("Copied the board as Markdown."); }
  },
  shStop: async () => {
    if (!confirm("End this session? The Mac finishes the last notes and keeps the board.")) return;
    stopMic();
    await api(`api/sessions/${encodeURIComponent(S.session)}/stop`, { method: "POST" });
  },
});

function prereadSheet() {
  $("sheetBody").innerHTML = `<h2>Add pre-read</h2>
    <p class="muted small">Agenda, brief or spec shared before the meeting. The facilitator uses it as background:
      names, agenda items, context. Only what you discuss goes on the board.</p>
    <label>Title<input id="prTitle" maxlength="120" placeholder="e.g. Agenda"></label>
    <label>Text<textarea id="prText" rows="7" placeholder="Paste text here…"></textarea></label>
    <label>…or a file<input id="prFile" type="file" accept=".txt,.md,.markdown,.csv,.json,text/*"></label>
    <button class="primary" id="prSave">Add</button><p class="err" id="prErr"></p>`;
  $("prFile").onchange = async () => {
    const f = $("prFile").files[0]; if (!f) return;
    if (f.size > 1024 * 1024) { $("prErr").textContent = "That file is over 1 MB; paste the relevant part instead."; return; }
    $("prText").value = await f.text();
    if (!$("prTitle").value) $("prTitle").value = f.name.replace(/\.[^.]+$/, "");
  };
  $("prSave").onclick = async () => {
    const text = $("prText").value.trim();
    if (!text) { $("prErr").textContent = "Paste some text or choose a file."; return; }
    $("prSave").disabled = true;
    try {
      await api(`api/sessions/${encodeURIComponent(S.session)}/preread`, { json: { title: $("prTitle").value.trim() || "Pre-read", text } });
      $("sheet").close();
    } catch (e) { $("prErr").textContent = e.message; $("prSave").disabled = false; }
  };
  $("sheet").showModal();
}

$("say").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("sayText").value.trim();
  if (!text || !S.session) return;
  $("sayText").value = "";
  try { await api(`api/sessions/${encodeURIComponent(S.session)}/utterance`, { json: { text, speaker: store.speaker || undefined } }); }
  catch (err) { $("sayText").value = text; alert(err.message); }
};

// ------------------------------------------------------------------ live events (fetch-based SSE, so the token stays in a header)
function closeStream() { if (S.stream) { S.stream.abort(); S.stream = null; } }

async function openStream(name, retry = 0) {
  closeStream();
  const ctl = new AbortController(); S.stream = ctl;
  try {
    const r = await fetch(`api/sessions/${encodeURIComponent(name)}/events`, { headers: { Authorization: "Bearer " + store.token }, signal: ctl.signal, cache: "no-store" });
    if (!r.ok) throw new Error(r.status);
    if (retry) { const st = await api(`api/sessions/${encodeURIComponent(name)}/state?cols=1`); S.history = st.history; select(S.history.length - 1, false); }
    retry = 0;
    const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let k;
      while ((k = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, k); buf = buf.slice(k + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (line) onEvent(JSON.parse(line.slice(6)));
      }
    }
  } catch (e) { if (ctl.signal.aborted) return; }
  if (S.stream !== ctl || S.session !== name) return;
  $("sStatus").className = "pill offline"; $("sStatus").textContent = "reconnecting…";
  setTimeout(() => S.session === name && openStream(name, retry + 1), Math.min(10000, 1000 * 2 ** retry));
}

function onEvent(ev) {
  if (ev.type === "status") setStatus(ev.status);
  else if (ev.type === "utterance") addSaid(ev.utterance);
  else if (ev.type === "step") {
    S.history.push(ev.step);
    S.pending.forEach((p) => p.classList.remove("pending")); S.pending = [];
    if (S.live) select(S.history.length - 1); else drawSteps();
  } else if (ev.type === "preread") {
    S.preread = ev.preread; drawSteps();
  } else if (ev.type === "ended") {
    stopMic(); closeStream(); $("dock").hidden = true; setStatus({ state: "ended" });
  }
}

// ------------------------------------------------------------------ microphone: cut at pauses, send 16 kHz PCM to the Mac
const MIC = { ctx: null, node: null, src: null, media: null, wake: null, queue: [], sending: false };
const RATE = 16000, BLOCK = 1600; // 100 ms

async function startMic_() {
  if (MIC.ctx) return;
  if (!window.isSecureContext || !navigator.mediaDevices) {
    alert("The microphone needs an https:// address. Open the hub through your private network's HTTPS URL."); return;
  }
  try {
    MIC.media = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (e) { alert("Microphone permission was denied: " + e.message); return; }
  MIC.ctx = new (window.AudioContext || window.webkitAudioContext)();
  if (MIC.ctx.state === "suspended") await MIC.ctx.resume().catch(() => {});
  await MIC.ctx.audioWorklet.addModule("mic-worklet.js");
  MIC.src = MIC.ctx.createMediaStreamSource(MIC.media);
  MIC.node = new AudioWorkletNode(MIC.ctx, "tap");
  const seg = segmenter(MIC.ctx.sampleRate);
  MIC.node.port.onmessage = (e) => seg(e.data);
  MIC.src.connect(MIC.node);
  try { MIC.wake = await navigator.wakeLock?.request("screen"); } catch {}
  $("micBtn").classList.add("on"); $("micBtn").setAttribute("aria-label", "Stop listening");
  $("micNote").firstChild.textContent = "Listening as ";
}

function stopMic() {
  if (!MIC.ctx) return;
  MIC.node.port.onmessage = null; MIC.src.disconnect(); MIC.media.getTracks().forEach((t) => t.stop());
  MIC.ctx.close(); MIC.wake?.release?.().catch(() => {});
  Object.assign(MIC, { ctx: null, node: null, src: null, media: null, wake: null });
  $("micBtn").classList.remove("on"); $("micBtn").setAttribute("aria-label", "Start listening");
  $("micNote").firstChild.textContent = "Speaking as "; $("level").style.width = "0";
}
$("micBtn").onclick = () => (MIC.ctx ? stopMic() : startMic_());
document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState === "visible" && MIC.ctx && !MIC.wake) { try { MIC.wake = await navigator.wakeLock?.request("screen"); } catch {} }
});

// Same rule as the Mac's mic source: an utterance ends after ~0.7 s of quiet once 1.5 s were heard, or at 15 s.
function segmenter(inRate) {
  const step = inRate / RATE;
  let pos = 0, carry = new Float32Array(0), block = new Float32Array(BLOCK), fill = 0;
  let heard = [], voiced = 0, quiet = 0, floor = 0.003;
  return (frame) => {
    const x = new Float32Array(carry.length + frame.length); x.set(carry); x.set(frame, carry.length);
    for (; pos + 1 < x.length; pos += step) {  // linear-interpolation resample to 16 kHz
      const i = Math.floor(pos), f = pos - i;
      block[fill++] = x[i] * (1 - f) + x[i + 1] * f;
      if (fill === BLOCK) { onBlock(block); block = new Float32Array(BLOCK); fill = 0; }
    }
    const keep = Math.floor(pos); carry = x.slice(keep); pos -= keep;
  };
  function onBlock(b) {
    let sum = 0; for (const v of b) sum += v * v;
    const rms = Math.sqrt(sum / b.length);
    $("level").style.width = Math.min(100, rms * 900) + "%";
    floor = rms < floor ? rms : Math.min(floor * 1.002, 0.05);
    const loud = rms > Math.max(0.006, floor * 3);
    if (loud) { heard.push(b); voiced += 0.1; quiet = 0; } else if (heard.length) { heard.push(b); quiet += 0.1; }
    const dur = heard.length * 0.1;
    if (!heard.length || !((voiced >= 1.5 && quiet >= 0.7) || dur >= 15 || (voiced < 1.5 && quiet >= 1.4))) return;
    const enough = voiced >= 0.4, parts = heard;
    heard = []; voiced = 0; quiet = 0;
    if (enough) send(parts);
  }
}

function send(parts) {
  const pcm = new Int16Array(parts.length * BLOCK);
  parts.forEach((p, j) => { for (let i = 0; i < BLOCK; i++) pcm[j * BLOCK + i] = Math.max(-1, Math.min(1, p[i])) * 32767; });
  MIC.queue.push(pcm);
  pump();
}

async function pump() {  // one upload at a time keeps utterances in order
  if (MIC.sending) return;
  MIC.sending = true;
  while (MIC.queue.length && S.session) {
    const pcm = MIC.queue.shift();
    const who = encodeURIComponent(store.speaker || S.me?.name || "");
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        await api(`api/sessions/${encodeURIComponent(S.session)}/audio?rate=${RATE}&speaker=${who}`,
          { method: "POST", body: pcm.buffer, headers: { "Content-Type": "application/octet-stream" } });
        break;
      } catch (e) {
        if (/not running/.test(e.message)) { stopMic(); break; }
        await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
      }
    }
  }
  MIC.sending = false;
}

boot();
