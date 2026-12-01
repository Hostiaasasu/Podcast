"""Export des clips verticaux 9:16 : cadrage sur celui qui parle, zooms, sous-titres animés, zone sûre, −14 LUFS.

Deux cas :
 - épisode multicaméra (micros + caméras) : on suit celui qui parle sur sa caméra serrée (jamais de plan large, sauf si
   une personne n'a pas de caméra serrée : on cadre alors son visage dans le plan large) ;
 - vidéo seule (mode rush) : cadrage sur le visage, comme en phase 4.
"""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sys
from pathlib import Path

import numpy as np

from .. import media as M
from .. import remotion as RM
from ..audio import master as AM, process as P
from ..brand import load_brand, validate as validate_brand
from ..media import MediaError, run_ffmpeg
from ..multicam import director as D, render as MR
from ..pipeline import _env
from ..project import ProjectStore
from ..rush import edl as E, face as F, render as RR, subs as S
from ..rush.frames import frame_times
from ..transcript import load_json
from ..util import atomic_write_json, now_iso, slugify

W, H = 1080, 1920
DEFAULTS: dict = {
    "engine": "auto",          # auto (Remotion si disponible) | remotion | ffmpeg
    "target_lufs": -14.0,      # plus fort que l'épisode : réseaux sociaux
    "zoom_pct": 6.0,           # zoom d'emphase
    "push_in_pct": 3.0,        # lent zoom avant pendant chaque plan (donne du mouvement)
    "min_shot_s": 2.5,
    "subtitles": True,
    "title_card": True,
    "quality": "high",
    "fade_in_s": 0.1,
    "fade_out_s": 0.3,
    "wide_order": [],          # gauche -> droite, si une personne n'a que le plan large
}


def normalize(raw: dict | None) -> dict:
    s = copy.deepcopy(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if k in s})
    if s["engine"] not in ("auto", "remotion", "ffmpeg"):
        s["engine"] = "auto"
    if s["quality"] not in RR.QUALITY:
        s["quality"] = "high"
    s["target_lufs"] = float(min(-9, max(-20, s["target_lufs"])))
    s["zoom_pct"] = float(min(15, max(0, s["zoom_pct"])))
    s["push_in_pct"] = float(min(8, max(0, s["push_in_pct"])))
    s["min_shot_s"] = float(min(6, max(1.5, s["min_shot_s"])))
    return s


def use_remotion(s: dict, dur: float) -> bool:
    if s["engine"] == "ffmpeg":
        return False
    if s["engine"] == "remotion":
        return True
    return RM.status()["ready"] and dur <= 90


# ----------------------------------------------------------------------------- ancres de cadrage
def anchors(ctx, store: ProjectStore, pid: str, setup: dict, cams: dict, speakers: list[str], order: list[str]) -> dict:
    """{cam_id: {"*": (cx, cy)}} pour les caméras serrées ; {cam_id: {speaker: (cx, cy)}} pour le plan large."""
    work = store.work_dir(pid) / "clips"
    work.mkdir(exist_ok=True)
    out: dict = {}
    for spk, cid in setup["close"].items():
        c = cams[cid]
        f = work / f"anchor-{c['hash']}.json"
        if f.exists():
            cx, cy = json.loads(f.read_text())
        else:
            cx, cy = MR.camera_anchor(c["path"], c["duration"])
            f.write_text(json.dumps([cx, cy]))
        out[cid] = {"*": (cx, cy)}
    missing = [s for s in speakers if s not in setup["close"]]
    wide = setup.get("wide")
    if missing and wide:
        c = cams[wide]
        f = work / f"wide-{c['hash']}-{len(speakers)}.json"
        if f.exists():
            cen = [tuple(x) for x in json.loads(f.read_text())]
        else:
            ctx.progress(0.0, "Repérage des visages du plan large…")
            cen = F.cluster_positions(F.sample_all_faces(c["path"], c["duration"], 0.2, ctx.cancel), len(speakers))
            f.write_text(json.dumps(cen))
        seq = order or speakers
        if len(cen) == len(speakers):
            out[wide] = {sp: cen[seq.index(sp)] for sp in missing if sp in seq}
        else:   # visages introuvables : répartition régulière (à corriger via « ordre dans le plan large »)
            out[wide] = {sp: ((seq.index(sp) + 0.5) / len(speakers), 0.42) for sp in missing if sp in seq}
    return out


# ----------------------------------------------------------------------------- expressions
def _piece(terms) -> str:
    return MR._piece(terms)


def bump_terms(shots: list[dict], zooms: list[dict]) -> list[tuple[float, float, float, float]]:
    terms = []
    for z in zooms:
        sh = next((s for s in shots if s["a"] <= z["t"] < s["b"]), None)
        if sh is None:
            continue
        tp = z["t"]
        k = [(tp - z["up"], 0.0), (tp, z["amp"]), (tp + z["hold"], z["amp"]), (tp + z["hold"] + z["down"], 0.0)]
        k = [(min(max(t, sh["a"]), sh["b"]), v) for t, v in k]
        if k[0][0] >= k[1][0]:
            continue
        if k[3][0] <= k[2][0]:
            k[3] = (min(sh["b"], k[2][0] + 0.12), 0.0)
        terms += [(ta, tb, va, vb) for (ta, va), (tb, vb) in zip(k, k[1:])]
    return terms


def clip_graph(inputs: list[dict], vcams: list[dict], shots: list[dict], zooms: list[dict], dur: float, fr: str,
               a_mic: float, push: float, ass: Path | None, fonts: Path | None, cmdfile: str) -> tuple[str, str]:
    """inputs : [{ss, off, sc, w, h}] ; vcams : [{input, cx, cy}] ; shots : [{a, b, v}] (temps relatif au clip)."""
    parts: list[str] = []
    by_input: dict[int, list[int]] = {}
    for k, v in enumerate(vcams):
        by_input.setdefault(v["input"], []).append(k)
    for i, inp in enumerate(inputs):
        ks = by_input.get(i, [])
        if not ks:
            continue
        base = (f"[{i}:v]setpts='(({inp['ss']:.4f}+PTS*TB-({inp['off']:.6f}))/{inp['sc']:.9f}-{a_mic:.6f})/TB',trim=start=0,"
                f"fps=fps={fr}:start_time=0,tpad=stop_mode=clone:stop_duration={dur + 5:.3f},trim=end={dur:.4f},setpts=PTS-STARTPTS")
        if len(ks) == 1:
            parts.append(base + f"[in{i}_{ks[0]}]")
        else:
            parts.append(base + f",split={len(ks)}" + "".join(f"[in{i}_{k}]" for k in ks))
    for k, v in enumerate(vcams):
        inp = inputs[v["input"]]
        cw = min(inp["w"], int(inp["h"] * 9 / 16) // 2 * 2)
        x0 = int(min(max(v["cx"] * inp["w"] - cw / 2, 0), inp["w"] - cw))
        parts.append(f"[in{v['input']}_{k}]crop={cw}:{inp['h']}:{x0}:0,scale={W}:{H}:flags=bicubic,setsar=1,format=yuv420p[v{k}]")
    n = len(vcams)
    cmds = [f"{sh['a']:.4f} streamselect map {sh['v']};" for sh in shots[1:]]
    first = shots[0]["v"]
    names = [f"v{k}" for k in range(n)]
    if n == 1:                                        # une seule caméra : streamselect exige au moins 2 entrées
        sel = f"[{names[0]}]null"
    else:
        sel = ""
        if cmds:
            sel = f"[{names[0]}]sendcmd=f={cmdfile}[{names[0]}s];"
            names[0] += "s"
        sel += "".join(f"[{x}]" for x in names) + f"streamselect=inputs={n}:map={first}"
    terms = bump_terms(shots, zooms)
    if push > 0:
        terms += [(s["a"], s["b"], 0.0, push / 100.0) for s in shots]
    chain = sel
    if terms:
        zz = f"(1+{_piece(terms)})"
        cy = "+".join(f"gte(t,{s['a']:.5f})*lt(t,{s['b'] + (1.0 if s is shots[-1] else 0):.5f})*{vcams[s['v']]['cy']:.4f}" for s in shots)
        sw, sh_ = f"(trunc({W}*{zz}/2)*2)", f"(trunc({H}*{zz}/2)*2)"
        chain += (f",scale=w='{sw}':h='{sh_}':eval=frame:flags=bicubic,"
                  f"crop=w={W}:h={H}:x='max(0,({sw}-{W})/2)':y='max(0,min({sh_}-{H},({cy})*{sh_}-0.42*{H}))'")
    if ass is not None:
        chain += f",subtitles=filename='{ass}':fontsdir='{fonts}'"
    chain += ",format=yuv420p[vout]"
    return ";".join(parts) + ";" + chain, "\n".join(cmds) + ("\n" if cmds else "")


# ----------------------------------------------------------------------------- un clip multicaméra
class _Sub:
    def __init__(self, ctx, lo, hi):
        self.ctx, self.lo, self.hi, self.cancel = ctx, lo, hi, ctx.cancel

    def progress(self, p, m=None):
        self.ctx.progress(self.lo + (self.hi - self.lo) * p, m)

    def check(self):
        self.ctx.check()


def render_multicam(ctx, store: ProjectStore, pid: str, clip: dict, s: dict, name: str, outdir: Path) -> dict:
    proj = store.load(pid)
    mics = [m for m in proj["media"] if m["role"] == "mic"]
    setup, used, _ = MR.camera_setup(proj)
    if not used:
        raise MediaError("Aucune caméra n'a de rôle (plan large / serré) : attribue-les sur la page « Multicam ».")
    cams = {c["id"]: c for c in used}
    a, b = clip["a"], clip["b"]
    dur = b - a
    work = store.work_dir(pid) / "clips"
    work.mkdir(exist_ok=True)
    speakers = [m["label"] for m in mics]
    fps = MR._fps_value(RR.fr_string(used[0]["fps"] or 25.0))
    fr = RR.fr_string(used[0]["fps"] or 25.0)
    fps_i = int(round(fps))
    brand = validate_brand(load_brand())
    rm = use_remotion(s, dur)
    if rm:
        fps, fr = float(fps_i), str(fps_i)

    # 1. audio du clip : nettoyé, équilibré, −14 LUFS (fenêtre du clip seulement)
    ctx.progress(0.02, "Son du clip…")
    rep = AM.run_audio(_Sub(ctx, 0.02, 0.3), store, pid, {"target_lufs": s["target_lufs"]}, (a, b), f"{name}-audio",
                       with_music=False, fmt="wav")
    audio_path = Path(rep["file"])

    # 2. plans : celui qui parle, sans plan large
    envs = {m["label"]: _env(store.work_dir(pid), "mic:" + m["hash"], [m["path"]], m["duration"], ctx) for m in mics}
    w0, w1 = int(a / D.HOP), int(b / D.HOP)
    envs_w = {k: v[w0:w1] for k, v in envs.items()}
    ref = {k: float(np.percentile(v, 95)) for k, v in envs.items()}      # niveaux de TOUT l'épisode (pas de la fenêtre)
    avail, syncs = {}, {}
    for cid, c in cams.items():
        sy = proj["sync"].get(cid) or {}
        if not sy.get("ok"):
            raise MediaError(f"La caméra « {c['label']} » n'est pas synchronisée : lance l'analyse.")
        syncs[cid] = sy
        avail[cid] = ((0.0 - sy["offset_s"]) / sy["scale"] - a + 0.4, (c["duration"] - sy["offset_s"]) / sy["scale"] - a - 0.4)
    plan = D.build_plan(envs_w, setup, avail, dur, fps, {"allow_wide": False, "trim_ends": False, "min_shot_s": s["min_shot_s"],
                                                         "zoom_pct": s["zoom_pct"], "lead_s": 0.12}, ref)
    shots = [dict(sh) for sh in plan["shots"]]
    shots[0]["a"], shots[-1]["b"] = 0.0, dur
    anc = anchors(ctx, store, pid, setup, cams, speakers, s["wide_order"])
    order, vcams, vkey = [], [], {}
    for sh in shots:
        cid = sh["cam"]
        spk = sh.get("speaker")
        key = (cid, spk if cid in anc and "*" not in anc[cid] else "*")
        if key not in vkey:
            if cid not in order:
                order.append(cid)
            cx, cy = anc.get(cid, {}).get(key[1]) or (0.5, 0.42)
            vkey[key] = len(vcams)
            vcams.append({"input": order.index(cid), "cx": cx, "cy": cy})
        sh["v"] = vkey[key]
    inputs = []
    for cid in order:
        c, sy = cams[cid], syncs[cid]
        tc0 = sy["offset_s"] + sy["scale"] * a
        inputs.append({"id": cid, "ss": max(0.0, tc0 - 1.0), "off": sy["offset_s"], "sc": sy["scale"], "w": c["width"], "h": c["height"],
                       "dur": dur * sy["scale"] + 6.0})

    # 3. sous-titres
    t = load_json(store.path(pid) / "transcript" / "transcript.json")
    words = []
    if t and t.get("timebase") == "mic":
        words = [dict(w, start=round(w["start"] - a, 3), end=round(w["end"] - a, 3)) for w in t["words"]
                 if w["start"] >= a - 0.05 and w["end"] <= b + 0.05]
    ass = fonts = None
    if s["subtitles"] and words and not rm:
        ass, fonts = S.write_subs(words, brand, W, H, work / f"subs-{name}", "subs")

    cmdf = work / f"{name}-switch.txt"
    graph, cmds = clip_graph(inputs, vcams, shots, plan["zooms"], dur, fr, a, s["push_in_pct"], ass, fonts, str(cmdf))
    cmdf.write_text(cmds, encoding="utf-8")
    script = work / f"{name}-graph.txt"
    script.write_text(graph, encoding="utf-8")

    # 4. rendu vidéo (+ son)
    pre = ["-hwaccel", "videotoolbox"] if sys.platform == "darwin" else []
    args = []
    for inp in inputs:
        args += pre + ["-ss", f"{inp['ss']:.3f}", "-t", f"{inp['dur']:.3f}", "-i", cams[inp["id"]]["path"]]
    args += ["-i", str(audio_path)]
    fade = f"afade=t=in:st=0:d={s['fade_in_s']},afade=t=out:st={max(0, dur - s['fade_out_s']):.3f}:d={s['fade_out_s']}"
    dst = outdir / f"{name}.mp4"
    target = work / f"{name}-cut.mp4" if rm else dst
    part = target.with_name(target.stem + ".part.mp4")
    enc = (["-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p", "-g", str(fps_i), "-movflags", "+faststart"]
           if rm else MR.encoder_args("h264", s["quality"], fps))
    args += ["-filter_complex_script", str(script), "-map", "[vout]", "-map", f"{len(inputs)}:a", "-af", fade, "-c:a", "aac",
             "-b:a", "256k", "-ar", "48000"] + enc + ["-r", fr, "-t", f"{dur:.4f}", "-f", "mp4", str(part)]
    share = 0.4 if rm else 1.0
    try:
        run_ffmpeg(args, dur, lambda f: ctx.progress(0.3 + 0.6 * f * share, "Montage vertical…"), ctx.cancel)
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    if rm:
        title = {"text": clip["title"], "sub": "", "seconds": 2.8} if s["title_card"] and clip.get("title") else None
        RM.render_clip(target, words, brand, title, dst, fps_i, W, H, dur, work, 16,
                       lambda f: ctx.progress(0.3 + 0.6 * (share + f * (1 - share)), "Habillage animé (Remotion)…"), ctx.cancel,
                       keywords=clip.get("keywords"))
    return {"audio": {"lufs": rep["lufs"], "true_peak": rep["true_peak"]}, "shots": len(shots), "engine": "remotion" if rm else "ffmpeg",
            "mode": "multicam"}


# ----------------------------------------------------------------------------- un clip « vidéo seule »
def render_single(ctx, store: ProjectStore, pid: str, clip: dict, s: dict, name: str, outdir: Path, media_id: str) -> dict:
    m = RR._media(store, pid, media_id)
    work = store.work_dir(pid)
    (work / "rush").mkdir(exist_ok=True)
    fp = work / "rush" / f"frames-{m['hash']}.npy"
    if fp.exists():
        pts = np.load(fp)
    else:
        pts = frame_times(m["path"])
        np.save(fp, pts)
    a, b = E._to_frames(clip["a"], pts), E._to_frames(clip["b"], pts)
    edl = {"settings": E.normalize({}), "duration": m["duration"], "segments": [{"a": a, "b": b}], "removed": [],
           "stats": {"original_s": m["duration"], "final_s": b - a, "removed_pct": 0, "cuts": 0, "fillers_removed": 0,
                     "silences_removed": 0}}
    rm = use_remotion(s, b - a)
    rs = {"formats": ["9:16"], "engine": "remotion" if rm else "ffmpeg", "subtitles": s["subtitles"], "face_follow": True,
          "zoom_pct": s["zoom_pct"], "quality": s["quality"], "logo": True, "keywords": clip.get("keywords") or [],
          "title": {"text": clip["title"] if s["title_card"] else "", "sub": "", "seconds": 2.8},
          "audio": {"target_lufs": s["target_lufs"]}, "remotion_max_s": 120}
    rep = RR.run_rush(ctx, store, pid, m["id"], rs, name=name, edl_override=edl, record=False)
    src = Path(rep["files"]["9:16"])
    dst = outdir / f"{name}.mp4"
    shutil.move(str(src), dst)
    (src.parent / f"{name}.json").unlink(missing_ok=True)
    return {"audio": {"lufs": rep["audio"]["lufs"], "true_peak": rep["audio"]["true_peak"]}, "shots": 1,
            "engine": "remotion" if rm else "ffmpeg", "mode": "single"}


# ----------------------------------------------------------------------------- lot
def run_clips(ctx, store: ProjectStore, pid: str, clip_ids: list[str] | None, settings: dict | None) -> dict:
    s = normalize(settings)
    proj = store.load(pid)
    cl = proj.get("clips") or {}
    items = cl.get("items") or []
    chosen = [c for c in items if (c["id"] in clip_ids if clip_ids else c["status"] == "approved")]
    if not chosen:
        raise MediaError("Aucun clip approuvé : approuve au moins un clip (✓) avant d'exporter.")
    for c in chosen:
        if c["dur"] > 180:
            raise MediaError(f"Le clip « {c['title']} » dure {c['dur']:.0f} s : trop long pour un clip vertical (max 3 min).")
    t = load_json(store.path(pid) / "transcript" / "transcript.json")
    if t is None:
        raise MediaError("Pas de transcription : lance l'analyse d'abord.")
    outdir = store.path(pid) / "exports" / "clips"
    outdir.mkdir(parents=True, exist_ok=True)
    results = []
    for i, c in enumerate(chosen):
        ctx.check()
        base = i / len(chosen)
        span = 1.0 / len(chosen)
        name = f"clip-{c['id']}-{slugify(c['title'])[:32]}"

        class _C:
            cancel = ctx.cancel

            def progress(self, p, m=None, base=base, span=span, n=c["title"]):
                ctx.progress(base + span * p, f"Clip {i + 1}/{len(chosen)} : {m or n}")

            def check(self):
                ctx.check()
        tb = t.get("timebase", "")
        if tb == "mic":
            info = render_multicam(_C(), store, pid, c, s, name, outdir)
        elif tb.startswith("camera:"):
            info = render_single(_C(), store, pid, c, s, name, outdir, tb.split(":", 1)[1])
        else:
            raise MediaError("Type de transcription inconnu.")
        f = outdir / f"{name}.mp4"
        pr = M.probe(f)
        results.append(dict(info, id=c["id"], title=c["title"], file=str(f), duration_s=round(pr.duration, 2),
                            size=[pr.width, pr.height], score=c["score"]))
    atomic_write_json(outdir / "index.json", {"clips": results, "settings": s, "at": now_iso()})
    store.mutate(pid, lambda d: d.setdefault("clips", {}).update({"exports": results, "export_settings": s}))
    ctx.progress(1.0, f"{len(results)} clip(s) prêt(s)")
    return {"clips": results}
