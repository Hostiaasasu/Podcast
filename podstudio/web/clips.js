"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, st: null, poll: null, job: null, pvStop: null };
function store(k, v) { try { if (v === undefined) return JSON.parse(localStorage.getItem("ps:" + k)); localStorage.setItem("ps:" + k, JSON.stringify(v)); } catch (e) { return null; } }
async function api(path, method = "GET", body) {
  const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || "Erreur inattendue (" + r.status + ")");
  return data;
}
function banner(msg, level) { const b = $("banner"); if (!msg) { b.classList.add("hidden"); return; } b.textContent = msg; b.classList.remove("hidden"); b.style.borderColor = level === "warn" ? "var(--warn)" : "var(--bad)"; }
const fail = (e) => banner(e.message || String(e));
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const mmss = (s) => Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
const CATS = { hook: "accroche", punchline: "punchline", conseil: "conseil", histoire: "histoire", chiffre: "chiffre", controverse: "controverse", autre: "autre" };

/* ---------- Claude ---------- */
async function loadClaude() {
  const c = await api("/api/settings/claude");
  $("keystate").innerHTML = c.configured ? `✅ Clé enregistrée <code>${esc(c.masked || "")}</code> ${c.source === "env" ? "(variable d'environnement)" : ""}` : "⚠️ Aucune clé : colle ta clé API ci-dessous, ou utilise le mode « sans IA ».";
  $("clearkey").classList.toggle("hidden", c.source !== "fichier");
  $("model").innerHTML = Object.entries(c.models).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join(""); $("model").value = c.model;
}
$("savekey").onclick = async () => { try { await api("/api/settings/claude", "PUT", { api_key: $("apikey").value, model: $("model").value }); $("apikey").value = ""; banner("Clé enregistrée.", "warn"); await loadClaude(); if (S.pid) await load(); } catch (e) { fail(e); } };
$("model").onchange = () => api("/api/settings/claude", "PUT", { model: $("model").value }).catch(fail);
$("clearkey").onclick = async () => { if (!confirm("Retirer la clé enregistrée ?")) return; await api("/api/settings/claude", "PUT", { clear: true }); loadClaude(); };
$("testkey").onclick = async () => { try { banner("Test en cours…", "warn"); const r = await api("/api/settings/claude/test", "POST"); banner("✅ Connexion à Claude OK (" + r.model + ").", "warn"); } catch (e) { fail(e); } };

/* ---------- chargement ---------- */
async function loadProjects() {
  const list = await api("/api/projects"); const sel = $("project");
  sel.innerHTML = list.length ? "" : '<option value="">— aucun épisode —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  const want = store("project"); if (want && list.some((p) => p.id === want)) sel.value = want;
  S.pid = sel.value || null; await load();
}
async function load() {
  if (!S.pid) return;
  S.st = await api(`/api/projects/${S.pid}/clips`);
  const d = S.st.settings;
  $("mode").value = S.st.has_key ? d.mode : "heuristique"; if (!S.st.has_key) $("mode").value = "heuristique";
  if (S.st.has_key && d.mode) $("mode").value = d.mode;
  $("count").value = d.count; $("mins").value = d.min_s; $("maxs").value = d.max_s; $("ctx").value = d.context || "";
  const u = S.st.usage; $("usage").textContent = u && u.input_tokens ? `${(u.input_tokens / 1000).toFixed(1)} k tokens envoyés, ${(u.output_tokens / 1000).toFixed(1)} k reçus (${u.model})` : "";
  const ed = S.st.export_defaults; $("engine").value = ed.engine; $("lufs").value = ed.target_lufs; $("zoom").value = ed.zoom_pct;
  draw(); drawExports(S.st.exports); loadJobs();
}

/* ---------- liste des clips ---------- */
function draw() {
  const items = S.st.items.slice().sort((a, b) => b.score - a.score);
  const ap = items.filter((c) => c.status === "approved").length;
  $("count2").textContent = items.length ? `${items.length} clips · ${ap} approuvé(s) · moteur : ${S.st.engine === "claude" ? "Claude" : "règles locales"}` : "Aucun clip pour l'instant.";
  $("list").innerHTML = items.map((c) => {
    const first = S.st.sentences[c.sa], last = S.st.sentences[c.sb];
    return `<div class="clipcard ${c.status}" data-id="${c.id}">
      <div class="top"><span class="score ${c.score >= 80 ? "hi" : c.score >= 60 ? "mid" : "lo"}">${c.score}</span><span class="chip">${CATS[c.category] || c.category}</span>
        <input data-f="title" value="${esc(c.title)}"><span class="chip ${c.warn ? "warn" : ""}">${c.dur.toFixed(0)} s${c.warn ? " · " + c.warn : ""}</span></div>
      <div class="why">${esc(c.reason)}</div>
      <div class="bounds">
        <span>Début <button class="secondary sm" data-b="sa:-1">◀</button><button class="secondary sm" data-b="sa:1">▶</button> ${mmss(c.a)}</span><span class="s" title="${esc(first && first.t)}">« ${esc(first ? first.t : "")} »</span>
        <span>Fin <button class="secondary sm" data-b="sb:-1">◀</button><button class="secondary sm" data-b="sb:1">▶</button> ${mmss(c.b)}</span><span class="s" title="${esc(last && last.t)}">« ${esc(last ? last.t : "")} »</span>
      </div>
      <div class="acts"><button class="secondary sm" data-play="1">▶ Écouter</button><button class="ok sm" data-st="approved">✓ Approuver</button><button class="no sm" data-st="rejected">✗ Rejeter</button><button class="link" data-st="pending">remettre en attente</button></div>
    </div>`;
  }).join("");
  $("list").querySelectorAll(".clipcard").forEach((el) => {
    const id = el.dataset.id, c = S.st.items.find((x) => x.id === id);
    el.querySelector("[data-f=title]").onchange = (e) => patch(id, { title: e.target.value });
    el.querySelectorAll("[data-st]").forEach((b) => (b.onclick = () => patch(id, { status: b.dataset.st })));
    el.querySelectorAll("[data-b]").forEach((b) => (b.onclick = () => { const [k, d] = b.dataset.b.split(":"); patch(id, { [k]: c[k] + +d }); }));
    el.querySelector("[data-play]").onclick = () => play(c);
  });
}
async function patch(id, body) { try { const r = await api(`/api/projects/${S.pid}/clips/${id}`, "PATCH", body); const i = S.st.items.findIndex((x) => x.id === id); S.st.items[i] = r; draw(); } catch (e) { fail(e); } }
$("appr").onclick = async () => { await api(`/api/projects/${S.pid}/clips/bulk`, "POST", { action: "approve_above", min_score: +$("ap-min").value }); await load(); };
$("rej").onclick = async () => { await api(`/api/projects/${S.pid}/clips/bulk`, "POST", { action: "reject_below", min_score: +$("rj-min").value }); await load(); };

/* ---------- aperçu (caméra de proxy, calée sur les micros) ---------- */
function play(c) {
  const p = S.st.preview, v = $("pv");
  if (!p) { banner("Aperçu vidéo indisponible : lance « Analyser » (page Importer & transcrire) pour créer les aperçus.", "warn"); return; }
  $("pvhint").classList.add("hidden"); v.classList.remove("hidden");
  const src = `/api/projects/${S.pid}/proxy/${p.media_id}`; const t0 = Math.max(0, p.offset_s + p.scale * c.a), t1 = p.offset_s + p.scale * c.b;
  const go = () => { v.currentTime = t0; v.play().catch(() => {}); }; if (!v.src.endsWith(src)) { v.src = src; v.onloadedmetadata = go; } else go();
  v.ontimeupdate = () => { if (v.currentTime >= t1) { v.pause(); v.ontimeupdate = null; } };
}

/* ---------- tâches ---------- */
function renderJob(j, kind) {
  const run = j && ["running", "queued"].includes(j.status);
  if (kind === "find") { $("find").disabled = !!run; $("fprog").classList.toggle("hidden", !run); $("fbar").style.width = (j ? j.progress * 100 : 0) + "%"; $("fmsg").textContent = j ? j.message : ""; $("fmsg").style.color = j && j.status === "failed" ? "var(--bad)" : ""; }
  else { $("go").classList.toggle("hidden", !!run); $("cancel").classList.toggle("hidden", !run); $("prog").classList.toggle("hidden", !run); $("bar").style.width = (j ? j.progress * 100 : 0) + "%"; $("jobmsg").textContent = j ? j.message : ""; $("jobmsg").style.color = j && j.status === "failed" ? "var(--bad)" : ""; }
}
async function loadJobs(force) {
  const js = await api(`/api/projects/${S.pid}/jobs`); const f = js.find((x) => x.kind === "clips-find"), e = js.find((x) => x.kind === "clips-export");
  S.job = e && ["running", "queued"].includes(e.status) ? e : null; S.fjob = f && ["running", "queued"].includes(f.status) ? f : null;
  renderJob(f, "find"); renderJob(e, "export"); clearInterval(S.poll);
  if (S.job || S.fjob || force) S.poll = setInterval(async () => {      // `force` : une tâche très rapide peut déjà être finie
    const l = await api(`/api/projects/${S.pid}/jobs`); const f2 = l.find((x) => x.kind === "clips-find"), e2 = l.find((x) => x.kind === "clips-export"); renderJob(f2, "find"); renderJob(e2, "export");
    const run = (j) => j && ["running", "queued"].includes(j.status);
    if (!run(f2) && !run(e2)) { clearInterval(S.poll); S.job = S.fjob = null; await load(); }
  }, 700);
}
$("find").onclick = async () => {
  if (S.st.items.length && S.st.items.some((c) => c.status !== "pending" || c.edited) && !confirm("Relancer la recherche remplace les clips actuels (y compris tes validations). Continuer ?")) return;
  try { banner(""); await api(`/api/projects/${S.pid}/clips/find`, "POST", { settings: { mode: $("mode").value, model: $("model").value, count: +$("count").value, min_s: +$("mins").value, max_s: +$("maxs").value, context: $("ctx").value } }); await loadJobs(true); } catch (e) { fail(e); }
};
$("go").onclick = async () => {
  try { banner(""); await api(`/api/projects/${S.pid}/clips/export`, "POST", { settings: { engine: $("engine").value, quality: $("quality").value, target_lufs: +$("lufs").value, zoom_pct: +$("zoom").value, subtitles: $("subs").checked, title_card: $("titlecard").checked } }); await loadJobs(true); } catch (e) { fail(e); }
};
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job.id}/cancel`, "POST").catch(fail);
function drawExports(list) {
  const t = Date.now();
  $("exports").innerHTML = (list || []).map((r) => { const n = r.file.split("/").pop(); return `<figure><video controls preload="metadata" src="/api/projects/${S.pid}/clip-file/${n}?t=${t}#t=0.3"></video><figcaption><b>${esc(r.title)}</b><br>${r.duration_s.toFixed(0)} s · ${r.size[0]}×${r.size[1]} · ${r.audio.lufs.toFixed(1)} LUFS · ${r.engine === "remotion" ? "animé" : "rapide"} · <a href="/api/projects/${S.pid}/clip-file/${n}" download>télécharger</a></figcaption></figure>`; }).join("");
}
$("project").onchange = () => { S.pid = $("project").value || null; store("project", S.pid); load(); };
(async () => { try { await loadClaude(); await loadProjects(); } catch (e) { fail(e); } })();
