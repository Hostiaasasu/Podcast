"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, presets: null, settings: null, mics: [], music: [], poll: null, job: null, pjob: null };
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

const SLIDERS = [
  { k: "hp_hz", label: "Filtre passe-haut", unit: " Hz", min: 20, max: 300, step: 5, help: "Supprime grondements, vibrations de table, souffles dans le micro." },
  { k: "denoise_db", label: "Réduction de bruit", unit: " dB", min: 0, max: 30, step: 1, help: "Souffle et bruit de salle. Au-delà de 15 dB la voix peut sonner « sous l'eau »." },
  { k: "bleed_db", label: "Anti-diaphonie", unit: " dB", min: 0, max: 30, step: 1, help: "Baisse un micro quand l'AUTRE parle nettement plus fort. 0 = désactivé." },
  { k: "gate_noise_db", label: "Bruit entre les phrases", unit: " dB", min: 0, max: 15, step: 1, help: "Baisse légèrement la salle quand personne ne parle. 6–10 max, sinon ça « pompe »." },
  { k: "deesser", label: "De-esser (les « s »)", unit: "", min: 0, max: 1, step: 0.05, help: "Adoucit les sifflantes. Les NT1 sont brillants : 0,4–0,6." },
  { k: "eq_mud_db", label: "Creux « boîte » (250 Hz)", unit: " dB", min: -6, max: 3, step: 0.5, help: "Enlève l'effet de pièce vide / voix sourde." },
  { k: "eq_presence_db", label: "Présence (3,5 kHz)", unit: " dB", min: -3, max: 6, step: 0.5, help: "Rend la voix plus nette et compréhensible." },
  { k: "comp_threshold_db", label: "Compresseur : seuil", unit: " dB", min: -40, max: 0, step: 1, help: "Au-dessus de ce niveau, la voix est resserrée." },
  { k: "comp_ratio", label: "Compresseur : force", unit: " :1", min: 1, max: 8, step: 0.1, help: "1 = aucun, 2–3 = léger et naturel." },
  { k: "target_lufs", label: "Volume final", unit: " LUFS", min: -24, max: -10, step: 0.5, help: "Standard podcast : −16 LUFS en stéréo (−19 pour du mono)." },
];
const MSLIDERS = [
  { k: "level_lufs", label: "Volume intro / outro", unit: " LUFS", min: -30, max: -10, step: 1, help: "Plein volume du jingle quand personne ne parle." },
  { k: "duck_db", label: "Baisse sous la voix", unit: " dB", min: 4, max: 30, step: 1, help: "De combien la musique descend quand on parle." },
  { k: "bed_db", label: "Fond musical sous la voix", unit: " dB", min: -30, max: -6, step: 1, help: "Niveau de la musique de fond par rapport à la voix." },
  { k: "intro_overlap_s", label: "La voix entre avant la fin de l'intro", unit: " s", min: 0, max: 12, step: 0.5, help: "0 = la voix démarre après le jingle." },
  { k: "outro_overlap_s", label: "L'outro démarre avant la fin", unit: " s", min: 0, max: 12, step: 0.5, help: "0 = l'outro démarre après la dernière phrase." },
];
function drawSliders(box, list, get, set) {
  box.innerHTML = list.map((d) => `<div class="sl"><label for="s-${d.k}">${d.label}</label><input type="range" id="s-${d.k}" min="${d.min}" max="${d.max}" step="${d.step}"><span class="v" id="v-${d.k}"></span><div class="help">${d.help}</div></div>`).join("");
  list.forEach((d) => { const el = document.getElementById("s-" + d.k); el.value = get(d.k); const show = () => (document.getElementById("v-" + d.k).textContent = (+el.value).toString().replace(".", ",") + d.unit); show(); el.oninput = () => { set(d.k, +el.value); show(); S.dirty = true; $("preset").value = "__custom"; }; });
}
function current() {
  const s = JSON.parse(JSON.stringify(S.settings));
  s.balance = $("balance").checked;
  s.pan = {}; document.querySelectorAll("[data-pan]").forEach((el) => (s.pan[el.dataset.pan] = +el.value));
  s.music.intro_id = $("m-intro").value || null; s.music.outro_id = $("m-outro").value || null; s.music.bed_id = $("m-bed").value || null;
  return s;
}

/* ---------- chargement ---------- */
async function loadProjects() {
  const list = await api("/api/projects");
  const sel = $("project");
  sel.innerHTML = list.length ? "" : '<option value="">— aucun épisode —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  const want = store("project");
  if (want && list.some((p) => p.id === want)) sel.value = want;
  S.pid = sel.value || null;
  await loadAudio();
}
function loadPresetsUI() {
  const sel = $("preset");
  const u = Object.keys(S.presets.user);
  sel.innerHTML = '<option value="__custom">— réglages personnalisés —</option>' + Object.keys(S.presets.builtin).map((n) => `<option value="b:${esc(n)}">${esc(n)}</option>`).join("") + u.map((n) => `<option value="u:${esc(n)}">★ ${esc(n)}</option>`).join("");
}
async function loadAudio() {
  if (!S.pid) return;
  const a = await api(`/api/projects/${S.pid}/audio`);
  S.settings = a.settings; S.mics = a.mics; S.music = a.music;
  $("mics").textContent = a.mics.length ? `Micros : ${a.mics.map((m) => m.label).join(", ")}` : "Aucun micro dans cet épisode : importe-les depuis la page « Importer & transcrire ».";
  drawSliders($("sliders"), SLIDERS, (k) => S.settings[k], (k, v) => (S.settings[k] = v));
  drawSliders($("msliders"), MSLIDERS, (k) => S.settings.music[k], (k, v) => (S.settings.music[k] = v));
  $("balance").checked = !!S.settings.balance;
  $("pans").innerHTML = a.mics.length > 1 ? '<span class="hint">Position stéréo (−1 gauche … +1 droite) :</span>' + a.mics.map((m) => `<label class="hint">${esc(m.label)} <input type="number" data-pan="${esc(m.label)}" min="-1" max="1" step="0.1" value="${(S.settings.pan || {})[m.label] || 0}" style="width:64px"></label>`).join("") : "";
  const opts = '<option value="">— aucun —</option>' + a.music.map((m) => `<option value="${m.id}">${esc(m.label)}</option>`).join("");
  ["intro", "outro", "bed"].forEach((k) => { $("m-" + k).innerHTML = opts; $("m-" + k).value = S.settings.music[k + "_id"] || ""; });
  renderResult(a.result, a.files);
  loadJobs();
}
function renderResult(r, files) {
  if (!r) { $("result").innerHTML = ""; return; }
  const ok = Math.abs(r.lufs + 16) < 0.6;
  $("result").innerHTML = `<div class="stats"><div class="stat ${Math.abs(r.lufs - S.settings.target_lufs) <= 0.5 ? "ok" : "bad"}"><b>${r.lufs.toFixed(1)}</b><span>LUFS (cible ${S.settings.target_lufs})</span></div><div class="stat ${r.true_peak <= -1 ? "ok" : "bad"}"><b>${r.true_peak.toFixed(1)} dB</b><span>pic réel (max −1)</span></div><div class="stat"><b>${r.lra != null ? r.lra.toFixed(1) : "—"} LU</b><span>dynamique</span></div><div class="stat"><b>${mmss(r.duration_s)}</b><span>durée</span></div></div>` +
    r.tracks.map((t) => `<p class="hint"><b>${esc(t.label)}</b> : bruit de fond ${t.noise_floor_db} dB · diaphonie réduite sur ${t.bleed_reduced_pct} % du temps${t.balance_db != null ? " · niveau ajusté de " + t.balance_db + " dB" : ""}</p>`).join("") +
    (files.includes("final.wav") ? `<audio controls src="/api/projects/${S.pid}/audio/file/final.wav?t=${Date.now()}"></audio>` : "") + `<p class="hint">Fichier : <code>${esc(r.file)}</code></p>`;
}

/* ---------- tâches ---------- */
function renderJob(j, kind) {
  const isP = kind === "preview";
  const run = j && (j.status === "running" || j.status === "queued");
  const [prog, bar, msg] = isP ? [$("pprog"), $("pbar"), $("pmsg")] : [$("prog"), $("bar"), $("jobmsg")];
  prog.classList.toggle("hidden", !run); bar.style.width = (j ? j.progress * 100 : 0) + "%";
  msg.textContent = j ? j.message + (run ? ` (${Math.round(j.progress * 100)} %)` : "") : ""; msg.style.color = j && j.status === "failed" ? "var(--bad)" : "";
  if (!isP) { $("go").classList.toggle("hidden", !!run); $("cancel").classList.toggle("hidden", !run); }
}
async function loadJobs() {
  const js = await api(`/api/projects/${S.pid}/jobs`);
  const j = js.find((x) => x.kind === "audio"), p = js.find((x) => x.kind === "preview");
  S.job = j && ["running", "queued"].includes(j.status) ? j : null; S.pjob = p && ["running", "queued"].includes(p.status) ? p : null;
  renderJob(j, "audio"); renderJob(p, "preview");
  clearInterval(S.poll);
  if (S.job || S.pjob) S.poll = setInterval(async () => {
    const l = await api(`/api/projects/${S.pid}/jobs`); const a = l.find((x) => x.kind === "audio"), b = l.find((x) => x.kind === "preview");
    renderJob(a, "audio"); renderJob(b, "preview");
    const wasA = S.job, wasP = S.pjob;
    S.job = a && ["running", "queued"].includes(a.status) ? a : null; S.pjob = b && ["running", "queued"].includes(b.status) ? b : null;
    if (wasA && !S.job) { clearInterval(S.poll); await loadAudio(); }
    if (wasP && !S.pjob) { clearInterval(S.poll); if (b.status === "done") showAB(b.result); }
  }, 1000);
}

/* ---------- A/B ---------- */
function showAB(r) {
  const base = `/api/projects/${S.pid}/audio/file/`, t = Date.now();
  $("aA").src = base + "preview-before.m4a?t=" + t; $("aB").src = base + "preview-after.m4a?t=" + t;
  $("ab").classList.remove("hidden"); S.ab = "A"; setAB("A"); $("seek").value = 0;
  $("pmsg").textContent = `Aperçu prêt : brut ${r.lufs_before.toFixed(1)} LUFS · traité ${r.lufs_after.toFixed(1)} LUFS (même volume).`;
}
function setAB(w) {
  const from = S.ab === "A" ? $("aA") : $("aB"), to = w === "A" ? $("aA") : $("aB");
  const playing = !from.paused; const t = from.currentTime;
  from.pause(); S.ab = w; to.currentTime = t; if (playing) to.play();
  $("bA").classList.toggle("on", w === "A"); $("bB").classList.toggle("on", w === "B");
}
const cur = () => (S.ab === "A" ? $("aA") : $("aB"));
$("bA").onclick = () => setAB("A"); $("bB").onclick = () => setAB("B");
$("play").onclick = () => { const a = cur(); if (a.paused) { a.play(); $("play").textContent = "❚❚ Pause"; } else { a.pause(); $("play").textContent = "▶ Lecture"; } };
["aA", "aB"].forEach((id) => { $(id).ontimeupdate = () => { if (cur() !== $(id)) return; const d = $(id).duration || 1; $("seek").value = ($(id).currentTime / d) * 100; $("ptime").textContent = mmss($(id).currentTime) + " / " + mmss(d); }; $(id).onended = () => ($("play").textContent = "▶ Lecture"); });
$("seek").oninput = () => { const a = cur(); a.currentTime = ($("seek").value / 100) * (a.duration || 0); };

/* ---------- actions ---------- */
$("project").onchange = () => { S.pid = $("project").value || null; store("project", S.pid); loadAudio(); };
$("preset").onchange = () => {
  const v = $("preset").value; if (v === "__custom") return;
  const src = v.startsWith("b:") ? S.presets.builtin[v.slice(2)] : S.presets.user[v.slice(2)];
  const keep = { pan: S.settings.pan, music: S.settings.music, balance: S.settings.balance, target_lufs: S.settings.target_lufs };
  S.settings = Object.assign({}, S.presets.defaults, src, keep, { music: Object.assign({}, S.presets.defaults.music, keep.music) });
  drawSliders($("sliders"), SLIDERS, (k) => S.settings[k], (k, x) => (S.settings[k] = x)); $("preset").value = v;
  $("pdel").classList.toggle("hidden", !v.startsWith("u:"));
};
$("psave").onclick = async () => { const n = prompt("Nom du préréglage :"); if (!n) return; try { await api("/api/audio/presets", "PUT", { name: n, settings: current() }); S.presets = await api("/api/audio/presets"); loadPresetsUI(); $("preset").value = "u:" + n; banner("Préréglage enregistré.", "warn"); } catch (e) { fail(e); } };
$("pdel").onclick = async () => { const v = $("preset").value; if (!v.startsWith("u:") || !confirm("Supprimer ce préréglage ?")) return; await api("/api/audio/presets/" + encodeURIComponent(v.slice(2)), "DELETE"); S.presets = await api("/api/audio/presets"); loadPresetsUI(); };
$("pgo").onclick = async () => {
  const m = $("pstart").value.trim().split(":").map(Number); const start = m.length === 2 ? m[0] * 60 + m[1] : m[0] || 0;
  try { banner(""); S.pjob = await api(`/api/projects/${S.pid}/audio/preview`, "POST", { settings: current(), start, duration: +$("pdur").value }); await loadJobs(); } catch (e) { fail(e); }
};
$("go").onclick = async () => { try { banner(""); S.job = await api(`/api/projects/${S.pid}/audio/process`, "POST", { settings: current() }); await loadJobs(); } catch (e) { fail(e); } };
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job.id}/cancel`, "POST").catch(fail);
(async () => { try { S.presets = await api("/api/audio/presets"); loadPresetsUI(); await loadProjects(); } catch (e) { fail(e); } })();
