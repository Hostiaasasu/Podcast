"use strict";
const $ = (id) => document.getElementById(id);
const S = { pid: null, st: null, poll: null, job: null };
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
const gb = (b) => (b >= 1e8 ? (b / 1e9).toFixed(1) + " Go" : (b / 1e6).toFixed(0) + " Mo");

async function loadProjects() {
  const list = await api("/api/projects"); const sel = $("project");
  sel.innerHTML = list.length ? "" : '<option value="">— aucun épisode —</option>';
  for (const p of list) sel.insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  const want = store("project"); if (want && list.some((p) => p.id === want)) sel.value = want;
  S.pid = sel.value || null; await load();
}
$("project").onchange = () => { S.pid = $("project").value; store("project", S.pid); load(); };

async function load() {
  if (!S.pid) return;
  const st = S.st = await api(`/api/projects/${S.pid}/archive`);
  const arch = st.archived;
  $("restorebox").style.display = arch ? "" : "none"; $("archbox").style.display = arch ? "none" : "";
  const z = st.sizes;
  $("sizes").textContent = arch ? "" : `Sur ton Mac : ${gb(z.project)} dans l'épisode (enregistrements ${gb(z.recordings)}, exports ${gb(z.exports)}, calculs ${gb(z.work)})` + (st.imported.length ? ` + ${gb(st.imported_bytes)} de fichiers importés.` : ".");
  if (arch) $("archinfo").textContent = `Archivé le ${st.archive.at.slice(0, 10)} sur : ${st.archive.dest} (${st.archive.files} fichiers, ${gb(st.archive.bytes)}). Ouvre Google Drive pour qu'il soit synchronisé, puis restaure.`;
  const last = (await api("/api/archive/last")).dest;
  const opts = st.destinations.map((d) => `<option value="${esc(d.path)}">${esc(d.label)}</option>`);
  if (last && !st.destinations.some((d) => d.path === last)) opts.unshift(`<option value="${esc(last)}">${esc(last)}</option>`);
  $("dest").innerHTML = opts.length ? opts.join("") : '<option value="">— aucun Drive détecté : choisis un dossier —</option>';
  if (last) $("dest").value = last;
  $("implist").textContent = st.imported.length ? `(${st.imported.length} fichier(s), ${gb(st.imported_bytes)})` : "(aucun)";
  $("delimpbox").style.display = st.imported.length ? "" : "none";
  loadJobs();
}
$("pick").onclick = async () => { try { const r = await api("/api/pick-folder", "POST"); if (r.path) $("destpath").value = r.path; } catch (e) { fail(e); } };
const dest = () => $("destpath").value.trim() || $("dest").value;
$("incl").onchange = () => { $("delimp").disabled = !$("incl").checked; if (!$("incl").checked) $("delimp").checked = false; };

async function loadJobs() {
  const jobs = await api(`/api/projects/${S.pid}/jobs`); const j = jobs.find((x) => x.kind === "archive" || x.kind === "archive-restore");
  if (j && ["running", "queued"].includes(j.status)) track(j.id);
}
function track(id) {
  $("go").disabled = $("restore").disabled = true; $("prog").classList.remove("hidden"); $("cancel").classList.remove("hidden"); S.job = id; clearInterval(S.poll);
  const tick = async () => {
    try {
      const j = (await api(`/api/projects/${S.pid}/jobs`)).find((x) => x.id === id); if (!j) return;
      $("bar").style.width = Math.round(j.progress * 100) + "%"; $("jobmsg").textContent = j.message || "";
      if (!["running", "queued"].includes(j.status)) {
        clearInterval(S.poll); $("prog").classList.add("hidden"); $("cancel").classList.add("hidden"); $("go").disabled = $("restore").disabled = false;
        if (j.status === "failed") banner(j.error || j.message); else if (j.status === "cancelled") banner("Annulé : rien n'a été supprimé.", "warn"); else banner("");
        if (j.status === "done" && j.kind === "archive") $("result").innerHTML = `✅ ${j.message}. <b>Laisse Google Drive finir de synchroniser avant d'éteindre le Mac.</b>`;
        await load();
      }
    } catch (e) { clearInterval(S.poll); fail(e); }
  };
  S.poll = setInterval(tick, 800); tick();
}
$("go").onclick = async () => {
  try {
    banner(""); if (!dest()) throw new Error("Choisis où archiver.");
    const imp = $("delimp").checked;
    if ($("dellocal").checked && !confirm("PodStudio va copier, vérifier, puis SUPPRIMER de ton Mac les enregistrements et exports de cet épisode" + (imp ? " ET les fichiers importés" : "") + ". Continuer ?")) return;
    const j = await api(`/api/projects/${S.pid}/archive`, "POST", { dest: dest(), delete_local: $("dellocal").checked, include_imported: $("incl").checked, delete_imported: imp });
    track(j.id);
  } catch (e) { fail(e); }
};
$("restore").onclick = async () => { try { banner(""); const j = await api(`/api/projects/${S.pid}/archive/restore`, "POST"); track(j.id); } catch (e) { fail(e); } };
$("cancel").onclick = () => S.job && api(`/api/jobs/${S.job}/cancel`, "POST").catch(fail);
loadProjects().catch(fail);
