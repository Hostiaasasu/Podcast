"""Mode « rush simple » : une vidéo -> coupes auto, audio propre à -16 LUFS, cadrage visage, sous-titres, 16:9 et 9:16."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np

from .. import media as M
from ..audio import process as P
from ..brand import load_brand, validate as validate_brand
from ..media import Cancelled, MediaError, run_ffmpeg
from ..pipeline import _env
from ..project import ProjectStore
from ..transcript import load_json
from ..util import atomic_write_json, now_iso
from . import edl as E
from .. import remotion as R_remotion
from . import face as F
from . import subs as S
from .frames import frame_times

FORMATS = {"16:9": (1920, 1080), "9:16": (1080, 1920)}
QUALITY = {"standard": {"bitrate": "12M", "crf": 20}, "high": {"bitrate": "20M", "crf": 17},
           "max": {"bitrate": "25M", "crf": 15}}     # 25M = recommandation Spotify en 1080p

DEFAULTS: dict = {
    "cuts": E.DEFAULTS,
    "audio": {"clean": True, "target_lufs": -16.0, "hp_hz": 80, "denoise_db": 8, "deesser": 0.4,
              "eq_mud_db": -1.0, "eq_presence_db": 1.0, "comp_threshold_db": -20, "comp_ratio": 2.2},
    "face_follow": True,
    "zoom_pct": 8,                    # zoom doux, en alternance à chaque coupe (masque les « jump cuts »)
    "subtitles": True,
    "logo": True,
    "formats": ["16:9", "9:16"],
    "quality": "high",
    "engine": "ffmpeg",               # ffmpeg (rapide) | remotion (animations, clips courts)
    "title": {"text": "", "sub": "", "seconds": 3.2},   # carte de titre (moteur Remotion)
    "remotion_max_s": 900,            # au-delà, Remotion est trop lent : on refuse proprement
    "keywords": [],                   # mots à mettre en valeur dans les sous-titres animés
    "restore": [],                    # passages retirés que l'utilisateur a remis
}


def normalize(raw: dict | None) -> dict:
    s = copy.deepcopy(DEFAULTS)
    raw = raw or {}
    for k, v in raw.items():
        if k == "cuts":
            s["cuts"] = E.normalize(v)
        elif k == "audio" and isinstance(v, dict):
            s["audio"].update({kk: vv for kk, vv in v.items() if kk in s["audio"]})
        elif k in s:
            s[k] = v
    s["cuts"] = E.normalize(s["cuts"])
    s["zoom_pct"] = float(min(25, max(0, s["zoom_pct"])))
    s["formats"] = [f for f in s["formats"] if f in FORMATS] or ["16:9"]
    if s["quality"] not in QUALITY:
        s["quality"] = "high"
    if s["engine"] not in ("ffmpeg", "remotion"):
        s["engine"] = "ffmpeg"
    t = s.get("title") or {}
    s["title"] = {"text": str(t.get("text", ""))[:90], "sub": str(t.get("sub", ""))[:90],
                  "seconds": float(min(8, max(1, t.get("seconds", 3.2) or 3.2)))}
    a = s["audio"]
    a["target_lufs"] = float(min(-10, max(-24, a["target_lufs"])))
    return s


# ----------------------------------------------------------------------------- plan (rapide, sans rendu)
def _media(store: ProjectStore, pid: str, mid: str | None) -> dict:
    proj = store.load(pid)
    cams = [m for m in proj.get("media", []) if m["role"] == "camera"]
    m = next((c for c in cams if c["id"] == mid), None) if mid else (cams[0] if cams else None)
    if not m:
        raise MediaError("Importe d'abord une vidéo (page « Importer & transcrire »).")
    if not m["has_audio"]:
        raise MediaError("Cette vidéo n'a pas de son : impossible de repérer les silences.")
    if not Path(m["path"]).exists():
        raise MediaError(f"Le fichier « {m['name']} » est introuvable (disque externe débranché ?).")
    return m


def _words(store: ProjectStore, pid: str, m: dict) -> list[dict]:
    t = load_json(store.path(pid) / "transcript" / "transcript.json")
    if t is None:
        raise MediaError("Cette vidéo n'est pas encore transcrite : lance l'analyse (page « Importer & transcrire »).")
    if t.get("timebase") != f"camera:{m['id']}":
        raise MediaError("La transcription ne vient pas du son de cette vidéo (des micros séparés sont importés). "
                         "Le mode rush est prévu pour une vidéo seule : retire les micros ou relance l'analyse.")
    return t["words"]


def plan_rush(ctx, store: ProjectStore, pid: str, media_id: str | None, settings: dict | None) -> dict:
    """Calcule les coupes (sans rendre) : durée finale, passages retirés, à valider par l'utilisateur."""
    s = normalize(settings)
    m = _media(store, pid, media_id)
    words = _words(store, pid, m)
    work = store.work_dir(pid)
    (work / "rush").mkdir(exist_ok=True)
    fp = work / "rush" / f"frames-{m['hash']}.npy"
    if fp.exists():
        pts = np.load(fp)
    else:
        pts = frame_times(m["path"])
        np.save(fp, pts)
    env = _env(work, "cam:" + m["hash"], [m["path"]], m["duration"], ctx)
    edl = E.build_edl(words, m["duration"], pts, env, s["cuts"])
    edl = E.apply_restore(edl, s["restore"], pts, words)
    edl["media_id"] = m["id"]
    store.mutate(pid, lambda d: d.setdefault("rush", {}).update({"settings": s, "edl": edl, "media_id": m["id"], "at": now_iso()}))
    return edl


# ----------------------------------------------------------------------------- expressions ffmpeg
def _sel_expr(segs: list[dict]) -> str:
    return "+".join(f"gte(t,{s['a']:.5f})*lt(t,{s['b']:.5f})" for s in segs)


def _lin_terms(points: list[tuple[float, float]]) -> list[str]:
    out = []
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        if t1 - t0 < 1e-6:
            continue
        if abs(v1 - v0) < 1e-6:
            body = f"{v0:.5f}"
        else:
            body = f"({v0:.5f}+({v1 - v0:.5f})*(t-{t0:.5f})/{t1 - t0:.5f})"
        out.append(f"gte(t,{t0:.5f})*lt(t,{t1:.5f})*{body}")
    return out


def plan_crop(segs: list[dict], path: dict | None, zoom_pct: float) -> dict:
    """Expressions Z(t) (zoom), CX(t), CY(t) (centre du cadrage, 0..1) sur la durée de la vidéo finale."""
    starts = E.out_times(segs)
    zt, cxt, cyt = [], [], []
    for i, (sg, t0) in enumerate(zip(segs, starts)):
        t1 = t0 + sg["b"] - sg["a"]
        if i == len(segs) - 1:
            t1 += 1.0
        z = 1.0 + zoom_pct / 100.0 * (i % 2)
        zt.append(f"gte(t,{t0:.5f})*lt(t,{t1:.5f})*{z:.4f}")
        if path is None:
            cxt.append(f"gte(t,{t0:.5f})*lt(t,{t1:.5f})*0.5")
            cyt.append(f"gte(t,{t0:.5f})*lt(t,{t1:.5f})*0.42")
            continue
        tg = np.concatenate([np.arange(sg["a"], sg["b"], 0.5), [sg["b"]]])
        cx = np.interp(tg, path["t"], path["cx"])
        cy = np.interp(tg, path["t"], path["cy"])
        keep = F.rdp(tg, [cx, cy], 0.004)
        pts_x = [(t0 + (tg[k] - sg["a"]), float(cx[k])) for k in keep]
        pts_y = [(t0 + (tg[k] - sg["a"]), float(cy[k])) for k in keep]
        if i == len(segs) - 1:
            pts_x[-1] = (pts_x[-1][0] + 1.0, pts_x[-1][1])
            pts_y[-1] = (pts_y[-1][0] + 1.0, pts_y[-1][1])
        cxt += _lin_terms(pts_x) or [f"gte(t,{t0:.5f})*lt(t,{t1:.5f})*{cx[0]:.5f}"]
        cyt += _lin_terms(pts_y) or [f"gte(t,{t0:.5f})*lt(t,{t1:.5f})*{cy[0]:.5f}"]
    return {"Z": "+".join(zt), "CX": "+".join(cxt), "CY": "+".join(cyt)}


def fr_string(fps: float) -> str:
    for n, d in ((24000, 1001), (30000, 1001), (60000, 1001)):
        if abs(fps - n / d) < 0.02:
            return f"{n}/{d}"
    return str(int(round(fps)) or 30)


def video_graph(src_w: int, src_h: int, out_w: int, out_h: int, segs: list[dict], crop: dict | None,
                fps: float, ass: Path | None, fonts: Path | None, logo: dict | None, simple: bool) -> str:
    sel = _sel_expr(segs)
    head = f"[0:v]setpts=PTS-STARTPTS,select='{sel}',setpts=N/({fr_string(fps)}*TB)"
    base = max(out_w / src_w, out_h / src_h)
    if simple:      # 16:9 -> 16:9 sans zoom ni suivi : simple mise à l'échelle
        chain = f"{head},scale={out_w}:{out_h}:flags=bicubic"
    else:
        # Tailles écrites explicitement (et non `iw`/`ih`) : après un `scale eval=frame`, `crop` garderait
        # la largeur d'entrée initiale et décalerait le cadrage pendant les segments zoomés.
        zz = f"max(1,{crop['Z']})"
        sw = f"(trunc({base:.6f}*{src_w}*{zz}/2)*2)"
        sh = f"(trunc({base:.6f}*{src_h}*{zz}/2)*2)"
        chain = (f"{head},scale=w='{sw}':h='{sh}':eval=frame:flags=bicubic,"
                 f"crop=w={out_w}:h={out_h}:x='max(0,min({sw}-{out_w},({crop['CX']})*{sw}-{out_w}/2))':"
                 f"y='max(0,min({sh}-{out_h},({crop['CY']})*{sh}-0.38*{out_h}))'")
    chain += ",setsar=1"
    if ass is not None:
        chain += f",subtitles=filename='{ass}':fontsdir='{fonts}'"
    chain += ",format=yuv420p"
    if logo:
        pos = {"top-right": f"W-w-{int(out_w * 0.04)}:{int(out_h * 0.04)}", "top-left": f"{int(out_w * 0.04)}:{int(out_h * 0.04)}",
               "bottom-right": f"W-w-{int(out_w * 0.04)}:H-h-{int(out_h * 0.04)}"}.get(logo["position"], "W-w-40:40")
        return (f"{chain}[vb];[2:v]format=rgba,scale={int(out_w * 0.14)}:-1[lg];[vb][lg]overlay={pos}:format=auto,"
                "format=yuv420p[vout]")
    return chain + "[vout]"


# ----------------------------------------------------------------------------- audio
def _declick_curve(segs: list[dict], total_s: float, half_ms: float = 3.0) -> np.ndarray:
    """Gain (dB, 100 Hz) trop grossier pour des fondus de 3 ms : on écrit directement du linéaire à 2 kHz."""
    n = int((total_s + 2) * P.GAIN_SR)
    g = np.ones(n, dtype=np.float32)
    h = max(2, int(half_ms / 1000 * P.GAIN_SR))
    for t in E.out_times(segs)[1:]:
        c = int(round(t * P.GAIN_SR))
        for k in range(-h, h + 1):
            if 0 <= c + k < n:
                g[c + k] = min(g[c + k], 0.5 * (1 - math.cos(math.pi * min(1.0, abs(k) / h))))
    return g


def render_audio(ctx, store: ProjectStore, pid: str, m: dict, segs: list[dict], s: dict, prog) -> tuple[Path, dict]:
    """Audio nettoyé -> coupé aux mêmes instants que la vidéo -> fondus anti-clic -> -16 LUFS + limiteur."""
    P.check_filters()
    work = store.work_dir(pid) / "rush"
    work.mkdir(exist_ok=True)
    a = s["audio"]
    info = M.probe(m["path"])
    # 1. nettoyage (en cache)
    ck = hashlib.sha1(json.dumps([m["hash"], {k: a[k] for k in a if k != "target_lufs"}], sort_keys=True).encode()).hexdigest()[:12]
    clean = work / f"clean-{ck}.flac"
    if not clean.exists():
        env = _env(store.work_dir(pid), "cam:" + m["hash"], [m["path"]], m["duration"], ctx)
        if a["clean"]:
            ps = P.normalize_settings({k: a[k] for k in a if k != "clean"})
            pre, post = P.track_chain(ps, P.noise_floor_db(env))
            chain = ",".join(x for x in (pre, post) if x and x != "anull")
        else:
            chain = "anull"
        mono = "pan=mono|c0=0.5*c0+0.5*c1," if info.channels == 2 else ("pan=mono|c0=c0," if info.channels == 1 else "")
        graph = f"[0:a:0]{mono}aresample={P.SR},aformat=sample_fmts=fltp:sample_rates={P.SR}:channel_layouts=mono,{chain}[out]"
        part = clean.with_name(clean.stem + ".part.flac")
        try:
            run_ffmpeg(["-i", m["path"], "-filter_complex", graph, "-map", "[out]", "-c:a", "flac", "-sample_fmt", "s32",
                        "-f", "flac", str(part)], m["duration"], lambda f: prog(f * 0.5, "Nettoyage de l'audio…"), ctx.cancel)
            part.replace(clean)
        finally:
            part.unlink(missing_ok=True)
    # 2. coupes aux mêmes instants que la vidéo + fondus anti-clic
    total = sum(sg["b"] - sg["a"] for sg in segs)
    gain_f = work / "declick.f32"
    _declick_curve(segs, total).astype("<f4").tofile(str(gain_f))
    sel = _sel_expr(segs)

    def graph(gain_db: float, limiter_db: float | None) -> tuple[list[str], str]:
        g = (f"[0:a]aformat=sample_fmts=fltp:sample_rates={P.SR}:channel_layouts=mono,asetpts=PTS-STARTPTS,"
             f"asetnsamples=n=24:p=0,aselect='{sel}',asetpts=N/SR/TB[sel];"
             f"[1:a]aresample={P.SR},aformat=sample_fmts=fltp:sample_rates={P.SR}:channel_layouts=mono[g];"
             f"[sel][g]amultiply,pan=stereo|c0=c0|c1=c0,volume={gain_db:.3f}dB")
        if limiter_db is not None:
            g += f",alimiter=limit={P._lin(limiter_db):.5f}:attack=5:release=60:level=0"
        return ["-i", str(clean), "-f", "f32le", "-ar", str(P.GAIN_SR), "-ac", "1", "-i", str(gain_f)], g + "[out]"

    prog(0.55, "Mesure du volume…")
    ins, g = graph(0.0, None)
    first = P.measure_loudness(ins, g, "out", ctx.cancel)
    gain = a["target_lufs"] - first["lufs"]
    lim = -1.3
    out = work / f"audio-{hashlib.sha1((ck + sel).encode()).hexdigest()[:12]}.flac"
    res = {}
    for attempt in range(4):
        ctx.check()
        ins, g = graph(gain, lim)
        part = out.with_name(out.stem + ".part.flac")
        try:
            run_ffmpeg(ins + ["-filter_complex", g, "-map", "[out]", "-c:a", "flac", "-sample_fmt", "s32", "-f", "flac", str(part)],
                       total, lambda f: prog(0.6 + 0.4 * f, "Audio : coupes et volume…"), ctx.cancel)
            part.replace(out)
        finally:
            part.unlink(missing_ok=True)
        res = P.file_lufs(str(out), ctx.cancel)
        err = a["target_lufs"] - res["lufs"]
        over = (res["true_peak"] if res["true_peak"] is not None else -99) - (-1.0)
        if abs(err) <= 0.25 and over <= 0:
            break
        if over > 0:
            lim -= over + 0.15
        if abs(err) > 0.25:
            gain += err
    res["duration_s"] = M.probe(out).duration
    res["expected_s"] = total
    return out, res


# ----------------------------------------------------------------------------- rendu
def _encoder(quality: str, fps: float) -> list[str]:
    q = QUALITY[quality]
    g = str(int(round(fps)) or 30)
    common = ["-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
              "-g", g, "-movflags", "+faststart"]
    if sys.platform == "darwin" and M.has_encoder("h264_videotoolbox"):
        return ["-c:v", "h264_videotoolbox", "-b:v", q["bitrate"], "-maxrate", q["bitrate"], "-allow_sw", "1",
                "-profile:v", "high"] + common
    import os
    return ["-c:v", "libx264", "-preset", os.environ.get("PODSTUDIO_X264_PRESET", "medium"), "-crf", str(q["crf"]),
            "-profile:v", "high"] + common


def run_rush(ctx, store: ProjectStore, pid: str, media_id: str | None, settings: dict | None,
             name: str = "rush", edl_override: dict | None = None, record: bool = True) -> dict:
    s = normalize(settings)
    m = _media(store, pid, media_id)
    proj = store.load(pid)
    saved = proj.get("rush")
    edl = saved["edl"] if saved and saved.get("media_id") == m["id"] and saved["settings"].get("cuts") == s["cuts"] \
        and saved["settings"].get("restore") == s["restore"] else None
    ctx.progress(0.0, "Calcul des coupes…")
    if edl_override is not None:
        edl = edl_override
    elif edl is None:
        edl = plan_rush(ctx, store, pid, m["id"], s)
    segs = edl["segments"]
    words = _words(store, pid, m)
    out_words = E.map_words(words, segs)
    work = store.work_dir(pid)
    (work / "rush").mkdir(exist_ok=True)
    brand = validate_brand(load_brand())
    info = M.probe(m["path"])
    fps = info.fps or 30.0
    steps = ["audio"] + (["faces"] if s["face_follow"] else []) + [f"v:{f}" for f in s["formats"]]
    wgt = {"audio": 0.15, "faces": 0.1}
    for f in s["formats"]:
        wgt[f"v:{f}"] = 0.75 / len(s["formats"])
    tot = sum(wgt[x] for x in steps)
    base = 0.05
    state = {"base": base}

    def sub(step):
        lo = state["base"]
        w = wgt[step] / tot * 0.95
        state["base"] = lo + w
        return lambda f, msg=None: ctx.progress(lo + w * f, msg)

    audio_path, aud = render_audio(ctx, store, pid, m, segs, s, sub("audio"))
    path = None
    if s["face_follow"]:
        pg = sub("faces")
        fk = work / "rush" / f"faces-{m['hash']}.npy"
        if fk.exists():
            samples = np.load(fk)
            pg(1.0, "Visage déjà repéré")
        else:
            samples = F.sample_faces(m["path"], m["duration"], 2.0, ctx.cancel, lambda f: pg(f, "Repérage du visage…"))
            np.save(fk, samples)
        path = F.smooth_path(samples)
    outdir = store.path(pid) / "exports"
    outdir.mkdir(exist_ok=True)
    results = {}
    for f in s["formats"]:
        pg = sub(f"v:{f}")
        ow, oh = FORMATS[f]
        if f == "16:9" and info.width < 1920:
            ow, oh = (info.width // 2) * 2, (info.height // 2) * 2
        tag = f.replace(":", "x")
        use_rm = s["engine"] == "remotion"
        total = sum(sg["b"] - sg["a"] for sg in segs)
        if use_rm and total > s["remotion_max_s"]:
            raise MediaError(f"Le moteur « Design animé » est trop lent pour {total / 60:.0f} min de vidéo "
                             f"(limite : {s['remotion_max_s'] / 60:.0f} min). Utilise « Rapide (ffmpeg) », "
                             "ou génère d'abord un clip court.")
        ass = fonts = None
        if s["subtitles"] and not use_rm:
            ass, fonts = S.write_subs(out_words, brand, ow, oh, work / "rush" / f"subs-{tag}", "subs")
        logo = {"position": brand["logo_position"]} if s["logo"] and not use_rm and brand.get("logo") and Path(brand["logo"]).is_file() else None
        simple = f == "16:9" and not s["face_follow"] and s["zoom_pct"] == 0
        crop = None if simple else plan_crop(segs, path, s["zoom_pct"])
        fps_use = float(int(round(fps)) or 30) if use_rm else fps       # Remotion travaille en images/s entières
        graph = video_graph(info.width, info.height, ow, oh, segs, crop, fps_use, ass, fonts, logo, simple)
        script = work / "rush" / f"graph-{tag}.txt"
        script.write_text(graph, encoding="utf-8")
        dst = outdir / f"{name}-{tag}.mp4"
        target = work / "rush" / f"cut-{tag}.mp4" if use_rm else dst
        part = target.with_name(target.stem + ".part.mp4")
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p", "-g", str(int(fps_use)),
               "-movflags", "+faststart"] if use_rm else _encoder(s["quality"], fps)
        args = ["-i", m["path"], "-i", str(audio_path)] + (["-i", brand["logo"]] if logo else []) + \
            ["-filter_complex_script", str(script), "-map", "[vout]", "-map", "1:a", "-c:a", "aac", "-b:a", "256k",
             "-ar", "48000"] + enc + ["-r", fr_string(fps_use), "-shortest", "-f", "mp4", str(part)]
        share = 0.35 if use_rm else 1.0
        try:
            run_ffmpeg(args, total, lambda x, t=f: pg(x * share, f"Montage {t}…"), ctx.cancel)
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)
        if use_rm:
            R_remotion.render_clip(target, out_words, brand, s["title"] if s["title"]["text"] else None, dst,
                                   int(fps_use), ow, oh, total, work / "rush", 16,
                                   lambda x, t=f: pg(share + x * (1 - share), f"Habillage animé {t} (Remotion)…"), ctx.cancel,
                                   keywords=s["keywords"])
        results[f] = str(dst)
    report = {"files": results, "edl": edl["stats"], "audio": {k: aud[k] for k in ("lufs", "true_peak", "duration_s", "expected_s")},
              "settings": s, "at": now_iso()}
    atomic_write_json(outdir / f"{name}.json", report)
    if record:
        store.mutate(pid, lambda d: d.setdefault("rush", {}).update({"result": report, "settings": s}))
    ctx.progress(1.0, f"Terminé : {edl['stats']['final_s']:.0f} s au lieu de {edl['stats']['original_s']:.0f} s")
    return report
