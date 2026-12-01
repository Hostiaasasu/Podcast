"""Montage multicaméra : plan automatique -> validation -> MP4 haute qualité + EDL + FCPXML."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import numpy as np

from .. import media as M
from ..audio import master as AM, process as P
from ..brand import load_brand, validate as validate_brand
from ..media import MediaError, run_ffmpeg
from ..pipeline import _env
from ..project import ProjectStore
from ..rush import face as F, subs as S
from ..rush.render import QUALITY, fr_string
from ..transcript import load_json
from ..util import atomic_write_json, now_iso
from . import director as D
from . import timeline as TL

RESOLUTIONS = {"1080p": (1920, 1080), "720p": (1280, 720)}

DEFAULTS: dict = {
    "director": D.DEFAULTS,
    "resolution": "1080p",
    "quality": "high",
    "codec": "h264",           # h264 | hevc
    "subtitles": True,
    "logo": True,
    "audio": {},               # réglages audio (phase 3) : vide = préréglage « Naturel »
}


def normalize(raw: dict | None) -> dict:
    s = copy.deepcopy(DEFAULTS)
    for k, v in (raw or {}).items():
        if k == "director":
            s["director"] = D.normalize(v)
        elif k in s:
            s[k] = v
    s["director"] = D.normalize(s["director"])
    if s["resolution"] not in RESOLUTIONS:
        s["resolution"] = "1080p"
    if s["quality"] not in QUALITY:
        s["quality"] = "high"
    if s["codec"] not in ("h264", "hevc"):
        s["codec"] = "h264"
    return s


# ----------------------------------------------------------------------------- caméras
def guess_roles(cameras: list[dict], speakers: list[str]) -> dict[str, dict]:
    """Devine plan large / serré d'après les noms de fichiers ; l'utilisateur corrige dans l'interface."""
    out: dict[str, dict] = {}
    for c in cameras:
        n = (c["label"] + " " + c["name"]).lower()
        if any(w in n for w in ("large", "wide", "plan g", "cadre g", "master")):
            out[c["id"]] = {"kind": "wide"}
            continue
        sp = next((s for s in speakers if s.lower() in n), None)
        if sp:
            out[c["id"]] = {"kind": "close", "speaker": sp}
    return out


def camera_setup(proj: dict) -> tuple[dict, list[dict], list[dict]]:
    """({"wide": id|None, "close": {speaker: id}}, caméras utilisées, caméras sans rôle)."""
    cams = [m for m in proj.get("media", []) if m["role"] == "camera"]
    mics = [m for m in proj.get("media", []) if m["role"] == "mic"]
    guessed = guess_roles(cams, [m["label"] for m in mics])
    setup: dict = {"wide": None, "close": {}}
    used, todo = [], []
    for c in cams:
        r = c.get("shot") or guessed.get(c["id"])
        if not r or r.get("kind") == "ignore":
            if not r:
                todo.append(c)
            continue
        if r["kind"] == "wide":
            setup["wide"] = c["id"]
        elif r["kind"] == "close" and r.get("speaker"):
            setup["close"][r["speaker"]] = c["id"]
        else:
            todo.append(c)
            continue
        used.append(c)
    return setup, used, todo


def _sync_of(proj: dict, c: dict) -> dict:
    s = proj.get("sync", {}).get(c["id"])
    if not s or not s.get("ok"):
        raise MediaError(f"La caméra « {c['label']} » n'est pas synchronisée sur les micros. Lance l'analyse "
                         "(page « Importer & transcrire ») ; si elle échoue, refais un clap ou garde le bip de synchro.")
    return s


def _fps_value(fr: str) -> float:
    if "/" in fr:
        a, b = fr.split("/")
        return int(a) / int(b)
    return float(fr)


# ----------------------------------------------------------------------------- plan
def plan_multicam(ctx, store: ProjectStore, pid: str, settings: dict | None) -> dict:
    s = normalize(settings)
    proj = store.load(pid)
    mics = [m for m in proj.get("media", []) if m["role"] == "mic"]
    if not mics:
        raise MediaError("Aucun micro (WAV) dans cet épisode : le montage multicam décide d'après qui parle sur les micros.")
    setup, used, todo = camera_setup(proj)
    if not used:
        raise MediaError("Aucune caméra n'a de rôle (plan large / serré sur quelqu'un) : attribue-les d'abord.")
    work = store.work_dir(pid)
    envs = {m["label"]: _env(work, "mic:" + m["hash"], [m["path"]], m["duration"], ctx) for m in mics}
    duration = max(m["duration"] for m in mics)
    avail, syncs = {}, {}
    for c in used:
        sy = _sync_of(proj, c)
        syncs[c["id"]] = sy
        off, sc = sy["offset_s"], sy["scale"]
        avail[c["id"]] = ((0.0 - off) / sc + 0.4, (c["duration"] - off) / sc - 0.4)     # marge de sécurité
    first = next(c for c in used if c["id"] == (setup["wide"] or list(setup["close"].values())[0]))
    fps = _fps_value(fr_string(first["fps"] or 25.0))
    plan = D.build_plan(envs, setup, avail, duration, fps, s["director"])
    plan["cameras"] = setup
    store.mutate(pid, lambda d: d.setdefault("multicam", {}).update({"settings": s, "plan": plan, "at": now_iso()}))
    return plan


def save_shots(store: ProjectStore, pid: str, shots: list[dict], zooms: list[dict] | None) -> dict:
    """Enregistre le montage corrigé à la main (contrôlé) ; les zooms hors plans sont écartés."""
    proj = store.load(pid)
    mc = proj.get("multicam") or {}
    if not mc.get("plan"):
        raise MediaError("Génère d'abord le montage automatique.")
    mics = [m for m in proj.get("media", []) if m["role"] == "mic"]
    ids = {c["id"] for c in proj.get("media", []) if c["role"] == "camera"}
    ok = D.validate_shots(shots, ids, max(m["duration"] for m in mics))
    plan = dict(mc["plan"])
    plan["shots"] = ok
    plan["zooms"] = [z for z in (zooms if zooms is not None else plan.get("zooms", []))
                     if any(s["a"] <= z["t"] < s["b"] and s["kind"] == "close" for s in ok)]
    plan["trim"] = [ok[0]["a"], ok[-1]["b"]]
    plan["manual"] = True
    store.mutate(pid, lambda d: d["multicam"].update({"plan": plan, "at": now_iso()}))
    return plan


# ----------------------------------------------------------------------------- expressions ffmpeg
def _piece(terms: list[tuple[float, float, float, float]]) -> str:
    """Somme de morceaux linéaires (t0, t1, v0, v1) ; 0 en dehors."""
    out = []
    for t0, t1, v0, v1 in terms:
        if t1 - t0 < 1e-6:
            continue
        body = f"{v0:.5f}" if abs(v1 - v0) < 1e-7 else f"({v0:.5f}+({v1 - v0:.5f})*(t-{t0:.5f})/{t1 - t0:.5f})"
        out.append(f"gte(t,{t0:.5f})*lt(t,{t1:.5f})*{body}")
    return "+".join(out) or "0"


def zoom_terms(shots: list[dict], zooms: list[dict], t0: float) -> list[tuple[float, float, float, float]]:
    """Courbe de zoom (valeur - 1) en temps de sortie : bosse douce par événement, coupée aux limites du plan."""
    terms = []
    for z in zooms:
        sh = next((s for s in shots if s["a"] <= z["t"] < s["b"] and s["kind"] == "close"), None)
        if sh is None:
            continue
        a, b = sh["a"] - t0, sh["b"] - t0
        tp = z["t"] - t0
        k = [(tp - z["up"], 0.0), (tp, z["amp"]), (tp + z["hold"], z["amp"]), (tp + z["hold"] + z["down"], 0.0)]
        k = [(min(max(t, a), b), v) for t, v in k]
        if k[0][0] >= k[1][0]:
            continue
        if k[3][0] <= k[2][0]:
            k[3] = (min(b, k[2][0] + 0.12), 0.0)
        for (ta, va), (tb, vb) in zip(k, k[1:]):
            terms.append((ta, tb, va, vb))
    return terms


def video_graph(order: list[str], shots: list[dict], zooms: list[dict], cams: dict[str, dict], anchors: dict,
                W: int, H: int, fr: str, t0: float, total: float, ass: Path | None, fonts: Path | None,
                logo: bool, out_logo_idx: int | None) -> tuple[str, str]:
    """Renvoie (graphe filtre, contenu du fichier sendcmd). `order` = ids des caméras, dans l'ordre des entrées."""
    parts = []
    for i, cid in enumerate(order):
        c = cams[cid]
        off, sc = c["offset_s"], c["scale"]
        parts.append(
            f"[{i}:v]setpts=PTS-STARTPTS,setpts='((PTS*TB-({off:.6f}))/{sc:.9f}-({t0:.6f}))/TB',trim=start=0,"
            f"fps=fps={fr}:start_time=0,tpad=stop_mode=clone:stop_duration={total + 5:.3f},"
            f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic,crop={W}:{H},setsar=1,format=yuv420p[c{i}]")
    n = len(order)
    cmds = []
    first = order.index(shots[0]["cam"])
    for sh in shots[1:]:
        cmds.append(f"{sh['a'] - t0:.4f} streamselect map {order.index(sh['cam'])};")
    if n == 1:                                        # une seule caméra : streamselect exige au moins 2 entrées
        chain = "[c0]null"
    else:
        send = "[c0]sendcmd=f=CMDFILE[c0s];" if cmds else ""
        names = ["c0s" if (i == 0 and cmds) else f"c{i}" for i in range(n)]
        chain = f"{send}" + "".join(f"[{x}]" for x in names) + f"streamselect=inputs={n}:map={first}"
    zt = zoom_terms(shots, zooms, t0)
    if zt:
        zz = f"(1+{_piece(zt)})"
        cx = "+".join(f"gte(t,{s['a'] - t0:.5f})*lt(t,{s['b'] - t0:.5f})*{anchors.get(s['cam'], (0.5, 0.42))[0]:.4f}" for s in shots)
        cy = "+".join(f"gte(t,{s['a'] - t0:.5f})*lt(t,{s['b'] - t0:.5f})*{anchors.get(s['cam'], (0.5, 0.42))[1]:.4f}" for s in shots)
        sw, sh_ = f"(trunc({W}*{zz}/2)*2)", f"(trunc({H}*{zz}/2)*2)"
        chain += (f",scale=w='{sw}':h='{sh_}':eval=frame:flags=bicubic,"
                  f"crop=w={W}:h={H}:x='max(0,min({sw}-{W},({cx})*{sw}-{W}/2))':y='max(0,min({sh_}-{H},({cy})*{sh_}-0.45*{H}))'")
    if ass is not None:
        chain += f",subtitles=filename='{ass}':fontsdir='{fonts}'"
    chain += ",format=yuv420p"
    if logo and out_logo_idx is not None:
        pos = f"W-w-{int(W * 0.04)}:{int(H * 0.04)}"
        graph = ";".join(parts) + ";" + chain + f"[vb];[{out_logo_idx}:v]format=rgba,scale={int(W * 0.12)}:-1[lg];[vb][lg]overlay={pos}:format=auto,format=yuv420p[vout]"
    else:
        graph = ";".join(parts) + ";" + chain + "[vout]"
    return graph, "\n".join(cmds) + ("\n" if cmds else "")


def encoder_args(codec: str, quality: str, fps: float) -> list[str]:
    q = QUALITY[quality]
    g = str(int(round(fps)) or 25)
    common = ["-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
              "-g", g, "-movflags", "+faststart"]
    mac = sys.platform == "darwin"
    if codec == "hevc":
        if mac and M.has_encoder("hevc_videotoolbox"):
            return ["-c:v", "hevc_videotoolbox", "-b:v", q["bitrate"], "-tag:v", "hvc1", "-allow_sw", "1"] + common
        import os
        return ["-c:v", "libx265", "-preset", os.environ.get("PODSTUDIO_X264_PRESET", "medium"), "-crf", str(q["crf"] + 3),
                "-tag:v", "hvc1"] + common
    if mac and M.has_encoder("h264_videotoolbox"):
        return ["-c:v", "h264_videotoolbox", "-b:v", q["bitrate"], "-maxrate", q["bitrate"], "-allow_sw", "1", "-profile:v", "high"] + common
    import os
    return ["-c:v", "libx264", "-preset", os.environ.get("PODSTUDIO_X264_PRESET", "medium"), "-crf", str(q["crf"]),
            "-profile:v", "high"] + common


def camera_anchor(path: str, duration: float) -> tuple[float, float]:
    """Où zoomer sur une caméra : médiane de la position du visage (échantillonné lentement)."""
    try:
        s = F.sample_faces(path, duration, fps=0.25)
        ok = ~np.isnan(s[:, 1])
        if ok.sum() >= 2:
            return float(np.median(s[ok, 1])), float(np.median(s[ok, 2]))
    except Exception:  # noqa: BLE001
        pass
    return 0.5, 0.42


# ----------------------------------------------------------------------------- rendu
def run_multicam(ctx, store: ProjectStore, pid: str, settings: dict | None, name: str = "multicam") -> dict:
    s = normalize(settings)
    proj = store.load(pid)
    mc = proj.get("multicam") or {}
    if not mc.get("plan"):
        ctx.progress(0.0, "Calcul du montage automatique…")
        plan_multicam(ctx, store, pid, s)
        mc = store.load(pid)["multicam"]
    plan = mc["plan"]
    shots, zooms = plan["shots"], plan.get("zooms", [])
    proj = store.load(pid)
    cams_media = {c["id"]: c for c in proj["media"] if c["role"] == "camera"}
    order = []
    for sh in shots:
        if sh["cam"] not in order:
            order.append(sh["cam"])
    for cid in order:
        if not Path(cams_media[cid]["path"]).exists():
            raise MediaError(f"Le fichier « {cams_media[cid]['name']} » est introuvable (disque externe débranché ?).")
    cams = {}
    for cid in order:
        sy = _sync_of(proj, cams_media[cid])
        c = cams_media[cid]
        cams[cid] = {"name": c["name"], "reel": f"CAM{len(cams) + 1}", "path": c["path"], "duration": c["duration"],
                     "offset_s": sy["offset_s"], "scale": sy["scale"]}
    t0, t1 = shots[0]["a"], shots[-1]["b"]
    total = t1 - t0
    W, H = RESOLUTIONS[s["resolution"]]
    first_cam = cams_media[order[0]]
    fps = plan.get("fps") or _fps_value(fr_string(first_cam["fps"] or 25.0))
    fr = fr_string(fps) if abs(fps - round(fps)) > 0.02 else str(int(round(fps)))
    work = store.work_dir(pid) / "multicam"
    work.mkdir(exist_ok=True)
    outdir = store.path(pid) / "exports"
    outdir.mkdir(exist_ok=True)

    # 1. audio : mixage final des micros (sans musique : il doit rester calé sur le temps des micros)
    class _Sub:
        cancel = ctx.cancel

        def progress(self, p, m=None):
            ctx.progress(0.02 + 0.28 * p, m)

        def check(self):
            ctx.check()
    audio_rep = AM.run_audio(_Sub(), store, pid, s["audio"] or P.PRESETS["Naturel (recommandé)"], None,
                             "multicam-audio", with_music=False)
    audio_path = Path(audio_rep["file"])

    # 2. ancres de zoom (visage de chaque caméra serrée)
    anchors = {}
    if zooms:
        ctx.progress(0.31, "Repérage des visages pour les zooms…")
        for cid in order:
            if any(sh["cam"] == cid and sh["kind"] == "close" for sh in shots):
                anchors[cid] = camera_anchor(cams[cid]["path"], cams[cid]["duration"])

    # 3. sous-titres
    ass = fonts = None
    brand = validate_brand(load_brand())
    if s["subtitles"]:
        t = load_json(store.path(pid) / "transcript" / "transcript.json")
        if t and t.get("timebase") == "mic":
            words = [dict(w, start=w["start"] - t0, end=w["end"] - t0) for w in t["words"] if t0 <= w["start"] < t1]
            ass, fonts = S.write_subs(words, brand, W, H, work / "subs", "subs")
    logo_ok = bool(s["logo"] and brand.get("logo") and Path(brand["logo"]).is_file())
    n_in = len(order) + 1
    graph, cmds = video_graph(order, shots, zooms, cams, anchors, W, H, fr, t0, total, ass, fonts, logo_ok,
                              n_in + 0 if logo_ok else None)
    cmdf = work / "switch.txt"
    cmdf.write_text(cmds, encoding="utf-8")
    graph = graph.replace("CMDFILE", str(cmdf))
    script = work / "graph.txt"
    script.write_text(graph, encoding="utf-8")

    # 4. rendu
    pre = ["-hwaccel", "videotoolbox"] if sys.platform == "darwin" else []
    args = []
    for cid in order:
        args += pre + ["-i", cams[cid]["path"]]
    args += ["-ss", f"{t0:.4f}", "-t", f"{total:.4f}", "-i", str(audio_path)]
    if logo_ok:
        args += ["-i", brand["logo"]]
    dst = outdir / f"{name}-16x9.mp4"
    part = dst.with_name(dst.stem + ".part.mp4")
    args += ["-filter_complex_script", str(script), "-map", "[vout]", "-map", f"{len(order)}:a", "-c:a", "aac",
             "-b:a", "256k", "-ar", "48000"] + encoder_args(s["codec"], s["quality"], fps) + \
        ["-r", fr, "-t", f"{total:.4f}", "-f", "mp4", str(part)]
    try:
        run_ffmpeg(args, total, lambda f: ctx.progress(0.35 + 0.55 * f, "Montage multicaméra…"), ctx.cancel)
        part.replace(dst)
    finally:
        part.unlink(missing_ok=True)

    # 5. ligne de temps éditable
    ctx.progress(0.93, "Export EDL et FCPXML…")
    title = proj.get("name", "Épisode")
    audio_name = audio_path.name
    (outdir / f"{name}.edl").write_text(TL.to_edl(shots, cams, audio_name, fps, title), encoding="utf-8")
    (outdir / f"{name}.fcpxml").write_text(TL.to_fcpxml(
        shots, cams, {"name": audio_name, "path": str(audio_path), "duration": M.probe(audio_path).duration}, fps, W, H, title),
        encoding="utf-8")
    final = M.probe(dst)
    report = {"files": {"mp4": str(dst), "edl": str(outdir / f"{name}.edl"), "fcpxml": str(outdir / f"{name}.fcpxml")},
              "stats": plan["stats"], "duration_s": round(final.duration, 2), "expected_s": round(total, 2),
              "size": [final.width, final.height], "audio": {"lufs": audio_rep["lufs"], "true_peak": audio_rep["true_peak"]},
              "settings": s, "at": now_iso()}
    atomic_write_json(outdir / f"{name}.json", report)
    store.mutate(pid, lambda d: d["multicam"].update({"result": report, "settings": s}))
    ctx.progress(1.0, f"Terminé : {final.duration / 60:.1f} min, {plan['stats']['shots']} plans")
    return report


def export_timeline(store: ProjectStore, pid: str, name: str = "multicam") -> dict:
    """Réécrit EDL + FCPXML d'après le montage actuel (corrections manuelles comprises), sans refaire le rendu vidéo."""
    proj = store.load(pid)
    mc = proj.get("multicam") or {}
    plan = mc.get("plan")
    audio = store.path(pid) / "audio" / "multicam-audio.wav"
    if not plan or not audio.exists():
        raise MediaError("Génère le montage une première fois (bouton « Rendre ») : la ligne de temps a besoin du mixage audio.")
    shots = plan["shots"]
    cams_media = {c["id"]: c for c in proj["media"] if c["role"] == "camera"}
    cams = {}
    for sh in shots:
        if sh["cam"] not in cams:
            c = cams_media[sh["cam"]]
            sy = _sync_of(proj, c)
            cams[sh["cam"]] = {"name": c["name"], "reel": f"CAM{len(cams) + 1}", "path": c["path"], "duration": c["duration"],
                               "offset_s": sy["offset_s"], "scale": sy["scale"]}
    fps = plan.get("fps") or 25.0
    W, H = RESOLUTIONS[normalize(mc.get("settings"))["resolution"]]
    outdir = store.path(pid) / "exports"
    outdir.mkdir(exist_ok=True)
    title = proj.get("name", "Épisode")
    (outdir / f"{name}.edl").write_text(TL.to_edl(shots, cams, audio.name, fps, title), encoding="utf-8")
    (outdir / f"{name}.fcpxml").write_text(TL.to_fcpxml(
        shots, cams, {"name": audio.name, "path": str(audio), "duration": M.probe(audio).duration}, fps, W, H, title), encoding="utf-8")
    return {"edl": str(outdir / f"{name}.edl"), "fcpxml": str(outdir / f"{name}.fcpxml")}
