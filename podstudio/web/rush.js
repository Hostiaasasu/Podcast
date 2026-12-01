"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, defaults: null, settings: null, brand: null, restore: new Set(), poll: null, job: null };
function store(k, v) { try { if (v === undefined) return JSON.parse(localStorage.getItem("ps:" + k)); localStorage.setItem("ps:" + k, JSON.stringify(v)); } catch (e) { return null; } }
async function api(path, method = "GET", body) {
  const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || "Erreur inattendue (" + r.status + ")");
  return data;
}
function banner(msg, level) { const b = $("banner"); if (!msg) { b.classList.add("hidden"); return; } b.textContent = msg; b.classList.remove("hidden"); b.style.borderColor = level === "warn" ? "var(--warn)" : "var(--bad)"; }
const fail = (e) => banner(e.message || String(e));
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const mmss = (s) => Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");

const CUTS = [
  { k: "max_pause_s", label: "Pause maximale", unit: " s", min: 0.3, max: 2.5, step: 0.1, help: "Une pause plus longue est raccourcie." },
  { k: "keep_pause_s", label: "Pause conservée", unit: " s", min: 0.1, max: 0.8, step: 0.05, help: "Durée gardée d'une pause raccourcie (respiration naturelle)." },
  { k: "pad_s", label: "Marge autour des mots", unit: " s", min: 0, max: 0.2, step: 0.01, help: "Évite de couper le début ou la fin d'un mot." },
];
const OTHERS = [
  { g: "root", k: "zoom_pct", label: "Zoom doux à chaque coupe", unit: " %", min: 0, max: 20, step: 1, help: "Alterne 100 % / zoom : masque les coupes (jump cuts). 0 = aucun." },
  { g: "audio", k: "target_lufs", label: "Volume final", unit: " LUFS", min: -20, max: -12, step: 0.5, help: "−16 : standard podcast/YouTube. −14 : plus fort, pour les réseaux." },
  { g: "audio", k: "denoise_db", label: "Réduction de bruit", unit: " dB", min: 0, max: 20, step: 1, help: "Souffle et bruit de pièce. 0 = aucun." },
];
function sliders(box, list, get, set) {
  box.innerHTML = list.map((d) => `<div class="sl"><label>${d.label}</label><input type="range" id="r-${d.k}" min="${d.min}" max="${d.max}" step="${d.step}"><span class="v" id="rv-${d.k}"></span><div class="help">${d.help}</div></div>`).join("");
  list.forEach((d) => { const el = $("r-" + d.k); el.value = get(d); const show = () => ($("rv-" + d.k).textContent = (+el.value).toString().replace(".", ",") + d.unit); show(); el.oninput = () => { set(d, +el.value); show(); }; });
}
function current() {
  const s = JSON.parse(JSON.stringify(S.settings));
  s.cuts.remove_fillers = $("fill").checked; s.cuts.fillers = $("fillers").value.split(",").map((x) => x.trim()).filter(Boolean);
  s.face_follow = $("face").checked; s.subtitles = $("subs").checked; s.logo = $("logo").checked;
  s.formats = [$("f169").checked && "16:9", $("f916").checked && "9:16"].filter(Boolean);
  s.quality = $("quality").value; s.engine = $("engine").value; s.restore = [...S.restore];
  s.title = { text: $("t-text").value.trim(), sub: $("t-sub").value.trim(), seconds: 3.2 };
  return s;
}

/* ---------- chargement ---------- */
async function loadProjects() {
  const list = await api("/api/projects"); const sel = $("project");
  sel.innerHTML = list.length ? "" : '<option value="">— aucun épisode —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  const want = store("project"); if (want && list.some((p) => p.id === want)) sel.value = want;
  S.pid = sel.value || null; await loadRush();
}
async function loadRush() {
  if (!S.pid) return;
  const r = await api(`/api/projects/${S.pid}/rush`);
  S.settings = r.settings; S.restore = new Set(r.settings.restore || []);
  $("cam").innerHTML = r.cameras.map((c) => `<option value="${c.id}">${esc(c.label)} · ${esc(c.name)} · ${mmss(c.duration)}</option>`).join("") || '<option value="">aucune vidéo</option>';
  $("warn").textContent = !r.cameras.length ? "Aucune vidéo dans cet épisode." : !r.has_transcript ? "⚠ Pas encore transcrite : lance l'analyse dans « Importer & transcrire »." : "";
  sliders($("cutsl"), CUTS, (d) => S.settings.cuts[d.k], (d, v) => (S.settings.cuts[d.k] = v));
  sliders($("othersl"), OTHERS, (d) => (d.g === "root" ? S.settings[d.k] : S.settings[d.g][d.k]), (d, v) => (d.g === "root" ? (S.settings[d.k] = v) : (S.settings[d.g][d.k] = v)));
  $("fill").checked = S.settings.cuts.remove_fillers; $("fillers").value = S.settings.cuts.fillers.join(", ");
  $("face").checked = S.settings.face_follow; $("subs").checked = S.settings.subtitles; $("logo").checked = S.settings.logo;
  $("f169").checked = S.settings.formats.includes("16:9"); $("f916").checked = S.settings.formats.includes("9:16");
  $("quality").value = S.settings.quality; $("engine").value = S.settings.engine;
  $("t-text").value = (S.settings.title || {}).text || ""; $("t-sub").value = (S.settings.title || {}).sub || ""; toggleRm();
  renderPlan(r.plan); renderResult(r.result); loadJobs();
}
function renderPlan(plan) {
  if (!plan) { $("pstat").textContent = ""; $("removed").innerHTML = ""; return; }
  const st = plan.stats;
  $("pstat").textContent = `${mmss(st.original_s)} → ${mmss(st.final_s)}  (−${st.removed_pct} %) · ${st.cuts} coupes · ${st.silences_removed} silences · ${st.fillers_removed} hésitations`;
  $("removed").innerHTML = plan.removed.length ? `<p class="hint">Passages retirés — décoche pour les <b>remettre</b>, puis « Calculer les coupes » :</p>` + plan.removed.map((r) => `<label class="rm"><input type="checkbox" data-a="${r.a}" ${S.restore.has(r.a) ? "" : "checked"}><span>${mmss(r.a)}</span><span class="k ${r.kind === "filler" ? "f" : ""}">${r.kind === "filler" ? "hésitation" : "silence"}</span><span>${(r.b - r.a).toFixed(1)} s ${esc(r.text || "")}</span></label>`).join("") : "";
  $("removed").querySelectorAll("input").forEach((el) => (el.onchange = () => { const a = +el.dataset.a; el.checked ? S.restore.delete(a) : S.restore.add(a); }));
}
function renderResult(r) {
  if (!r) { $("result").innerHTML = ""; return; }
  const t = Date.now();
  $("result").innerHTML = `<p class="hint">${mmss(r.edl.original_s)} → <b>${mmss(r.edl.final_s)}</b> · son ${r.audio.lufs.toFixed(1)} LUFS, pic ${r.audio.true_peak.toFixed(1)} dB</p><div class="vids">` +
    Object.entries(r.files).map(([f, p]) => { const n = p.split("/").pop(); return `<figure><video controls preload="metadata" src="/api/projects/${S.pid}/export-file/${n}?t=${t}#t=0.3"></video><figcaption>${f} · <a href="/api/projects/${S.pid}/export-file/${n}" download>télécharger</a> · <code>${esc(p)}</code></figcaption></figure>`; }).join("") + "</div>";
}

/* ---------- tâches ---------- */
function renderJob(j) {
  const run = j && ["running", "queued"].includes(j.status);
  $("go").classList.toggle("hidden", !!run); $("cancel").classList.toggle("hidden", !run);
  $("prog").classList.toggle("hidden", !run); $("bar").style.width = (j ? j.progress * 100 : 0) + "%";
  $("jobmsg").textContent = j ? j.message + (run ? ` (${Math.round(j.progress * 100)} %)` : "") : ""; $("jobmsg").style.color = j && j.status === "failed" ? "var(--bad)" : "";
}
async function loadJobs() {
  const js = await api(`/api/projects/${S.pid}/jobs`); const j = js.find((x) => x.kind === "rush");
  S.job = j && ["running", "queued"].includes(j.status) ? j : null; renderJob(j); clearInterval(S.poll);
  if (S.job) S.poll = setInterval(async () => { const l = await api(`/api/projects/${S.pid}/jobs`); const c = l.find((x) => x.kind === "rush"); renderJob(c); if (!c || !["running", "queued"].includes(c.status)) { clearInterval(S.poll); S.job = null; await loadRush(); } }, 1000);
}

const toggleRm = () => { const on = $("engine").value === "remotion"; $("rmbox").classList.toggle("hidden", !on); $("rmhint").classList.toggle("hidden", !on); };
$("engine").onchange = toggleRm;

/* ---------- marque ---------- */
async function loadBrand() {
  const b = (await api("/api/brand")).brand; S.brand = b;
  $("b-primary").value = b.colors.primary; $("b-accent").value = b.colors.accent; $("b-text").value = b.colors.text; $("b-dark").value = b.colors.dark;
  $("b-style").value = b.subtitles.style; $("b-pos").value = b.subtitles.position; $("b-words").value = b.subtitles.max_words; $("b-size").value = b.subtitles.size_pct;
  $("b-upper").checked = b.subtitles.uppercase; $("b-font").value = b.font_file || ""; $("b-logo").value = b.logo || ""; $("b-photo").value = b.cover_photo || "";
}
$("bsave").onclick = async () => {
  const b = JSON.parse(JSON.stringify(S.brand));
  b.colors = { primary: $("b-primary").value, accent: $("b-accent").value, text: $("b-text").value, dark: $("b-dark").value };
  Object.assign(b.subtitles, { style: $("b-style").value, position: $("b-pos").value, max_words: +$("b-words").value, size_pct: +$("b-size").value, uppercase: $("b-upper").checked });
  b.font_file = $("b-font").value.trim(); b.logo = $("b-logo").value.trim(); b.cover_photo = $("b-photo").value.trim();
  try { await api("/api/brand", "PUT", { brand: b }); $("bmsg").textContent = "Marque enregistrée ✓"; await loadBrand(); } catch (e) { fail(e); }
};
const pick = (kind, el) => api("/api/pick-file?kind=" + kind, "POST").then((r) => r.path && ($(el).value = r.path)).catch(fail);
$("pickfont").onclick = () => pick("font", "b-font"); $("picklogo").onclick = () => pick("logo", "b-logo"); $("pickphoto").onclick = () => pick("logo", "b-photo");

/* ---------- actions ---------- */
$("project").onchange = () => { S.pid = $("project").value || null; store("project", S.pid); loadRush(); };
$("plan").onclick = async () => { try { banner(""); $("pstat").textContent = "Calcul…"; const p = await api(`/api/projects/${S.pid}/rush/plan`, "POST", { media_id: $("cam").value || null, settings: current() }); renderPlan(p); } catch (e) { fail(e); $("pstat").textContent = ""; } };
$("go").onclick = async () => { try { banner(""); S.job = await api(`/api/projects/${S.pid}/rush/render`, "POST", { media_id: $("cam").value || null, settings: current() }); await loadJobs(); } catch (e) { fail(e); } };
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job.id}/cancel`, "POST").catch(fail);
(async () => { try { S.defaults = await api("/api/rush/defaults"); await loadBrand(); await loadProjects(); } catch (e) { fail(e); } })();
