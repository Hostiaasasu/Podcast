"use strict";
const $ = (id) => document.getElementById(id);
const S = { devices: null, device: null, project: null, live: false, ws: null, opening: null, micDone: {}, silenceDone: false };

function store(k, v) { try { if (v === undefined) return JSON.parse(localStorage.getItem("ps:" + k)); localStorage.setItem("ps:" + k, JSON.stringify(v)); } catch (e) { return null; } }

async function api(path, method = "GET", body) {
  const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || "Erreur inattendue (" + r.status + ")");
  return data;
}
function banner(msg, level) {
  const b = $("banner");
  if (!msg) { b.classList.add("hidden"); return; }
  b.textContent = msg; b.classList.remove("hidden");
  b.style.borderColor = level === "warn" ? "var(--warn)" : "var(--bad)";
}
const fail = (e) => banner(e.message || String(e));
const pad = (n) => String(n).padStart(2, "0");
const hms = (s) => pad(Math.floor(s / 3600)) + ":" + pad(Math.floor(s / 60) % 60) + ":" + pad(Math.floor(s) % 60);

/* ---------- projets ---------- */
async function loadProjects(select) {
  const list = await api("/api/projects");
  const sel = $("project");
  sel.innerHTML = "";
  if (!list.length) sel.innerHTML = '<option value="">— crée un épisode —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${p.name} (${p.takes} prise${p.takes > 1 ? "s" : ""})</option>`);
  const want = select || store("project");
  if (want && list.some((p) => p.id === want)) sel.value = want;
  S.project = sel.value || null;
  await loadTakes();
  updateButtons();
}
async function loadTakes() {
  const box = $("takes");
  if (!S.project) { box.innerHTML = '<p class="hint">Aucun épisode sélectionné.</p>'; return; }
  const p = await api("/api/projects/" + S.project);
  if (!p.takes.length) { box.innerHTML = '<p class="hint">Pas encore de prise.</p>'; return; }
  box.innerHTML = p.takes.slice().reverse().map((t) => {
    const labels = { completed: "terminée", recording: "en cours", recovered: "récupérée après plantage", stopped_disk_full: "arrêtée (disque plein)", stopped_disk_error: "arrêtée (erreur disque)" };
    const clips = Object.keys(t.clips || {}).length ? ` · <span style="color:var(--bad)">saturation : ${Object.entries(t.clips).map(([k, v]) => k).join(", ")}</span>` : "";
    return `<div class="take"><b>${t.id}</b> · ${hms(t.duration_s || 0)} · ${labels[t.status] || t.status} · ${t.channels.length} piste(s)${clips}<br><span class="hint">${t.channels.map((c) => c.file).join(" · ")}</span></div>`;
  }).join("") + `<button class="secondary" id="reveal">Ouvrir le dossier</button>`;
  $("reveal").onclick = () => api(`/api/projects/${S.project}/reveal`, "POST").then((r) => banner("Dossier : " + r.path, "warn")).catch(fail);
}

/* ---------- matériel ---------- */
async function loadDevices() {
  try {
    S.devices = await api("/api/devices");
  } catch (e) { fail(e); return; }
  const sel = $("device");
  sel.innerHTML = S.devices.inputs.length ? "" : '<option value="">Aucune carte son détectée</option>';
  for (const d of S.devices.inputs) sel.insertAdjacentHTML("beforeend", `<option value="${d.id}">${d.name} (${d.max_input_channels} entrée${d.max_input_channels > 1 ? "s" : ""})</option>`);
  const prefer = S.devices.inputs.find((d) => /m-track/i.test(d.name)) || S.devices.inputs[0];
  const saved = store("device");
  const found = S.devices.inputs.find((d) => d.name === saved);
  if (found || prefer) sel.value = (found || prefer).id;
  renderChannels();
}
function renderChannels() {
  const d = S.devices && S.devices.inputs.find((x) => String(x.id) === $("device").value);
  const box = $("channels");
  box.innerHTML = "";
  if (!d) return;
  const saved = store("channels:" + d.name) || [];
  for (let i = 0; i < Math.min(d.max_input_channels, 8); i++) {
    const s = saved[i] || { on: i < 2, label: i === 0 ? "Micro 1" : i === 1 ? "Micro 2" : "Micro " + (i + 1) };
    box.insertAdjacentHTML("beforeend", `<div class="ch"><label><input type="checkbox" data-i="${i}" ${s.on ? "checked" : ""}> Entrée ${i + 1}</label><input type="text" data-l="${i}" value="${s.label}" placeholder="Nom (ex. Kays)"></div>`);
  }
  box.querySelectorAll("input").forEach((el) => el.addEventListener("change", scheduleOpen));
  scheduleOpen();
}
function selectedChannels() {
  return [...$("channels").querySelectorAll("input[type=checkbox]")].filter((c) => c.checked).map((c) => ({ index: +c.dataset.i, label: $("channels").querySelector(`[data-l="${c.dataset.i}"]`).value.trim() }));
}
function scheduleOpen() {
  clearTimeout(S.opening);
  S.opening = setTimeout(openAudio, 400);
}
async function openAudio() {
  if (S.live) return;
  const d = S.devices && S.devices.inputs.find((x) => String(x.id) === $("device").value);
  const chans = selectedChannels();
  if (!d) return;
  store("device", d.name);
  store("channels:" + d.name, [...$("channels").querySelectorAll(".ch")].map((row) => ({ on: row.querySelector("[type=checkbox]").checked, label: row.querySelector("[type=text]").value })));
  try {
    await api("/api/audio/open", "POST", { device_id: d.id, channels: chans });
    banner("");
    resetTestUI();
    renderMeters(chans.map((c) => ({ label: c.label || "Micro " + (c.index + 1) })));
    renderMicButtons(chans);
  } catch (e) { fail(e); }
  updateButtons();
}

/* ---------- vumètres ---------- */
const pct = (db) => Math.max(0, Math.min(100, ((db + 60) / 60) * 100));
function renderMeters(chs) {
  $("meters").innerHTML = chs.map((c, i) => `<div class="meter" id="m${i}"><div class="lab"><span>${c.label}</span><span><span class="clip hidden">SATURATION</span> <span class="db">−∞ dB</span></span></div><div class="bar"><div class="fill"></div><div class="hold"></div>${[-48, -36, -24, -12, -6].map((t) => `<div class="tick" style="left:${pct(t)}%"></div>`).join("")}</div></div>`).join("");
}
function onSnapshot(s) {
  if (s.channels.length && $("meters").children.length !== s.channels.length) renderMeters(s.channels);
  s.channels.forEach((c, i) => {
    const m = $("m" + i); if (!m) return;
    const fill = m.querySelector(".fill");
    fill.style.width = pct(c.peak_db) + "%"; fill.style.setProperty("--w", (100 / Math.max(pct(c.peak_db), 1)) * 100 + "%");
    m.querySelector(".hold").style.left = `calc(${pct(c.hold_db)}% - 1px)`;
    m.querySelector(".db").textContent = c.peak_db <= -100 ? "−∞ dB" : c.peak_db.toFixed(0) + " dB";
    m.querySelector(".clip").classList.toggle("hidden", !c.clipped);
  });
  S.live = s.state === "recording";
  $("timer").textContent = hms(s.elapsed_s);
  $("disk").textContent = s.device ? `Espace libre : ${s.disk_free_gb} Go (≈ ${s.disk_minutes_left >= 600 ? Math.floor(s.disk_minutes_left / 60) + " h" : s.disk_minutes_left + " min"} d'enregistrement)` : "";
  document.querySelector(".rec").classList.toggle("live", S.live);
  $("events").innerHTML = s.events.slice().reverse().map((e) => `<li class="${e.level}">${e.t.slice(11, 19)} · ${e.msg}</li>`).join("");
  updateButtons();
}
function connectWS() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onmessage = (m) => onSnapshot(JSON.parse(m.data));
  ws.onclose = () => setTimeout(connectWS, 1000);
  S.ws = ws;
}

/* ---------- test micro ---------- */
function resetTestUI() { S.micDone = {}; S.silenceDone = false; $("report").innerHTML = ""; $("t-silence").classList.remove("done"); $("t-status").textContent = "Étape ① : tout le monde se tait. Étape ② : chacun parle à son tour, à voix normale."; }
function renderMicButtons(chans) {
  $("t-mics").innerHTML = chans.map((c, i) => `<button class="secondary" data-mic="${i}">② ${c.label || "Micro " + (c.index + 1)} parle · 5 s</button>`).join("");
  $("t-mics").querySelectorAll("button").forEach((b) => (b.onclick = () => runStep("speech", +b.dataset.mic, 5, b)));
}
async function runStep(kind, mic, secs, btn) {
  const st = $("t-status"); const old = btn.textContent;
  btn.disabled = true;
  let left = secs; st.textContent = kind === "silence" ? "Silence, ne bougez pas… " + left + " s" : "Parle normalement… " + left + " s";
  const iv = setInterval(() => { left--; if (left > 0) st.textContent = (kind === "silence" ? "Silence… " : "Parle normalement… ") + left + " s"; }, 1000);
  try { await api("/api/test/step", "POST", { kind, mic, seconds: secs }); btn.classList.add("done"); if (kind === "silence") S.silenceDone = true; else S.micDone[mic] = true; st.textContent = "Mesure enregistrée ✓"; }
  catch (e) { fail(e); st.textContent = ""; }
  clearInterval(iv); btn.disabled = false; updateButtons();
}
async function showReport() {
  try {
    const r = await api("/api/test/report");
    const icon = { ok: "✅", warn: "⚠️", bad: "⛔" };
    $("report").innerHTML = r.mics.map((m) => `<div class="verdict ${m.status}"><b>${icon[m.status]} ${m.label}</b>${m.speech_peak_db != null ? ` <span class="hint">crête ${m.speech_peak_db} dB · bruit de fond ${m.noise_floor_db} dB · rapport signal/bruit ${m.snr_db} dB${m.bleed_db != null ? " · diaphonie " + m.bleed_db + " dB" : ""}</span>` : ""}<ul>${m.messages.map((x) => `<li class="m-${x.level}">${x.text}</li>`).join("")}</ul></div>`).join("");
  } catch (e) { fail(e); }
}

/* ---------- enregistrement ---------- */
function updateButtons() {
  const ready = !!S.project && selectedChannels().length > 0;
  $("rec").classList.toggle("hidden", S.live); $("stop").classList.toggle("hidden", !S.live);
  $("rec").disabled = !ready;
  ["device", "refresh", "project", "create", "newname", "safety", "beep"].forEach((id) => ($(id).disabled = S.live));
  $("channels").querySelectorAll("input").forEach((i) => (i.disabled = S.live));
}
async function startRec() {
  try {
    banner("");
    await api("/api/record/start", "POST", { project_id: S.project, safety_track: $("safety").checked, beep_start: $("beep").checked, beep_end: $("beep").checked, beep_output: S.devices ? S.devices.default_output : null });
  } catch (e) { fail(e); }
}
async function stopRec() {
  $("stop").disabled = true; $("stop").textContent = "Arrêt…";
  try { await api("/api/record/stop", "POST"); } catch (e) { fail(e); }
  $("stop").disabled = false; $("stop").textContent = "■ Arrêter";
  await loadProjects(S.project);
}

/* ---------- init ---------- */
async function init() {
  const h = await api("/api/health");
  if (h.fake_audio) $("demo").classList.remove("hidden");
  if (h.backend_error) banner(h.backend_error);
  if (h.recovered && h.recovered.length) banner(`Une prise interrompue a été récupérée (${h.recovered.map((r) => r.take + " : " + Math.round(r.duration_s) + " s").join(", ")}). Tes fichiers sont intacts.`, "warn");
  $("workdir").textContent = (await api("/api/config")).workdir;
  await loadProjects();
  if (!h.backend_error) await loadDevices();
  connectWS();
}
$("device").onchange = renderChannels;
$("refresh").onclick = loadDevices;
$("project").onchange = () => { S.project = $("project").value || null; store("project", S.project); loadTakes(); updateButtons(); };
$("create").onclick = async () => { try { const p = await api("/api/projects", "POST", { name: $("newname").value }); $("newname").value = ""; store("project", p.id); await loadProjects(p.id); } catch (e) { fail(e); } };
$("changewd").onclick = async () => { const v = prompt("Dossier de travail :", $("workdir").textContent); if (!v) return; try { const r = await api("/api/config", "PUT", { workdir: v }); $("workdir").textContent = r.workdir; await loadProjects(); } catch (e) { fail(e); } };
$("t-silence").onclick = () => runStep("silence", null, 3, $("t-silence"));
$("t-report").onclick = showReport;
$("t-reset").onclick = async () => { await api("/api/test/reset", "POST"); resetTestUI(); };
$("rec").onclick = startRec; $("stop").onclick = stopRec;
$("resetclips").onclick = () => api("/api/audio/reset-clips", "POST");
init().catch(fail);
