"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, job: null, tr: null, poll: null };
function store(k, v) { try { if (v === undefined) return JSON.parse(localStorage.getItem("ps:" + k)); localStorage.setItem("ps:" + k, JSON.stringify(v)); } catch (e) { return null; } }
async function api(path, method = "GET", body) {
  const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || "Erreur inattendue (" + r.status + ")");
  return data;
}
function banner(msg, level) { const b = $("banner"); if (!msg) { b.classList.add("hidden"); return; } b.textContent = msg; b.classList.remove("hidden"); b.style.borderColor = level === "warn" ? "var(--warn)" : "var(--bad)"; }
const fail = (e) => banner(e.message || String(e));
const esc = (s) => s.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
const pad = (n) => String(n).padStart(2, "0");
const hms = (s) => pad(Math.floor(s / 3600)) + ":" + pad(Math.floor(s / 60) % 60) + ":" + pad(Math.floor(s) % 60);

async function loadProjects() {
  const list = await api("/api/projects");
  const sel = $("project");
  sel.innerHTML = list.length ? "" : '<option value="">— crée un épisode sur la page Enregistrer —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  const want = store("project");
  if (want && list.some((p) => p.id === want)) sel.value = want;
  S.pid = sel.value || null;
  await refreshAll();
}
async function refreshAll() { await Promise.all([loadMedia(), loadJobs(), loadTranscript()]); }

/* ---------- fichiers ---------- */
async function loadMedia() {
  const box = $("media");
  if (!S.pid) { box.innerHTML = ""; return; }
  const p = await api("/api/projects/" + S.pid);
  const media = p.media || [], sync = p.sync || {};
  if (!media.length) { box.innerHTML = '<p class="hint">Aucun fichier pour l\'instant.</p>'; return; }
  const roles = { mic: "Micro (WAV)", camera: "Caméra", music: "Musique", other: "Autre" };
  box.innerHTML = `<table><tr><th>Nom affiché</th><th>Type</th><th>Fichier</th><th>Durée</th><th>Synchro</th><th></th></tr>` + media.map((m) => {
    let st = '<span class="pill na">—</span>';
    if (m.role === "camera") { const s = sync[m.id]; st = !s ? '<span class="pill na">à faire</span>' : s.ok ? `<span class="pill ok" title="${esc(s.message || "")}">OK · ${s.offset_s.toFixed(2)} s · dérive ${s.drift_ppm.toFixed(0)} ppm</span>` : `<span class="pill bad" title="${esc(s.message || "")}">échec</span>`; }
    return `<tr><td><input data-id="${m.id}" data-f="label" value="${esc(m.label)}"></td><td><select data-id="${m.id}" data-f="role">${Object.entries(roles).map(([k, v]) => `<option value="${k}" ${k === m.role ? "selected" : ""}>${v}</option>`).join("")}</select></td><td class="hint" title="${esc(m.path)}">${esc(m.name)}</td><td>${hms(m.duration)}</td><td>${st}</td><td><button class="link" data-del="${m.id}">retirer</button></td></tr>`;
  }).join("") + "</table>";
  box.querySelectorAll("[data-f]").forEach((el) => (el.onchange = () => api(`/api/projects/${S.pid}/media/${el.dataset.id}`, "PATCH", { [el.dataset.f]: el.value }).then(loadMedia).catch(fail)));
  box.querySelectorAll("[data-del]").forEach((el) => (el.onclick = () => api(`/api/projects/${S.pid}/media/${el.dataset.del}`, "DELETE").then(loadMedia).catch(fail)));
}
async function doImport(paths) {
  if (!paths.length) return;
  try {
    const r = await api(`/api/projects/${S.pid}/import`, "POST", { paths });
    if (r.errors.length) banner(r.errors.join(" "), "warn"); else banner("");
    await loadMedia();
  } catch (e) { fail(e); }
}
async function pick(kind) {
  try { const r = await api(`/api/projects/${S.pid}/pick?kind=${kind}`, "POST"); await doImport(r.paths); }
  catch (e) { fail(e); }
}

/* ---------- analyse ---------- */
function renderJob(j) {
  const run = j && (j.status === "running" || j.status === "queued");
  $("analyze").classList.toggle("hidden", !!run); $("cancel").classList.toggle("hidden", !run);
  $("prog").classList.toggle("hidden", !j || (!run && j.status !== "done"));
  $("bar").style.width = (j ? j.progress * 100 : 0) + "%";
  $("jobmsg").textContent = j ? (j.message || "") + (run ? `  (${Math.round(j.progress * 100)} %)` : "") : "";
  $("jobmsg").style.color = j && j.status === "failed" ? "var(--bad)" : "";
}
async function loadJobs() {
  if (!S.pid) return;
  const js = await api(`/api/projects/${S.pid}/jobs`);
  const j = js[0];
  S.job = j && (j.status === "running" || j.status === "queued") ? j : null;
  renderJob(j);
  clearInterval(S.poll);
  if (S.job) S.poll = setInterval(async () => {
    const l = await api(`/api/projects/${S.pid}/jobs`); const cur = l[0]; renderJob(cur);
    if (!cur || (cur.status !== "running" && cur.status !== "queued")) { clearInterval(S.poll); S.job = null; await Promise.all([loadMedia(), loadTranscript()]); }
  }, 1000);
}

/* ---------- transcription ---------- */
async function loadTranscript() {
  const box = $("segs");
  if (!S.pid) { box.innerHTML = ""; return; }
  let t;
  try { t = await api(`/api/projects/${S.pid}/transcript`); } catch (e) { S.tr = null; box.innerHTML = '<p class="hint">Pas encore de transcription : clique sur « Analyser ».</p>'; $("tinfo").textContent = ""; $("vid").classList.add("hidden"); return; }
  S.tr = t;
  const bits = [`${t.n_words} mots`, "moteur " + t.engine];
  if (t.info && t.info.overlaps) bits.push(`${t.info.overlaps} mots en parole superposée (soulignés)`);
  if (t.info && t.info.dropped_silent) bits.push(`${t.info.dropped_silent} mots fantômes retirés`);
  $("tinfo").textContent = bits.join(" · ") + (t.info && t.info.note ? " — " + t.info.note : "");
  $("undo").disabled = !t.can_undo;
  const v = $("vid");
  if (t.preview && t.preview.synced) { const src = `/api/projects/${S.pid}/proxy/${t.preview.media_id}`; if (!v.src.endsWith(src)) v.src = src; v.classList.remove("hidden"); } else v.classList.add("hidden");
  box.innerHTML = t.segments.map((s, i) => `<div class="seg" data-i="${i}"><span class="t" data-start="${s.start}">${hms(s.start)}</span><select data-spk>${["", ...t.speakers].map((sp) => `<option value="${esc(sp)}" ${sp === (s.spk || "") ? "selected" : ""}>${sp || "—"}</option>`).join("")}</select><div class="txt" contenteditable="true" spellcheck="false">${s.words.map((w) => `<span class="${w.g ? "g" : ""} ${w.ov ? "ov" : ""}">${esc(w.w)}</span>`).join(" ")}</div></div>`).join("");
  box.querySelectorAll(".seg").forEach((el) => {
    const s = t.segments[+el.dataset.i], txt = el.querySelector(".txt");
    const orig = s.text;
    txt.onblur = async () => { const now = txt.innerText.replace(/\s+/g, " ").trim(); if (now === orig) return; try { await api(`/api/projects/${S.pid}/transcript/line`, "POST", { a: s.a, b: s.b, text: now }); await loadTranscript(); } catch (e) { fail(e); } };
    txt.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); txt.blur(); } };
    el.querySelector(".t").onclick = () => { const p = t.preview; if (p && p.synced && !v.classList.contains("hidden")) { v.currentTime = Math.max(0, p.offset_s + p.scale * s.start); v.play(); } };
    el.querySelector("[data-spk]").onchange = (e) => e.target.value && api(`/api/projects/${S.pid}/transcript/speaker`, "POST", { a: s.a, b: s.b, speaker: e.target.value }).then(loadTranscript).catch(fail);
  });
}

/* ---------- init ---------- */
$("project").onchange = () => { S.pid = $("project").value || null; store("project", S.pid); refreshAll(); };
$("add-take").onclick = () => api(`/api/projects/${S.pid}/import-take`, "POST", {}).then((r) => { banner(r.skipped.length && !r.added.length ? "Ces micros sont déjà importés." : "", "warn"); loadMedia(); }).catch(fail);
$("add-files").onclick = () => pick("files");
$("add-folder").onclick = () => pick("folder");
$("path").onkeydown = (e) => { if (e.key === "Enter" && $("path").value.trim()) { doImport([$("path").value.trim()]); $("path").value = ""; } };
$("analyze").onclick = async () => { try { banner(""); S.job = await api(`/api/projects/${S.pid}/analyze`, "POST", { language: $("lang").value, force: $("force").checked }); await loadJobs(); } catch (e) { fail(e); } };
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job.id}/cancel`, "POST").catch(fail);
$("gsave").onclick = () => api("/api/glossary", "PUT", { text: $("gloss").value }).then((r) => ($("gmsg").textContent = r.terms + " terme(s) enregistré(s) ✓")).catch(fail);
$("gapply").onclick = async () => { try { await api("/api/glossary", "PUT", { text: $("gloss").value }); const r = await api(`/api/projects/${S.pid}/transcript/apply-glossary`, "POST"); $("gmsg").textContent = r.count + " correction(s) appliquée(s)"; await loadTranscript(); } catch (e) { fail(e); } };
$("doreplace").onclick = async () => { try { const r = await api(`/api/projects/${S.pid}/transcript/replace`, "POST", { find: $("find").value, replace: $("repl").value, add_to_glossary: $("addg").checked }); banner(r.count + " remplacement(s)" + (r.glossary_updated ? " · ajouté au glossaire" : ""), "warn"); if (r.glossary_updated) loadGloss(); await loadTranscript(); } catch (e) { fail(e); } };
$("undo").onclick = () => api(`/api/projects/${S.pid}/transcript/undo`, "POST").then(loadTranscript).catch(fail);
$("ex-srt").onclick = (e) => { e.preventDefault(); location.href = `/api/projects/${S.pid}/export?fmt=srt`; };
$("ex-txt").onclick = (e) => { e.preventDefault(); location.href = `/api/projects/${S.pid}/export?fmt=txt`; };
async function loadGloss() { $("gloss").value = (await api("/api/glossary")).text; }
(async () => {
  try {
    const s = await api("/api/system");
    $("sys").textContent = `${s.hardware.chip} · ${s.hardware.ram_gb} Go · transcription ${s.profile.whisper_backend}/${s.profile.whisper_model}`;
    await loadGloss(); await loadProjects();
  } catch (e) { fail(e); }
})();
