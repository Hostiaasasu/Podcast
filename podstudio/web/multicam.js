"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, st: null, plan: null, sel: -1, hist: [], pps: 12, t0: 0, vids: {}, playing: false, poll: null, job: null, saveT: null, subs: null };
const PALETTE = ["#3a9b57", "#d9534f", "#4a7be0", "#d99a3a", "#9b59b6"];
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
const camIdx = (id) => S.st.cameras.findIndex((c) => c.id === id);
const color = (id) => PALETTE[Math.max(0, camIdx(id)) % PALETTE.length];
const camName = (id) => { const c = S.st.cameras.find((x) => x.id === id); return c ? c.label : id; };

const DSL = [
  { k: "min_shot_s", label: "Durée minimale d'un plan", unit: " s", min: 1, max: 8, step: 0.5, help: "Évite les changements de caméra trop nerveux." },
  { k: "min_speak_s", label: "Prise de parole minimale", unit: " s", min: 0.3, max: 3, step: 0.1, help: "En dessous, un « mm » ou un « oui » ne fait pas changer de plan." },
  { k: "overlap_min_s", label: "Voix superposées → plan large après", unit: " s", min: 0.3, max: 4, step: 0.1, help: "Quand les deux parlent vraiment en même temps." },
  { k: "lead_s", label: "Couper avant la prise de parole", unit: " s", min: 0, max: 0.5, step: 0.05, help: "Le plan change juste avant le premier mot (plus naturel)." },
  { k: "breather_every_s", label: "Plan large de respiration toutes les", unit: " s", min: 6, max: 60, step: 1, help: "Pendant un long monologue." },
  { k: "zoom_pct", label: "Zoom d'emphase", unit: " %", min: 0, max: 15, step: 1, help: "Léger zoom sur les moments forts de la voix. 0 = aucun." },
  { k: "zoom_every_min_s", label: "Zoom au plus souvent toutes les", unit: " s", min: 3, max: 40, step: 1, help: "Évite l'effet « tic »." },
];
function sliders() {
  $("dsl").innerHTML = DSL.map((d) => `<div class="sl"><label>${d.label}</label><input type="range" id="d-${d.k}" min="${d.min}" max="${d.max}" step="${d.step}"><span class="v" id="dv-${d.k}"></span><div class="help">${d.help}</div></div>`).join("");
  DSL.forEach((d) => { const el = $("d-" + d.k); el.value = S.st.settings.director[d.k]; const show = () => ($("dv-" + d.k).textContent = (+el.value).toString().replace(".", ",") + d.unit); show(); el.oninput = () => { S.st.settings.director[d.k] = +el.value; show(); }; });
}
const settings = () => { const s = JSON.parse(JSON.stringify(S.st.settings)); s.resolution = $("resolution").value; s.quality = $("quality").value; s.codec = $("codec").value; s.subtitles = $("subsOn").checked; return s; };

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
  S.st = await api(`/api/projects/${S.pid}/multicam`);
  S.plan = S.st.plan; S.sel = -1; S.hist = [];
  $("resolution").value = S.st.settings.resolution; $("quality").value = S.st.settings.quality; $("codec").value = S.st.settings.codec; $("subsOn").checked = S.st.settings.subtitles;
  sliders(); drawCams(); drawAll(); renderResult(S.st.result); loadJobs();
}
function roleValue(c) { const r = c.shot || c.guess; return r ? (r.kind === "close" ? "close:" + r.speaker : r.kind) : ""; }
function drawCams() {
  const roles = '<option value="">— à choisir —</option><option value="wide">Plan large</option>' + S.st.speakers.map((s) => `<option value="close:${esc(s)}">Serré sur ${esc(s)}</option>`).join("") + '<option value="ignore">Ignorer</option>';
  $("cams").innerHTML = S.st.cameras.map((c, i) => `<div class="camrow"><span><span class="dot" style="background:${PALETTE[i % PALETTE.length]}"></span><b>${esc(c.label)}</b> · ${esc(c.name)}</span><select data-cam="${c.id}">${roles}</select><span>${c.sync.ok ? `<span class="pill ok">synchro OK · ${c.sync.offset_s.toFixed(2)} s · dérive ${c.sync.drift_ppm.toFixed(0)} ppm</span>` : '<span class="pill bad">non synchronisée</span>'}${c.proxy ? "" : ' <span class="pill warn">pas d\'aperçu</span>'}</span></div>`).join("") || '<p class="hint">Aucune caméra : importe-les dans « Importer & transcrire ».</p>';
  $("cams").querySelectorAll("select").forEach((el) => { const c = S.st.cameras.find((x) => x.id === el.dataset.cam); el.value = roleValue(c); el.onchange = async () => { const v = el.value; const shot = v === "" ? {} : v.startsWith("close:") ? { kind: "close", speaker: v.slice(6) } : { kind: v }; try { await api(`/api/projects/${S.pid}/media/${c.id}`, "PATCH", { shot }); await load(); } catch (e) { fail(e); } }; });
}

/* ---------- frise ---------- */
function drawAll() { drawTimeline(); drawStage(); drawTools(); drawSubs(); $("legend").innerHTML = S.st.cameras.map((c, i) => `<span class="dot" style="background:${PALETTE[i % PALETTE.length]}"></span>${esc(c.label)} &nbsp;`).join("");
  const st = S.plan && S.plan.stats; $("pstat").textContent = st ? `${mmss(st.duration_s)} · ${st.shots} plans · ${st.cuts_per_min} coupes/min · ${st.wide_pct} % de plan large · ${st.zooms} zoom(s)${S.plan.manual ? " · corrigé à la main" : ""}` : ""; }
function drawTimeline() {
  const el = $("tlin"); if (!S.plan) { el.innerHTML = ""; return; }
  const p = S.plan, t0 = p.trim[0], dur = p.trim[1] - t0; S.t0 = t0;
  el.style.width = Math.ceil(dur * S.pps + 20) + "px";
  let h = ""; for (let t = 0; t <= dur; t += dur * S.pps > 1500 ? 10 : 20) h += `<div class="tick" style="left:${t * S.pps}px">${mmss(t)}</div>`;
  h += p.shots.map((s, i) => `<div class="shot ${i === S.sel ? "sel" : ""}" data-i="${i}" style="left:${(s.a - t0) * S.pps}px;width:${Math.max(3, (s.b - s.a) * S.pps)}px;background:${color(s.cam)}" title="${esc(camName(s.cam))} · ${s.why || ""} · ${(s.b - s.a).toFixed(1)} s">${esc(s.kind === "wide" ? "Large" : s.speaker || camName(s.cam))}</div>`).join("");
  const spk = Object.keys(p.activity || {}); spk.forEach((k, j) => (p.activity[k] || []).forEach(([a, b]) => { if (b > t0 && a < p.trim[1]) h += `<div class="lane" style="top:${100 + j * 12}px;left:${Math.max(0, a - t0) * S.pps}px;width:${(Math.min(b, p.trim[1]) - Math.max(a, t0)) * S.pps}px;background:${PALETTE[(S.st.cameras.findIndex((c) => (c.shot || c.guess || {}).speaker === k) + 5) % PALETTE.length]}" title="${esc(k)}"></div>`; }));
  h += (p.zooms || []).map((z) => `<div class="zm" style="left:${(z.t - t0) * S.pps}px" title="zoom d'emphase"></div>`).join("");
  h += '<div class="ph" id="ph" style="left:0"></div>';
  el.innerHTML = h;
  el.querySelectorAll(".shot").forEach((b) => (b.onclick = (e) => { S.sel = +b.dataset.i; seekMic(S.t0 + e.offsetX / S.pps + +b.style.left.slice(0, -2) / S.pps - 0); drawTimeline(); drawTools(); drawSubs(); }));
  el.onclick = (e) => { if (e.target === el) seekMic(t0 + e.offsetX / S.pps); };
}
$("zin").onclick = () => { S.pps = Math.min(80, S.pps * 1.5); drawTimeline(); }; $("zout").onclick = () => { S.pps = Math.max(2, S.pps / 1.5); drawTimeline(); };

/* ---------- édition ---------- */
function snapshot() { S.hist.push(JSON.stringify(S.plan.shots)); if (S.hist.length > 50) S.hist.shift(); }
function commit(sel) {
  S.plan.shots.forEach((s) => (s.kind = s.cam === S.st.setup.wide ? "wide" : "close"));
  if (sel !== undefined) S.sel = sel; drawAll(); clearTimeout(S.saveT);
  S.saveT = setTimeout(async () => { try { const r = await api(`/api/projects/${S.pid}/multicam/shots`, "PUT", { shots: S.plan.shots }); S.plan = Object.assign(S.plan, { zooms: r.zooms, trim: r.trim, manual: true }); $("savemsg").textContent = "Enregistré ✓"; drawTimeline(); } catch (e) { $("savemsg").textContent = ""; fail(e); } }, 500);
}
function drawTools() {
  const s = S.plan && S.plan.shots[S.sel]; $("tools").classList.toggle("hidden", !s);
  if (!s) { $("shotinfo").textContent = "Clique sur un plan de la frise."; return; }
  $("shotinfo").innerHTML = `<b>Plan ${S.sel + 1}/${S.plan.shots.length}</b> · ${mmss(s.a - S.t0)} → ${mmss(s.b - S.t0)} (${(s.b - s.a).toFixed(1)} s)<br>${esc(s.why || "")}`;
  const used = S.st.cameras.filter((c) => c.sync.ok && (c.shot || c.guess) && (c.shot || c.guess).kind !== "ignore");
  $("t-cam").innerHTML = used.map((c) => `<option value="${c.id}">${esc(c.label)}</option>`).join(""); $("t-cam").value = s.cam;
}
$("t-cam").onchange = () => { snapshot(); const s = S.plan.shots[S.sel]; s.cam = $("t-cam").value; s.why = "manuel"; s.speaker = null; commit(); };
$("t-split").onclick = () => { const s = S.plan.shots[S.sel], t = S.cur; if (!s || t < s.a + 0.5 || t > s.b - 0.5) return fail(new Error("Place la lecture à l'intérieur du plan (à 0,5 s des bords) pour le couper.")); snapshot(); S.plan.shots.splice(S.sel + 1, 0, Object.assign({}, s, { a: t, why: "manuel" })); s.b = t; commit(S.sel + 1); };
$("t-merge").onclick = () => { const i = S.sel; if (i < 0 || i >= S.plan.shots.length - 1) return; snapshot(); S.plan.shots[i].b = S.plan.shots[i + 1].b; S.plan.shots.splice(i + 1, 1); commit(i); };
document.querySelectorAll("[data-nudge]").forEach((b) => (b.onclick = () => { const [side, d] = b.dataset.nudge.split(":"), i = S.sel, sh = S.plan.shots; snapshot(); const delta = +d;
  if (side === "a" && i > 0) { const n = sh[i].a + delta; if (n < sh[i - 1].a + 0.3 || n > sh[i].b - 0.3) return; sh[i].a = sh[i - 1].b = +n.toFixed(3); }
  else if (side === "b" && i < sh.length - 1) { const n = sh[i].b + delta; if (n < sh[i].a + 0.3 || n > sh[i + 1].b - 0.3) return; sh[i].b = sh[i + 1].a = +n.toFixed(3); } else return;
  commit(); }));
$("undo").onclick = () => { const p = S.hist.pop(); if (!p) return; S.plan.shots = JSON.parse(p); commit(Math.min(S.sel, S.plan.shots.length - 1)); };

/* ---------- lecteur : toutes les caméras en parallèle, la caméra active est affichée ---------- */
function drawStage() {
  const st = $("stage"); st.querySelectorAll("video").forEach((v) => v.remove()); S.vids = {};
  if (!S.plan) { $("stagehint").style.display = ""; return; }
  const cams = [...new Set(S.plan.shots.map((s) => s.cam))].map((id) => S.st.cameras.find((c) => c.id === id)).filter(Boolean);
  if (!cams.length || cams.some((c) => !c.proxy)) { $("stagehint").style.display = ""; $("stagehint").textContent = "Aperçu indisponible : lance « Analyser » (page Importer & transcrire) pour créer les aperçus."; return; }
  $("stagehint").style.display = "none";
  cams.forEach((c, i) => { const v = document.createElement("video"); v.src = `/api/projects/${S.pid}/proxy/${c.id}`; v.preload = "auto"; v.muted = i !== 0; v.playsInline = true; v.dataset.cam = c.id; st.appendChild(v); S.vids[c.id] = { el: v, c }; });
  S.master = S.vids[cams[0].id]; if (!document.getElementById("badge")) { const b = document.createElement("div"); b.className = "badge2"; b.id = "badge"; st.appendChild(b); }
  seekMic(S.cur || S.plan.trim[0]);
}
const camTime = (c, tm) => c.sync.offset_s + c.sync.scale * tm;
const micTime = (c, tc) => (tc - c.sync.offset_s) / c.sync.scale;
function seekMic(tm) { if (!S.plan) return; S.cur = Math.min(Math.max(tm, S.plan.trim[0]), S.plan.trim[1]); Object.values(S.vids).forEach(({ el, c }) => { try { el.currentTime = Math.max(0, camTime(c, S.cur)); } catch (e) { /* pas prêt */ } }); tick(true); }
function tick(force) {
  if (!S.plan) return;
  if (S.master && S.playing) S.cur = micTime(S.master.c, S.master.el.currentTime);
  const sh = S.plan.shots.find((s) => S.cur >= s.a && S.cur < s.b) || S.plan.shots[S.plan.shots.length - 1];
  Object.values(S.vids).forEach(({ el, c }) => { el.classList.toggle("on", c.id === sh.cam); if (S.playing && c.id !== S.master.c.id && Math.abs(el.currentTime - camTime(c, S.cur)) > 0.25) el.currentTime = Math.max(0, camTime(c, S.cur)); });
  const b = $("badge"); if (b) b.textContent = camName(sh.cam) + " · " + (sh.why || "");
  const ph = $("ph"); if (ph) ph.style.left = (S.cur - S.t0) * S.pps + "px";
  $("ptime").textContent = mmss(S.cur - S.t0) + " / " + mmss(S.plan.trim[1] - S.t0);
  if (S.playing && S.cur >= S.plan.trim[1]) $("play").click();
  if (!force && S.playing) requestAnimationFrame(() => tick());
}
$("play").onclick = () => {
  if (!S.master) return; S.playing = !S.playing;
  Object.values(S.vids).forEach(({ el }) => (S.playing ? el.play().catch(() => {}) : el.pause()));
  $("play").textContent = S.playing ? "❚❚ Pause" : "▶ Lecture"; if (S.playing) requestAnimationFrame(() => tick());
};

/* ---------- sous-titres du plan ---------- */
async function drawSubs() {
  const box = $("subs"); const sh = S.plan && S.plan.shots[S.sel];
  if (!sh) { box.innerHTML = '<p class="hint">Sélectionne un plan.</p>'; return; }
  let t; try { t = await api(`/api/projects/${S.pid}/transcript`); } catch (e) { box.innerHTML = '<p class="hint">Pas de transcription.</p>'; return; }
  const segs = t.segments.filter((g) => g.end > sh.a && g.start < sh.b).slice(0, 40);
  box.innerHTML = segs.map((g) => `<div class="subl"><span class="t" data-t="${g.start}">${mmss(g.start - S.t0)}</span><div class="txt" contenteditable="true" spellcheck="false" data-a="${g.a}" data-b="${g.b}">${esc(g.text)}</div></div>`).join("") || '<p class="hint">Aucun texte dans ce plan.</p>';
  box.querySelectorAll(".t").forEach((el) => (el.onclick = () => seekMic(+el.dataset.t)));
  box.querySelectorAll(".txt").forEach((el) => { const orig = el.textContent; el.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); el.blur(); } }; el.onblur = async () => { const now = el.textContent.replace(/\s+/g, " ").trim(); if (now === orig) return; try { await api(`/api/projects/${S.pid}/transcript/line`, "POST", { a: +el.dataset.a, b: +el.dataset.b, text: now }); banner("Sous-titre corrigé (pris en compte au prochain rendu).", "warn"); drawSubs(); } catch (e2) { fail(e2); } }; });
}

/* ---------- actions ---------- */
$("project").onchange = () => { S.pid = $("project").value || null; store("project", S.pid); load(); };
$("plan").onclick = async () => {
  if (S.plan && S.plan.manual && !confirm("Régénérer le montage efface tes corrections manuelles. Continuer ?")) return;
  try { banner(""); $("pstat").textContent = "Calcul…"; S.plan = await api(`/api/projects/${S.pid}/multicam/plan`, "POST", { settings: settings() }); S.sel = -1; S.hist = []; S.cur = S.plan.trim[0]; S.st.plan = S.plan; drawAll(); }
  catch (e) { fail(e); $("pstat").textContent = ""; }
};
function renderJob(j) {
  const run = j && ["running", "queued"].includes(j.status);
  $("go").classList.toggle("hidden", !!run); $("cancel").classList.toggle("hidden", !run); $("prog").classList.toggle("hidden", !run);
  $("bar").style.width = (j ? j.progress * 100 : 0) + "%"; $("jobmsg").textContent = j ? j.message + (run ? ` (${Math.round(j.progress * 100)} %)` : "") : ""; $("jobmsg").style.color = j && j.status === "failed" ? "var(--bad)" : "";
}
async function loadJobs() {
  const js = await api(`/api/projects/${S.pid}/jobs`); const j = js.find((x) => x.kind === "multicam");
  S.job = j && ["running", "queued"].includes(j.status) ? j : null; renderJob(j); clearInterval(S.poll);
  if (S.job) S.poll = setInterval(async () => { const l = await api(`/api/projects/${S.pid}/jobs`); const c = l.find((x) => x.kind === "multicam"); renderJob(c); if (!c || !["running", "queued"].includes(c.status)) { clearInterval(S.poll); S.job = null; const st = await api(`/api/projects/${S.pid}/multicam`); renderResult(st.result); } }, 1000);
}
function renderResult(r) {
  if (!r) { $("result").innerHTML = ""; return; }
  const t = Date.now(), f = r.files, n = (p) => p.split("/").pop();
  $("result").innerHTML = `<p class="hint">${mmss(r.duration_s)} · ${r.stats.shots} plans · ${r.size[0]}×${r.size[1]} · son ${r.audio.lufs.toFixed(1)} LUFS, pic ${r.audio.true_peak.toFixed(1)} dB</p>
    <div class="vids"><figure><video controls preload="metadata" src="/api/projects/${S.pid}/export-file/${n(f.mp4)}?t=${t}#t=0.3"></video><figcaption>MP4 · <a href="/api/projects/${S.pid}/export-file/${n(f.mp4)}" download>télécharger</a></figcaption></figure></div>
    <p class="hint">Pour retoucher dans un logiciel de montage : <a href="/api/projects/${S.pid}/export-file/${n(f.edl)}" download>EDL</a> (Premiere, DaVinci, Final Cut 7) · <a href="/api/projects/${S.pid}/export-file/${n(f.fcpxml)}" download>FCPXML</a> (Final Cut, DaVinci). Les fichiers de caméras doivent rester à leur place.</p>`;
}
$("go").onclick = async () => { try { banner(""); S.job = await api(`/api/projects/${S.pid}/multicam/render`, "POST", { settings: settings() }); await loadJobs(); } catch (e) { fail(e); } };
$("tlonly").onclick = async () => { try { await api(`/api/projects/${S.pid}/multicam/timeline`, "POST"); banner("EDL et FCPXML mis à jour d'après ton montage.", "warn"); const st = await api(`/api/projects/${S.pid}/multicam`); S.st.files = st.files; } catch (e) { fail(e); } };
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job.id}/cancel`, "POST").catch(fail);
loadProjects().catch(fail);
