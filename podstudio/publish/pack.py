"""Dossier de publication : fichiers aux bonnes spécifications + textes prêts à copier."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from .. import media as M
from ..brand import load_brand
from ..media import MediaError, run_ffmpeg
from ..project import ProjectStore
from ..rush import edl as RE
from ..transcript import load_json, to_srt, to_txt
from ..util import atomic_write_json, now_iso, slugify
from . import images

DEFAULTS = {"show": "", "episode": "", "author": "", "language": "français", "video": "", "audio": "auto",
            "timeline": "auto", "include_wav": True, "links": "", "mode": "claude", "model": "claude-opus-5-5", "context": ""}
MAX_VIDEO_GB, MAX_VIDEO_H = 10.0, 4.0


def normalize(raw: dict | None) -> dict:
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if k in s})
    for k in ("show", "episode", "author", "language", "video", "links", "context"):
        s[k] = str(s[k] or "").strip()[:2000 if k == "links" else 200 if k != "context" else 600]
    if s["audio"] not in ("auto", "final", "video"):
        s["audio"] = "auto"
    if s["timeline"] not in ("auto", "source", "rush"):
        s["timeline"] = "auto"
    if s["mode"] not in ("claude", "heuristique"):
        s["mode"] = "claude"
    s["include_wav"] = bool(s["include_wav"])
    return s


def hms(t: float, force_hours: bool = False) -> str:
    t = int(round(t))
    h, m, sec = t // 3600, t // 60 % 60, t % 60
    return f"{h}:{m:02d}:{sec:02d}" if (h or force_hours) else f"{m}:{sec:02d}"


# ------------------------------------------------------------------------------ ligne de temps
class TimeMap:
    """Temps de l'enregistrement (transcription) -> temps de la vidéo publiée (coupes du rush comprises)."""

    def __init__(self, segments: list[dict] | None, source_duration: float):
        self.segs = segments
        self.starts = RE.out_times(segments) if segments else []
        self.total = (self.starts[-1] + segments[-1]["b"] - segments[-1]["a"]) if segments else source_duration

    def t(self, t: float) -> float:
        if not self.segs:
            return t
        for i, s in enumerate(self.segs):
            if t < s["a"]:
                return self.starts[i]
            if t < s["b"]:
                return self.starts[i] + t - s["a"]
        return self.total

    def words(self, words: list[dict]) -> list[dict]:
        return RE.map_words(words, self.segs) if self.segs else words


def exports_videos(store: ProjectStore, pid: str) -> list[dict]:
    d = store.path(pid) / "exports"
    out = []
    for f in sorted(d.glob("*.mp4")) if d.exists() else []:
        try:
            i = M.probe(f)
        except MediaError:
            continue
        out.append({"name": f.name, "path": str(f), "duration": round(i.duration, 1), "size": [i.width, i.height],
                    "bytes": f.stat().st_size, "rush": f.name.startswith("rush")})
    return out


def resolve_sources(store: ProjectStore, pid: str, s: dict) -> dict:
    proj = store.load(pid)
    vids = exports_videos(store, pid)
    v = next((x for x in vids if x["name"] == s["video"]), None) if s["video"] else (vids[0] if vids else None)
    tl = s["timeline"]
    if tl == "auto":
        tl = "rush" if (v and v["rush"]) else "source"
    rush = proj.get("rush") or {}
    segs = (rush.get("edl") or {}).get("segments") if tl == "rush" else None
    if tl == "rush" and not segs:
        raise MediaError("Cette vidéo est un montage « rush » mais ses coupes sont introuvables : relance le montage rush.")
    final = (proj.get("audio") or {}).get("result", {}).get("file")
    final = final if final and Path(final).is_file() else None
    asrc = s["audio"]
    if asrc == "auto":
        asrc = "final" if (tl == "source" and final) else ("video" if v else ("final" if final else "none"))
    if asrc == "final" and not final:
        raise MediaError("Pas d'audio final : passe d'abord par la page « Audio pro », ou choisis l'audio de la vidéo.")
    if asrc == "final" and tl == "rush":
        raise MediaError("L'audio « Audio pro » suit l'enregistrement complet ; avec un montage rush, prends l'audio de la vidéo.")
    if asrc == "video" and not v:
        raise MediaError("Aucune vidéo exportée : lance un rendu (page Rush ou Multicam), ou choisis l'audio « Audio pro ».")
    if asrc == "none":
        raise MediaError("Rien à publier : fais d'abord l'audio pro (page « Audio pro ») ou un rendu vidéo.")
    return {"video": v, "timeline": tl, "segments": segs, "audio": asrc, "final": final, "proj": proj}


# ------------------------------------------------------------------------------ fichiers
def _esc_meta(t: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", t)


def write_ffmeta(path: Path, chapters: list[dict], total: float, title: str) -> None:
    lines = [";FFMETADATA1", f"title={_esc_meta(title)}"]
    for i, c in enumerate(chapters):
        end = chapters[i + 1]["t"] if i + 1 < len(chapters) else total
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(c['t'] * 1000)}", f"END={int(max(end, c['t'] + 1) * 1000)}",
                  f"title={_esc_meta(c['title'])}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.unlink(missing_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def chapters_text(chapters: list[dict], total: float) -> str:
    hrs = total >= 3600
    return "\n".join(f"{hms(c['t'], hrs)} {c['title']}" for c in chapters)


def video_checks(v: dict) -> list[str]:
    """Contrôle de la vidéo contre les recommandations Spotify for Creators (docs/PUBLICATION.md)."""
    w: list[str] = []
    i = M.probe(v["path"])
    if i.height < 1080:
        w.append(f"La vidéo fait {i.width}×{i.height} : Spotify recommande 1080p ou plus (rends-la en « Qualité maximale »).")
    if i.vcodec and i.vcodec.lower() not in ("h264", "hevc", "h265"):
        w.append(f"Codec vidéo « {i.vcodec} » : Spotify attend H.264 ou H.265.")
    if i.acodec and i.acodec.lower() not in ("aac", "flac") and not i.acodec.lower().startswith("pcm"):
        w.append(f"Codec audio « {i.acodec} » : Spotify attend AAC, PCM ou FLAC.")
    if v["bytes"] > MAX_VIDEO_GB * 1e9:
        w.append("Fichier de plus de 10 Go : trop gros pour Spotify for Creators.")
    if i.duration > MAX_VIDEO_H * 3600:
        w.append("Plus de 4 h : trop long pour Spotify for Creators.")
    return w


def build_pack(ctx, store: ProjectStore, pid: str, settings: dict | None) -> dict:
    s = normalize(settings)
    proj = store.load(pid)
    pub = proj.get("publication") or {}
    texts = pub.get("texts")
    if not texts:
        raise MediaError("Génère d'abord les textes (étape 2).")
    src = resolve_sources(store, pid, s)
    tl_words = (load_json(store.path(pid) / "transcript" / "transcript.json") or {}).get("words") or []
    if not tl_words:
        raise MediaError("Pas de transcription : lance l'analyse (page « Importer & transcrire »).")
    src_dur = max(m["duration"] for m in proj.get("media", []) if m["role"] in ("mic", "camera")) if proj.get("media") else tl_words[-1]["end"]
    tm = TimeMap(src["segments"], src_dur)
    title = texts["titles"][min(max(0, texts.get("title_idx", 0)), len(texts["titles"]) - 1)]
    brand = load_brand()
    show = s["show"] or brand.get("name") or ""
    ep = f"Épisode {s['episode']}" if s["episode"] else ""
    slug = (f"ep{re.sub(r'[^0-9A-Za-z]', '', s['episode'])}-" if s["episode"] else "") + slugify(title)[:50]
    outdir = store.path(pid) / "exports" / "publication" / slug
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True)
    warns: list[str] = []
    files: dict[str, str] = {}

    # chapitres sur la ligne de temps publiée
    chapters = [{"t": round(tm.t(c["t"]), 2), "title": c["title"]} for c in texts["chapters"]]
    chapters.sort(key=lambda c: c["t"])
    clean: list[dict] = []
    for c in chapters:                          # coupes du rush : deux chapitres peuvent tomber au même endroit
        if clean and c["t"] - clean[-1]["t"] < 10:
            continue
        clean.append(c)
    chapters = clean
    if chapters:
        chapters[0]["t"] = 0.0
    if len(chapters) < 3:
        warns.append("Moins de 3 chapitres : YouTube n'affichera pas les chapitres (il en faut au moins 3, le premier à 0:00).")

    # 1. couverture + vignette
    ctx.progress(0.02, "Pochette et vignette…")
    cover = images.make_card(brand, title, show, ep, (3000, 3000), outdir / "cover-3000.jpg")
    cover_small = images.make_card(brand, title, show, ep, (1400, 1400), outdir / "cover-1400.jpg", max_bytes=400_000)
    thumb = images.make_card(brand, title, show, ep, (1280, 720), outdir / "youtube-vignette-1280x720.jpg", max_bytes=1_900_000)
    files.update(cover=cover.name, thumbnail=thumb.name)

    # 2. vidéo
    total = tm.total
    if src["video"]:
        ctx.progress(0.08, "Vidéo…")
        v = src["video"]
        _link_or_copy(Path(v["path"]), outdir / "episode.mp4")
        files["video"] = "episode.mp4"
        warns += video_checks(v)
        if abs(v["duration"] - tm.total) > 3.0 and src["timeline"] == "rush":
            warns.append(f"La durée de la vidéo ({v['duration']:.0f} s) ne correspond pas aux coupes enregistrées ({tm.total:.0f} s) : "
                         "les chapitres peuvent être décalés. Refais le montage rush puis relance cette étape.")
        total = v["duration"]

    # 3. audio MP3 (+ WAV maître) avec ID3 : titre, artiste, album, pochette, chapitres
    meta = outdir / "chapters.ffmeta"
    write_ffmeta(meta, chapters, total, title)
    a_in = src["final"] if src["audio"] == "final" else str(Path(src["video"]["path"]))
    total = M.probe(a_in).duration            # durée réelle du fichier publié (pas celle des caméras, souvent plus longues)
    ctx.progress(0.15, "MP3 (192 kb/s) avec chapitres et pochette…")
    year = now_iso()[:4]
    tags = {"title": title, "artist": s["author"] or show, "album": show or title, "genre": "Podcast", "date": year,
            "comment": (texts["description"] or "")[:400].replace("\n", " "), "album_artist": s["author"] or show}
    if s["episode"]:
        tags["track"] = re.sub(r"\D", "", s["episode"]) or s["episode"]
    margs = [x for k, v in tags.items() if v for x in ("-metadata", f"{k}={v}")]
    part = outdir / "episode.part.mp3"
    try:
        run_ffmpeg(["-i", a_in, "-i", str(cover_small), "-i", str(meta), "-map", "0:a:0", "-map", "1:v", "-map_chapters", "2",
                    "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "44100", "-ac", "2", "-c:v", "mjpeg", "-id3v2_version", "3",
                    "-disposition:v", "attached_pic", "-metadata:s:v", "title=Cover", "-metadata:s:v", "comment=Cover (front)"]
                   + margs + ["-f", "mp3", str(part)], total, lambda x: ctx.progress(0.15 + 0.45 * x), ctx.cancel)
        part.replace(outdir / "episode.mp3")
    finally:
        part.unlink(missing_ok=True)
    files["mp3"] = "episode.mp3"
    if s["include_wav"] and src["audio"] == "final":
        ctx.progress(0.62, "WAV maître avec métadonnées…")
        wp = outdir / "episode-master.part.wav"
        try:
            run_ffmpeg(["-i", src["final"], "-map", "0:a:0", "-c:a", "copy"]
                       + [x for k in ("title", "artist", "album", "date", "comment") if tags.get(k) for x in ("-metadata", f"{k}={tags[k]}")]
                       + ["-f", "wav", str(wp)], total, lambda x: ctx.progress(0.62 + 0.18 * x), ctx.cancel)
            wp.replace(outdir / "episode-master.wav")
        finally:
            wp.unlink(missing_ok=True)
        files["wav"] = "episode-master.wav"
    meta.unlink(missing_ok=True)

    # 4. transcription sur la ligne de temps publiée
    ctx.progress(0.85, "Transcription et textes…")
    mw = tm.words(tl_words)
    (outdir / "transcript.srt").write_text(to_srt(mw), encoding="utf-8")
    (outdir / "transcript.txt").write_text(to_txt(mw), encoding="utf-8")
    files.update(srt="transcript.srt", txt="transcript.txt")

    # 5. textes
    ch_txt = chapters_text(chapters, total)
    (outdir / "chapters.txt").write_text(ch_txt + "\n", encoding="utf-8")
    tags_line = " ".join("#" + h for h in texts["hashtags"])
    links = s["links"].strip()
    yt_desc = "\n\n".join(x for x in [texts["description"], links, ch_txt if len(chapters) >= 3 else "", tags_line[:200]] if x)
    if len(yt_desc.encode("utf-8")) > 5000:
        warns.append("La description YouTube dépasse 5 000 octets : raccourcis-la.")
    if "<" in yt_desc or ">" in yt_desc:
        warns.append("La description contient « < » ou « > », interdits par YouTube : retire-les.")
    if len(title) > 100:
        warns.append("Titre de plus de 100 caractères : YouTube le refusera.")
    notes = "\n".join("• " + n for n in texts["show_notes"])
    sp_desc = "\n\n".join(x for x in [texts["description"], ("Points clés :\n" + notes) if notes else "", ("Chapitres :\n" + ch_txt) if len(chapters) >= 3 else "", links] if x)
    if len(sp_desc) > 4000:
        warns.append("La description Spotify dépasse 4 000 caractères : raccourcis-la.")
    (outdir / "youtube.txt").write_text(f"TITRE\n{title}\n\nDESCRIPTION\n{yt_desc}\n", encoding="utf-8")
    (outdir / "spotify.txt").write_text(f"TITRE\n{title}\n\nDESCRIPTION\n{sp_desc}\n", encoding="utf-8")
    q = texts.get("quote") or {}
    (outdir / "citation.txt").write_text(f"« {q.get('text', '')} »" + (f" — {q['spk']}" if q.get("spk") else "") + "\n", encoding="utf-8")
    md = [f"# {title}", "", f"*Autres titres proposés :* " + " · ".join(t for t in texts["titles"] if t != title), "", texts["description"], "",
          "## Points clés", notes or "—", "", "## Chapitres", ch_txt, "", "## Hashtags", tags_line, "", "## Citation",
          f"> {q.get('text', '')}", ""]
    (outdir / "publication.md").write_text("\n".join(md), encoding="utf-8")

    # 6. clips verticaux approuvés déjà exportés
    ctx.progress(0.92, "Clips…")
    clips = [c for c in (proj.get("clips") or {}).get("exports", []) if c.get("file") and Path(c["file"]).is_file()]
    if clips:
        cdir = outdir / "clips"
        cdir.mkdir()
        lines = []
        kws = {x["id"]: x.get("keywords") or [] for x in (proj.get("clips") or {}).get("items", [])}
        for c in clips:
            _link_or_copy(Path(c["file"]), cdir / Path(c["file"]).name)
            kw = " ".join("#" + k.replace(" ", "") for k in kws.get(c.get("id"), []))
            lines.append(f"{Path(c['file']).name}\n  Légende : {c.get('title', '')} {kw} {tags_line}".rstrip())
        (cdir / "legendes.txt").write_text("\n\n".join(lines) + "\n", encoding="utf-8")
        files["clips"] = f"{len(clips)} clip(s)"

    (outdir / "LISEZ-MOI.txt").write_text(_readme(title, files), encoding="utf-8")
    report = {"dir": str(outdir), "slug": slug, "title": title, "files": files, "warnings": warns, "chapters": chapters,
              "timeline": src["timeline"], "audio": src["audio"], "duration": round(total, 1),
              "sizes": {f.name: f.stat().st_size for f in sorted(outdir.iterdir()) if f.is_file()}, "at": now_iso()}
    atomic_write_json(outdir / "publication.json", report)
    store.mutate(pid, lambda d: d.setdefault("publication", {}).update({"settings": s, "result": report}))
    ctx.progress(1.0, "Dossier de publication prêt")
    return report


def _readme(title: str, files: dict) -> str:
    return f"""PUBLICATION — {title}
{'=' * 60}

Tout est prêt dans ce dossier. Compte ≈ 5 minutes.

1) SPOTIFY (audio + vidéo) — https://creators.spotify.com
   Nouvel épisode → glisse « episode.mp4 » (ou « episode.mp3 » si audio seul) → copie le titre et la description
   depuis « spotify.txt » → cover : « cover-3000.jpg » (à la première fois) → Publier.
   Les autres plateformes (Apple Podcasts, Deezer, Amazon Music…) reprennent l'épisode toutes seules via le flux RSS,
   une fois le flux soumis une seule fois à chacune.

2) YOUTUBE — https://studio.youtube.com
   Créer → Importer une vidéo → « episode.mp4 » → titre et description depuis « youtube.txt » (les chapitres y sont
   déjà) → vignette « youtube-vignette-1280x720.jpg » → Publier.
   Sous-titres : Sous-titres → Importer un fichier → « transcript.srt ».

3) CLIPS (TikTok, Reels, Shorts) — dossier « clips » : vidéos 9:16 et légendes dans « legendes.txt ».

Fichiers : {', '.join(f"{k}={v}" for k, v in files.items())}
Citation à poster : « citation.txt ».
"""
