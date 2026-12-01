"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, poll: null, st: null };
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
const ICON = { todo: "○", running: "…", done: "✓", failed: "✕" };

async function loadProjects() {
  const list = await api("/api/projects"); const sel = $("project");
  sel.innerHTML = list.length ? "" : '<option value="">— aucun épisode : crée-en un sur la page Enregistrer —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  const want = store("project"); if (want && list.some((p) => p.id === want)) sel.value = want;
  S.pid = sel.value || null; await load();
}
$("project").onchange = () => { S.pid = $("project").value; store("project", S.pid); load(); };

async function load() {
  if (!S.pid) { $("go").disabled = true; return; }
  const st = S.st = await api(`/api/projects/${S.pid}/auto`);
  const p = st.plan;
  if (!p.ready) { $("plan").innerHTML = 'Cet épisode est vide. <a href="/studio">Importe les fichiers (micros, vidéos)</a> puis reviens ici.'; $("go").disabled = true; }
  else {
    const parts = [p.mics ? `${p.mics} micro${p.mics > 1 ? "s" : ""}` : "", p.cameras ? `${p.cameras} caméra${p.cameras > 1 ? "s" : ""}` : ""].filter(Boolean).join(" et ");
    $("plan").textContent = "Trouvé : " + parts + ".";
    $("go").disabled = false;
  }
  $("videokind").textContent = p.video === "multicam" ? "(multicaméra : la caméra suit celui qui parle)" : p.video === "rush" ? "(une caméra : coupe les silences et les « euh »)" : "(pas de vidéo dans cet épisode)";
  $("o-video").disabled = !p.video; if (!p.video) $("o-video").checked = false;
  $("o-claude").checked = st.has_key; $("o-claude").disabled = !st.has_key;
  $("keyhint").innerHTML = st.has_key ? "(utilise ta clé : quelques centimes par épisode)" : '(pas de clé : <a href="/clips">ajoute-la sur la page Clips</a> ; sinon des règles locales, moins fines)';
  drawSteps(st); drawTodo(st); loadJobs();
}
function drawSteps(st) {
  const names = Object.keys(st.steps);
  $("steps").innerHTML = names.map((k) => { const s = st.steps[k]; return `<li class="${s.status}"><span class="ic">${ICON[s.status] || "○"}</span><div>${esc(st.labels[k])}${s.message ? `<small>${esc(s.message)}</small>` : ""}</div></li>`; }).join("");
}
function drawTodo(st) {
  const ok = (k) => st.steps[k] && st.steps[k].status === "done";
  const items = [];
  if (ok("clips")) items.push(`<a class="item" href="/clips"><div><b>Valider les clips</b><span>${st.clips.count} moment${st.clips.count > 1 ? "s" : ""} trouvé${st.clips.count > 1 ? "s" : ""}, ${st.clips.approved} approuvé${st.clips.approved > 1 ? "s" : ""}. Garde les bons, rejette les autres, puis exporte.</span></div><span class="go">Ouvrir →</span></a>`);
  if (ok("texts")) items.push(`<a class="item" href="/publish"><div><b>Relire les titres et la description</b><span>Choisis le titre, corrige si besoin, puis prépare le dossier de publication.</span></div><span class="go">Ouvrir →</span></a>`);
  if (ok("video")) items.push(`<a class="item" href="${st.plan.video === "multicam" ? "/multicam" : "/rush"}"><div><b>Regarder le montage vidéo</b><span>Vérifie le résultat ; tu peux corriger les plans si un passage ne va pas.</span></div><span class="go">Ouvrir →</span></a>`);
  if (ok("audio")) items.push(`<a class="item" href="/audio"><div><b>Écouter le son</b><span>Compare avant / après si tu veux ajuster la voix.</span></div><span class="go">Ouvrir →</span></a>`);
  $("review").classList.toggle("hidden", !items.length); $("todo").innerHTML = items.join("");
}
async function loadJobs() {
  const jobs = await api(`/api/projects/${S.pid}/jobs`); const j = jobs.find((x) => x.kind === "auto");
  if (j && ["running", "queued"].includes(j.status)) track(j.id);
}
function track(id) {
  $("go").disabled = true; $("prog").classList.remove("hidden"); $("cancel").classList.remove("hidden"); S.job = id; clearInterval(S.poll);
  const tick = async () => {
    try {
      const j = (await api(`/api/projects/${S.pid}/jobs`)).find((x) => x.id === id); if (!j) return;
      $("bar").style.width = Math.round(j.progress * 100) + "%"; $("jobmsg").textContent = j.message || "";
      const st = await api(`/api/projects/${S.pid}/auto`); drawSteps(st);
      if (!["running", "queued"].includes(j.status)) {
        clearInterval(S.poll); $("prog").classList.add("hidden"); $("cancel").classList.add("hidden");
        if (j.status === "failed") banner(j.error || j.message); else banner("");
        await load();
      }
    } catch (e) { clearInterval(S.poll); fail(e); }
  };
  S.poll = setInterval(tick, 1000); tick();
}
$("go").onclick = async () => {
  try { banner(""); const j = await api(`/api/projects/${S.pid}/auto`, "POST", { options: { video: $("o-video").checked, claude: $("o-claude").checked } }); track(j.id); }
  catch (e) { fail(e); }
};
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job}/cancel`, "POST").catch(fail);
loadProjects().catch(fail);
