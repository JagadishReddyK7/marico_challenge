// Call console. Plain JS, no build step: the browser plays the retailer's phone.
// Flow per turn: mic -> STT (Sarvam auto-language, or browser) -> POST /turn -> agent text -> TTS -> mic again.
"use strict";

const $ = (id) => document.getElementById(id);
const LANG_CODE = { Hindi: "hi-IN", Marathi: "mr-IN", Bengali: "bn-IN", Assamese: "as-IN", Gujarati: "gu-IN",
  Odia: "od-IN", Tamil: "ta-IN", Telugu: "te-IN", Kannada: "kn-IN", Malayalam: "ml-IN", English: "en-IN" };
const BROWSER_LANG = { "od-IN": "or-IN" };   // Web Speech uses the ISO code for Odia
const inr = (v) => "₹" + Number(v || 0).toLocaleString("en-IN", { maximumFractionDigits: 0 });
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const S = { queue: [], sel: null, call: null, busy: false, recording: false, sarvam: false, lang: "hi-IN", audio: null };

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}, ...opts });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
}
function status(msg, bad = false) { $("status").textContent = msg; $("status").style.color = bad ? "var(--bad)" : ""; }

// ------------------------------------------------------------------ queue
async function loadQueue() {
  S.queue = await api("/api/queue");
  const n = S.queue.filter((q) => q.action === "call").length;
  $("queueMeta").textContent = `${n} to call · ${S.queue.length - n} held`;
  renderQueue();
}
function renderQueue() {
  const f = $("queueSearch").value.toLowerCase();
  $("queueList").innerHTML = S.queue
    .filter((q) => !f || `${q.retailer_id} ${q.name} ${q.city} ${q.language}`.toLowerCase().includes(f))
    .map((q) => {
      const tag = q.action === "call" ? `<span class="tag call">call · ${inr(q.expected_value_inr)}</span>`
        : q.action === "blocked_dnc" ? `<span class="tag dnc">do not call</span>` : `<span class="tag">deferred</span>`;
      return `<li data-id="${q.retailer_id}" class="${q.action !== "call" ? "blocked" : ""} ${S.sel === q.retailer_id ? "sel" : ""}">
        <div class="qn">${esc(q.name)} <small>${q.retailer_id}</small></div>
        <div class="qm">${esc(q.city)} · ${esc(q.language)} · window ${esc(q.window)}</div>
        <div class="qr">${tag}${esc(q.reason)}</div></li>`;
    }).join("");
}
$("queueList").addEventListener("click", (e) => {
  const li = e.target.closest("li"); if (!li || S.call) return;
  selectRetailer(li.dataset.id);
});
$("queueSearch").addEventListener("input", renderQueue);

async function selectRetailer(rid) {
  S.sel = rid; renderQueue();
  const b = await api(`/api/retailers/${rid}/brief`);
  const r = b.retailer;
  S.lang = LANG_CODE[r.language] || "hi-IN";
  $("callTitle").textContent = `${r.name} (${r.id})`;
  $("callSub").textContent = `${r.city}, ${r.state} · ${r.language} · ${r.outlet_type} · ${r.segment} segment · distributor ${r.distributor_id} · buys every ~${r.purchase_frequency_days} days · typical ${inr(r.typical_order_value)}`;
  const rows = b.focus.map((s) => `<tr><td>${esc(s.label)}</td><td>${s.suggested_qty}</td><td>${s.days_of_cover.toFixed(0)} d</td><td>${esc(s.stock_status)}</td><td class="muted">${esc(s.reason)}</td></tr>`).join("");
  const oos = b.out_of_stock_due.map((s) => esc(s.label)).join(", ");
  $("brief").innerHTML = `<b>Pre-call brief</b> (what the agent knows; shown to it only after identity is confirmed)
    <table><tr><th>Due SKU</th><th>Suggest</th><th>Cover</th><th>Stock</th><th>Why</th></tr>${rows || "<tr><td colspan=5>Nothing due</td></tr>"}</table>
    ${oos ? `<div>Due but out of stock: ${oos}</div>` : ""}
    <div>Cross-sell: ${b.cross_sell ? `<b>${esc(b.cross_sell.label)}</b> × ${b.cross_sell.trial_qty} (${esc(b.cross_sell.kind)}): ${esc(b.cross_sell.reason)}` : "none (no clear opportunity)"}</div>
    ${r.do_not_call ? `<div style="color:var(--bad)"><b>Do-not-call:</b> the server will refuse to dial.</div>` : ""}`;
  $("brief").classList.remove("hidden");
  $("transcript").innerHTML = ""; resetSide();
  $("btnStart").disabled = false;
  status(r.do_not_call ? "This retailer is on the do-not-call list." : "Ready. Press Start call; you play the retailer.");
}

// ------------------------------------------------------------------ call lifecycle
$("btnStart").onclick = async () => {
  if (!S.sel || S.call) return;
  unlockAudio();   // inside the click: Chrome only lets a user gesture start audio
  if ($("voiceEngine").value === "sarvam" && S.sarvam) ensureMic();   // ask for the mic up front
  setBusy(true); status("Dialling…");
  try {
    const st = await api("/api/calls", { method: "POST", body: JSON.stringify({ retailer_id: S.sel }) });
    S.call = st.call_id; setInCall(true);
    addMsg("retailer", "Hello?", "(you pick up)");
    await handleState(st);
  } catch (e) { status(e.message, true); }
  finally { setBusy(false); }
};
$("btnHang").onclick = async () => {
  if (!S.call) return;
  stopAudio(); stopRecording(true);
  try { const st = await api(`/api/calls/${S.call}/hangup`, { method: "POST" }); renderSide(st); event("Call ended by retailer (hang-up). Record saved."); }
  catch (e) { status(e.message, true); }
  endCall();
};
$("btnSend").onclick = () => sendText($("textInput").value);
$("textInput").addEventListener("keydown", (e) => { if (e.key === "Enter") sendText($("textInput").value); });

async function sendText(text) {
  text = (text || "").trim();
  if (!text || !S.call || S.busy) return;
  $("textInput").value = "";
  addMsg("retailer", text);
  setBusy(true); status("Agent thinking…");
  const thinking = addMsg("agent thinking", "…");
  try {
    const st = await api(`/api/calls/${S.call}/turn`, { method: "POST", body: JSON.stringify({ text }) });
    thinking.remove();
    await handleState(st);
  } catch (e) { thinking.remove(); status("Turn failed: " + e.message, true); }
  finally { setBusy(false); }
}

async function handleState(st) {
  const a = st.agent;
  if (a) {
    const meta = `${a.latency_s?.toFixed(1)} s · ${a.provider || "-"}${a.failovers ? ` · ${a.failovers} failover` : ""}`;
    addMsg("agent", a.text, meta);
    logTools(a.tools);
    $("chipLat").textContent = `last turn ${a.latency_s?.toFixed(1)} s`; $("chipLat").classList.remove("hidden");
  }
  renderSide(st);
  setBusy(false);   // the agent has answered; the retailer may talk (or barge in) while it speaks
  if (st.ended) { event(`Agent ended the call: ${st.end?.outcome || ""}`); if (a) await speak(a.text, a.language); endCall(); return; }
  status("Your turn: speak or type.");
  if (a) await speak(a.text, a.language || st.agent_language);
  if (S.call && $("handsFree").checked && $("voiceEngine").value !== "off") startRecording();
}

function endCall() {
  S.call = null; setInCall(false); stopRecording(true);
  status("Call finished. The record is saved; see the dashboard.");
}

// ------------------------------------------------------------------ side panel
function resetSide() {
  $("orderLines").innerHTML = ""; $("orderTotal").textContent = "0"; $("orderStatus").textContent = "-";
  $("orderStatus").className = "badge"; $("events").innerHTML = ""; $("toolLog").innerHTML = "";
  $("orderJson").textContent = "-"; $("omsBox").classList.add("hidden");
  ["chipLang", "chipId", "chipLat"].forEach((c) => $(c).classList.add("hidden"));
}
function renderSide(st) {
  const o = st.order;
  $("orderLines").innerHTML = o.lines.map((l) => `<tr><td>${esc(l.product)} ${esc(l.pack_size)}<br><small>${l.sku}</small></td><td>${l.quantity} ${esc(l.unit)}</td><td>${inr(l.line_value_inr)}</td></tr>`).join("")
    || `<tr><td colspan=3 class="muted">No lines yet</td></tr>`;
  $("orderTotal").textContent = inr(o.order_total_inr);
  $("orderStatus").textContent = o.status; $("orderStatus").className = "badge " + o.status;
  if (o.record) $("orderJson").textContent = JSON.stringify(o.record, null, 2);
  if (st.oms) {
    $("omsBox").classList.remove("hidden");
    $("omsBox").innerHTML = st.oms.status === "accepted" ? `Pushed to distributor OMS ✓ <b>${esc(st.oms.oms_ref)}</b>`
      : `OMS push failed (queued for retry): ${esc(st.oms.error)}`;
  }
  $("chipLang").textContent = `retailer speaks ${st.retailer_language_name}`; $("chipLang").classList.remove("hidden");
  $("chipId").textContent = st.identity_verified ? "identity confirmed" : "identity not confirmed";
  $("chipId").className = "chip " + (st.identity_verified ? "ok" : "bad");
  const ev = [];
  st.callbacks.forEach((c) => ev.push(`Callback: ${c.requested_time} (${c.reason})`));
  st.issues.forEach((i) => ev.push(`${i.escalate ? "ESCALATED " : ""}${i.type}: ${i.details}`));
  if (st.do_not_call) ev.push(`Do-not-call recorded: ${st.do_not_call.reason}`);
  Object.entries(o.unfulfilled || {}).forEach(([sku, n]) => ev.push(`Unfulfilled demand: ${sku} × ${n}`));
  $("events").innerHTML = ev.map((e) => `<li>${esc(e)}</li>`).join("");
}
function event(msg) { $("events").insertAdjacentHTML("beforeend", `<li><b>${esc(msg)}</b></li>`); }
function logTools(tools) {
  (tools || []).forEach((t) => {
    const r = t.result || {};
    const ok = r.ok !== false && !r.error;
    $("toolLog").insertAdjacentHTML("afterbegin", `<li><span class="${ok ? "ok" : "no"}">${ok ? "✓" : "✗"}</span> <b>${esc(t.tool)}</b>
      <code>${esc(JSON.stringify(t.args))}</code><br><code>→ ${esc(JSON.stringify(r).slice(0, 300))}</code></li>`);
  });
}

// ------------------------------------------------------------------ transcript
function addMsg(role, text, meta = "") {
  const d = document.createElement("div");
  d.className = "msg " + role;
  d.innerHTML = `${esc(text)}${meta ? `<div class="meta">${esc(meta)}</div>` : ""}`;
  $("transcript").appendChild(d); $("transcript").scrollTop = 1e9;
  return d;
}
function setBusy(b) { S.busy = b; $("btnSend").disabled = b || !S.call; $("btnMic").disabled = b || !S.call || $("voiceEngine").value === "off"; }
function setInCall(on) {
  $("btnStart").disabled = on; $("btnHang").disabled = !on; $("textInput").disabled = !on;
  $("btnSend").disabled = !on; $("btnMic").disabled = !on || $("voiceEngine").value === "off";
  if (on) $("textInput").focus();
}

// ------------------------------------------------------------------ voice: output
function stopAudio() {
  if (S.audio) { S.audio.pause(); S.audio = null; }
  if (window.speechSynthesis) speechSynthesis.cancel();
}
async function speak(text, lang) {
  const engine = $("voiceEngine").value;
  if (engine === "off" || !text) return;
  lang = lang || S.lang;
  if (engine === "sarvam" && S.sarvam) {
    try {
      const t0 = performance.now();
      const r = await api("/api/voice/tts", { method: "POST", body: JSON.stringify({ text, language_code: lang }) });
      status(`Speaking (TTS ${((performance.now() - t0) / 1000).toFixed(1)} s)…`);
      return await new Promise((res) => {
        S.audio = new Audio("data:audio/wav;base64," + r.audio_b64);
        S.audio.onended = S.audio.onerror = () => { S.audio = null; res(); };
        S.audio.play().catch(res);
      });
    } catch (e) { status("Sarvam TTS failed, using browser voice: " + e.message, true); }
  }
  if (!window.speechSynthesis) return;
  return new Promise((res) => {
    const u = new SpeechSynthesisUtterance(text);
    u.lang = BROWSER_LANG[lang] || lang;
    const v = speechSynthesis.getVoices().find((v) => v.lang === u.lang);
    if (v) u.voice = v;
    u.onend = u.onerror = res;
    speechSynthesis.speak(u);
  });
}

// ------------------------------------------------------------------ voice: input
// Sarvam path: record with MediaRecorder; auto-stop on ~1.2 s of silence after speech, or click the mic
// again; hard cap 25 s (Sarvam REST limit is 30 s).
// Fixes after the first voice test (mic "did not detect" voice, no STT request ever sent):
//  1. ONE AudioContext, created and resumed inside the Start-call click. Chrome creates contexts outside a
//     user gesture in "suspended" state, so hands-free auto-start measured pure silence.
//  2. Adaptive threshold: noise floor from the first 300 ms, speech = 3x floor (min 0.01). A fixed level
//     was too high for laptop mics with noise suppression.
//  3. NEVER discard a recording because the level detector was unsure: send it, let STT decide.
//  4. Live level meter, so a dead/wrong microphone is visible immediately.
let rec = null, recStream = null, vadTimer = null, browserRec = null, audioCtx = null, analyser = null;
$("btnMic").onclick = () => { unlockAudio(); S.recording ? stopRecording(false) : startRecording(); };

function unlockAudio() {   // call from a click handler
  audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
  if (audioCtx.state === "suspended") audioCtx.resume();
}
async function ensureMic() {
  if (recStream && recStream.active) return true;
  try {
    recStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (e) { status("Microphone blocked or missing: " + e.message, true); return false; }
  unlockAudio();
  analyser = audioCtx.createAnalyser(); analyser.fftSize = 2048;
  audioCtx.createMediaStreamSource(recStream).connect(analyser);
  const label = recStream.getAudioTracks()[0]?.label || "default microphone";
  event(`Mic: ${label}`);
  return true;
}
function micLevel() {
  const buf = new Float32Array(analyser.fftSize);
  analyser.getFloatTimeDomainData(buf);
  let sum = 0; for (const x of buf) sum += x * x;
  return Math.sqrt(sum / buf.length);   // RMS, 0..1
}

async function startRecording() {
  if (S.recording || !S.call || S.busy) return;
  stopAudio();   // barge-in: the retailer talking over the agent cuts the agent off
  const engine = $("voiceEngine").value;
  if (engine === "browser" || !S.sarvam) return startBrowserRec();
  if (!(await ensureMic())) return;
  if (audioCtx.state === "suspended") await audioCtx.resume().catch(() => {});
  const chunks = [];
  rec = new MediaRecorder(recStream);
  const started = Date.now();
  rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  rec.onstop = async () => {
    clearInterval(vadTimer); $("micLevel").style.width = "0";
    const discard = rec._discard; rec = null;
    S.recording = false; $("btnMic").classList.remove("rec");
    if (discard || !chunks.length || Date.now() - started < 500) return;
    await transcribeAndSend(new Blob(chunks, { type: chunks[0].type || "audio/webm" }));
  };
  rec.start(250);
  S.recording = true; $("btnMic").classList.add("rec");
  status(audioCtx.state === "running" ? "Listening… (stops when you pause, or click the mic)" : "Listening… click the mic when you finish");
  startVAD(started);
}
function startVAD(t0) {
  let floor = 0, n = 0, lastVoice = Date.now(), heard = false;
  vadTimer = setInterval(() => {
    const rms = micLevel(), total = Date.now() - t0;
    $("micLevel").style.width = Math.min(100, rms * 600) + "%";
    if (total < 300) { floor += rms; n++; return; }          // calibrate on room noise
    const thr = Math.max(0.01, (floor / Math.max(n, 1)) * 3);
    if (rms > thr) { lastVoice = Date.now(); heard = true; }
    const silentFor = Date.now() - lastVoice;
    // Auto-stop only if the context is really measuring; otherwise the user clicks the mic to stop.
    const measuring = audioCtx.state === "running";
    if ((measuring && heard && silentFor > 1200) || total > 25000 || (measuring && !heard && total > 12000)) {
      clearInterval(vadTimer); if (rec && rec.state === "recording") rec.stop();
    }
  }, 100);
}
function stopRecording(discard) {
  if (rec && rec.state === "recording") { rec._discard = discard; rec.stop(); }
  if (browserRec) { try { discard ? browserRec.abort() : browserRec.stop(); } catch {} }
  clearInterval(vadTimer);
  S.recording = false; $("btnMic").classList.remove("rec");
}
async function transcribeAndSend(blob) {
  status("Transcribing…");
  const fd = new FormData(); fd.append("file", blob, "utterance.webm");
  try {
    const t0 = performance.now();
    const r = await api("/api/voice/stt", { method: "POST", body: fd });
    const secs = ((performance.now() - t0) / 1000).toFixed(1);
    if (!r.transcript?.trim()) { status("Heard nothing clear. Click the mic to try again."); return; }
    status(`STT ${secs} s · detected ${r.language_code || "?"}`);
    await sendText(r.transcript);
  } catch (e) { status("STT failed: " + e.message + ". Type instead, or switch voice to Browser.", true); }
}
function startBrowserRec() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { status("This browser has no speech recognition. Use Chrome/Edge, Sarvam, or type.", true); return; }
  browserRec = new SR();
  browserRec.lang = BROWSER_LANG[S.lang] || S.lang;   // limitation: one fixed language per recognizer
  browserRec.interimResults = false;
  browserRec.onresult = (e) => { const t = e.results[0][0].transcript; browserRec = null; sendText(t); };
  browserRec.onerror = (e) => status("Speech recognition: " + e.error, true);
  browserRec.onend = () => { S.recording = false; $("btnMic").classList.remove("rec"); browserRec = null; };
  browserRec.start();
  S.recording = true; $("btnMic").classList.add("rec"); status(`Listening (browser, ${browserRec.lang})…`);
}

// ------------------------------------------------------------------ dashboard
document.querySelectorAll(".tab").forEach((b) => b.onclick = () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === b.dataset.tab));
  if (b.dataset.tab === "dashboard") loadDashboard();
});
async function loadDashboard() {
  const d = await api("/api/dashboard");
  const k = [["Calls completed", d.calls], ["Orders confirmed", d.orders], ["Conversion", (d.conversion * 100).toFixed(0) + "%"],
    ["Order value", inr(d.order_value_inr)], ["Avg order value", inr(d.avg_order_value_inr)],
    ["Avg order vs typical", d.avg_order_vs_typical ? d.avg_order_vs_typical.toFixed(2) + "×" : "-"]];
  $("kpis").innerHTML = k.map(([l, v]) => `<div class="kpi"><div class="v">${v}</div><div class="l">${l}</div></div>`).join("");
  const bars = (obj) => { const m = Math.max(1, ...Object.values(obj));
    return Object.entries(obj).sort((a, b) => b[1] - a[1]).map(([k, v]) =>
      `<div class="bar"><span style="width:150px">${esc(k)}</span><span class="b" style="width:${(v / m) * 160}px"></span>${v}</div>`).join("") || "<span class=muted>none yet</span>"; };
  $("dOutcomes").innerHTML = bars(d.outcomes); $("dCross").innerHTML = bars(d.cross_sell);
  const list = (arr, f) => arr.map((x) => `<li>${f(x)}</li>`).join("") || `<li class="muted">none</li>`;
  $("dEsc").innerHTML = list(d.escalations, (e) => `<b>${esc(e.retailer_name)}</b> (${e.retailer_id}) · ${esc(e.type)}: ${esc(e.details)}`);
  $("dCb").innerHTML = list(d.callbacks, (c) => `${esc(c.retailer_id)} · ${esc(c.requested_time)}: ${esc(c.reason)}`);
  $("dUnf").innerHTML = list(d.unfulfilled_demand, (u) => `${u.distributor_id} · ${esc(u.product)}: <b>${u.units}</b> units not supplied`);
  $("dIns").innerHTML = list(d.market_insights, (i) => `${i.retailer_id}: ${esc(i.details)}`);
  $("dDnc").innerHTML = list(d.do_not_call, (x) => `${x.retailer_id}: ${esc(x.reason)}`);
}

// ------------------------------------------------------------------ init
(async () => {
  try {
    S.sarvam = (await api("/api/voice/status")).sarvam;
    if (!S.sarvam) { $("voiceEngine").value = "browser"; $("voiceEngine").options[0].disabled = true; }
    await loadQueue();
    status("Pick a retailer from the queue.");
  } catch (e) { status("Server not reachable: " + e.message, true); }
})();
