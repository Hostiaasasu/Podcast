"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, st: null, poll: null, job: null, timer: null };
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
const hms = (s) => { s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60; return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
const parseT = (t) => { const p = String(t).trim().split(":").map(Number); if (p.some(isNaN)) return NaN; return p.reduce((a, v) => a * 60 + v, 0); };

async function loadProjects() {
  const list = await api("/api/projects"); const sel = $("project");
  sel.innerHTML = list.length ? "" : '<option value="">— aucun épisode —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  const want = store("project"); if (want && list.some((p) => p.id === want)) sel.value = want;
  S.pid = sel.value || null; await load();
}
$("project").onchange = () => { S.pid = $("project").value; store("project", S.pid); load(); };

function settings() {
  return { show: $("show").value, episode: $("episode").value, author: $("author").value, language: $("language").value || "français", links: $("links").value,
    mode: $("mode").value, model: $("model").value, context: $("ctx").value, video: $("video").value, audio: $("audio").value, include_wav: $("wav").checked };
}
async function load() {
  if (!S.pid) return;
  const st = S.st = await api(`/api/projects/${S.pid}/publish`);
  const d = st.settings, pname = $("project").selectedOptions[0] ? $("project").selectedOptions[0].text : "";
  $("show").value = d.show || ""; $("episode").value = d.episode || ""; $("author").value = d.author || ""; $("language").value = d.language || "français";
  $("links").value = d.links || ""; $("ctx").value = d.context || "";
  $("model").innerHTML = Object.entries(st.models).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join(""); $("model").value = d.model;
  $("mode").value = st.has_key ? d.mode : "heuristique";
  $("keyhint").innerHTML = st.has_key ? "" : '⚠️ Pas de clé API Claude : le mode « sans IA » est utilisé. Ajoute ta clé sur la page <a href="/clips">Clips</a> pour de meilleurs textes.';
  $("usage").textContent = st.texts && st.texts.usage && st.texts.usage.input_tokens ? `${(st.texts.usage.input_tokens / 1000).toFixed(1)} k tokens envoyés, ${(st.texts.usage.output_tokens / 1000).toFixed(1)} k reçus` : "";
  $("video").innerHTML = '<option value="">' + (st.videos.length ? "La plus récente" : "— aucune vidéo exportée (audio seul) —") + "</option>" + st.videos.map((v) => `<option value="${esc(v.name)}">${esc(v.name)} · ${v.size[0]}×${v.size[1]} · ${hms(v.duration)}</option>`).join("");
  $("video").value = d.video || ""; $("audio").value = d.audio || "auto"; $("wav").checked = d.include_wav !== false;
  $("srcinfo").textContent = (st.has_final_audio ? "✓ Audio pro disponible. " : "Pas d'audio pro (page « Audio pro »). ") + (st.has_rush_edl ? "Montage rush détecté : si tu publies la vidéo rush, les chapitres suivent les coupes. " : "") + (st.clips_exported ? `${st.clips_exported} clip(s) vertical(aux) seront ajoutés au dossier.` : "");
  drawEditor(); drawResult(); loadJobs();
}

/* ---------- éditeur de textes ---------- */
let saveT = null;
function drawEditor() {
  const t = S.st.texts; $("editor").classList.toggle("hidden", !t); if (!t) return;
  $("titles").innerHTML = t.titles.map((x, i) => `<div class="trow"><input type="radio" name="ti" value="${i}" ${i === (t.title_idx || 0) ? "checked" : ""}><input type="text" data-ti="${i}" value="${esc(x)}" maxlength="100"><span class="hint">${x.length}</span></div>`).join("");
  $("desc").value = t.description; $("notes").value = t.show_notes.join("\n"); $("tags").value = t.hashtags.map((h) => "#" + h).join(" "); $("quote").value = (t.quote && t.quote.text) || "";
  drawChapters();
  $("titles").querySelectorAll("input[name=ti]").forEach((r) => (r.onchange = () => save({ title_idx: +r.value })));
  $("titles").querySelectorAll("[data-ti]").forEach((i) => (i.oninput = () => queue(() => save({ titles: [...$("titles").querySelectorAll("[data-ti]")].map((x) => x.value) }))));
  $("saved").textContent = t.edited ? "Modifications enregistrées." : (t.engine === "claude" ? "Proposé par Claude : relis tout avant de publier." : "Généré sans IA (règles locales) : à relire et à corriger.");
}
function drawChapters() {
  const t = S.st.texts;
  $("chapters").innerHTML = t.chapters.map((c, i) => `<div class="trow"><input class="tm" data-ct="${i}" value="${hms(c.t)}" ${i === 0 ? "disabled" : ""}><input type="text" data-cn="${i}" value="${esc(c.title)}" maxlength="60"><button class="link" data-cd="${i}" ${i === 0 ? "disabled" : ""}>✕</button></div>`).join("");
  const push = () => queue(() => {
    const rows = t.chapters.map((c, i) => ({ t: i === 0 ? 0 : parseT($("chapters").querySelector(`[data-ct="${i}"]`).value), title: $("chapters").querySelector(`[data-cn="${i}"]`).value, sent: c.sent }));
    if (rows.some((r) => isNaN(r.t))) { banner("Temps de chapitre invalide (écris par ex. 12:30).", "warn"); return; }
    banner(""); save({ chapters: rows });
  });
  $("chapters").querySelectorAll("input").forEach((i) => (i.oninput = push));
  $("chapters").querySelectorAll("[data-cd]").forEach((b) => (b.onclick = () => { t.chapters.splice(+b.dataset.cd, 1); save({ chapters: t.chapters }); }));
}
$("addch").onclick = () => { const t = S.st.texts, last = t.chapters[t.chapters.length - 1]; save({ chapters: t.chapters.concat([{ t: (last ? last.t : 0) + 120, title: "Nouveau chapitre", sent: 0 }]) }); };
function queue(fn) { clearTimeout(saveT); saveT = setTimeout(fn, 600); }
async function save(patch) {
  try { const t = await api(`/api/projects/${S.pid}/publish/texts`, "PATCH", patch); S.st.texts = t; $("saved").textContent = "Enregistré ✓"; if (patch.chapters || patch.titles) { if (patch.chapters) drawChapters(); } } catch (e) { fail(e); }
}
$("desc").oninput = () => queue(() => save({ description: $("desc").value }));
$("notes").oninput = () => queue(() => save({ show_notes: $("notes").value.split("\n") }));
$("tags").oninput = () => queue(() => save({ hashtags: $("tags").value.split(/[\s,]+/) }));
$("quote").oninput = () => queue(() => save({ quote: $("quote").value }));

/* ---------- tâches ---------- */
async function loadJobs() {
  const jobs = await api(`/api/projects/${S.pid}/jobs`);
  const j = jobs.find((x) => x.kind === "publish-texts" || x.kind === "publish-build");
  if (j && (j.status === "running" || j.status === "queued")) track(j.id, j.kind);
}
function track(id, kind) {
  S.job = { id, kind }; const texts = kind === "publish-texts";
  const bar = texts ? $("gbar") : $("bar"), box = texts ? $("gprog") : $("prog"), msg = texts ? $("gmsg") : $("jobmsg");
  box.classList.remove("hidden"); $("cancel").classList.toggle("hidden", texts);
  $("gen").disabled = $("build").disabled = true;
  clearInterval(S.poll);
  const tick = async () => {
    try {
      const j = (await api(`/api/projects/${S.pid}/jobs`)).find((x) => x.id === id);
      if (!j) return;
      bar.style.width = Math.round(j.progress * 100) + "%"; msg.textContent = j.message || "";
      if (!["running", "queued"].includes(j.status)) {
        clearInterval(S.poll); box.classList.add("hidden"); $("cancel").classList.add("hidden"); $("gen").disabled = $("build").disabled = false;
        if (j.status === "failed") banner(j.error || j.message); else banner("");
        await load();
      }
    } catch (e) { clearInterval(S.poll); fail(e); }
  };
  S.poll = setInterval(tick, 700); tick();
}
$("gen").onclick = async () => { try { banner(""); const j = await api(`/api/projects/${S.pid}/publish/texts`, "POST", { settings: settings() }); track(j.id, "publish-texts"); } catch (e) { fail(e); } };
$("build").onclick = async () => { try { banner(""); const j = await api(`/api/projects/${S.pid}/publish/build`, "POST", { settings: settings() }); track(j.id, "publish-build"); } catch (e) { fail(e); } };
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job.id}/cancel`, "POST").catch(fail);
$("reveal").onclick = () => api(`/api/projects/${S.pid}/publish/reveal`, "POST").then((r) => banner("Dossier : " + r.path, "warn")).catch(fail);
document.querySelectorAll("[data-copy]").forEach((b) => (b.onclick = async () => { try { await navigator.clipboard.writeText($(b.dataset.copy).textContent); b.textContent = "Copié ✓"; setTimeout(() => (b.textContent = "Copier"), 1500); } catch (e) { banner("Copie impossible : sélectionne le texte à la main.", "warn"); } }));

/* ---------- résultat ---------- */
async function drawResult() {
  const r = S.st.result; $("result").classList.toggle("hidden", !r); if (!r) return;
  $("warns").innerHTML = r.warnings.map((w) => `<div class="warnline">⚠️ ${esc(w)}</div>`).join("") || '<div class="hint">✓ Aucun avertissement.</div>';
  const mb = (b) => (b > 1e8 ? (b / 1e9).toFixed(2) + " Go" : (b / 1e6).toFixed(1) + " Mo");
  $("files").innerHTML = Object.entries(r.sizes).map(([n, b]) => `<a href="/api/projects/${S.pid}/publish-file/${r.slug}/${n}" target="_blank">${esc(n)} <small>${mb(b)}</small></a>`).join("");
  for (const [id, n] of [["yt", "youtube.txt"], ["sp", "spotify.txt"]]) {
    try { $(id).textContent = await (await fetch(`/api/projects/${S.pid}/publish-file/${r.slug}/${n}`)).text(); } catch (e) { $(id).textContent = ""; }
  }
}
loadProjects().catch(fail);
