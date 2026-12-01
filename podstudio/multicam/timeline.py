"""Exports de la ligne de temps pour retoucher dans un logiciel de montage : EDL (CMX 3600) et FCPXML 1.9.

Un plan = un extrait d'une caméra, repéré par son temps PROPRE à la caméra (décalage et dérive déjà appliqués plan
par plan : il n'y a donc aucune dérive cumulée dans le logiciel de montage). La piste audio est le mixage final.
Les zooms et sous-titres brûlés ne sont pas exportés (ils sont dans le MP4).
"""
from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

# images/s « NTSC » : (numérateur, dénominateur) de la durée d'une image
_NTSC = {23.976: (1001, 24000), 29.97: (1001, 30000), 59.94: (1001, 60000)}


def frame_duration(fps: float) -> tuple[int, int]:
    for k, v in _NTSC.items():
        if abs(fps - k) < 0.02:
            return v
    n = int(round(fps))
    return 1, n


def nominal_fps(fps: float) -> int:
    return int(round(fps))


def to_frames(t: float, fps: float) -> int:
    return int(round(t * fps))


def timecode(frames: int, fps: float) -> str:
    n = nominal_fps(fps)
    s, f = divmod(max(0, frames), n)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:02d}"


def source_time(cam: dict, t_mic: float) -> float:
    """Temps dans le fichier de la caméra correspondant à l'instant t_mic de la ligne de temps des micros."""
    return cam.get("offset_s", 0.0) + cam.get("scale", 1.0) * t_mic


def to_edl(shots: list[dict], cams: dict[str, dict], audio_name: str, fps: float, title: str,
           audio_start: float = 0.0, record_start_tc: int = 3600) -> str:
    """cams : {id: {"name","reel","offset_s","scale"}}. record_start_tc : début de la séquence (s), 01:00:00:00 par défaut."""
    t0 = shots[0]["a"]
    base = record_start_tc * nominal_fps(fps)
    lines = [f"TITLE: {title[:60]}", "FCM: NON-DROP FRAME", ""]
    n = 0
    for sh in shots:
        cam = cams[sh["cam"]]
        ra, rb = base + to_frames(sh["a"] - t0, fps), base + to_frames(sh["b"] - t0, fps)
        sa = to_frames(source_time(cam, sh["a"]), fps)
        sb = sa + (rb - ra)
        n += 1
        lines.append(f"{n:03d}  {cam['reel']:<8} V     C        {timecode(sa, fps)} {timecode(sb, fps)} "
                     f"{timecode(ra, fps)} {timecode(rb, fps)}")
        lines.append(f"* FROM CLIP NAME: {cam['name']}")
        if sh.get("why"):
            lines.append(f"* COMMENT: {sh['why']}")
    ra, rb = base, base + to_frames(shots[-1]["b"] - t0, fps)
    sa = to_frames(audio_start + t0, fps)
    n += 1
    lines.append(f"{n:03d}  {'AUDIO':<8} AA    C        {timecode(sa, fps)} {timecode(sa + rb - ra, fps)} "
                 f"{timecode(ra, fps)} {timecode(rb, fps)}")
    lines.append(f"* FROM CLIP NAME: {audio_name}")
    return "\n".join(lines) + "\n"


_FORMATS = {(1920, 1080, 25): "FFVideoFormat1080p25", (1920, 1080, 30): "FFVideoFormat1080p30",
            (1920, 1080, 24): "FFVideoFormat1080p24", (1920, 1080, 50): "FFVideoFormat1080p50",
            (1920, 1080, 60): "FFVideoFormat1080p60", (1280, 720, 25): "FFVideoFormat720p25",
            (1280, 720, 30): "FFVideoFormat720p30"}


def to_fcpxml(shots: list[dict], cams: dict[str, dict], audio: dict, fps: float, width: int, height: int,
              title: str) -> str:
    """cams : {id: {"name","path","duration","offset_s","scale"}} ; audio : {"name","path","duration"}."""
    num, den = frame_duration(fps)

    def rt(frames: int) -> str:
        v = frames * num
        return f"{v}s" if den == 1 else f"{v}/{den}s"

    def secs(t: float) -> str:
        return rt(to_frames(t, fps))

    root = ET.Element("fcpxml", version="1.9")
    res = ET.SubElement(root, "resources")
    fmt = ET.SubElement(res, "format", id="r1", frameDuration=f"{num}/{den}s", width=str(width), height=str(height),
                        colorSpace="1-1-1 (Rec. 709)")
    nm = _FORMATS.get((width, height, nominal_fps(fps)))
    if nm:
        fmt.set("name", nm)
    ids = {}
    for i, (cid, c) in enumerate(cams.items(), start=2):
        ids[cid] = f"r{i}"
        ET.SubElement(res, "asset", id=ids[cid], name=c["name"], start="0s", duration=secs(c["duration"]), hasVideo="1",
                      hasAudio="1", format="r1", audioSources="1", audioChannels="2", audioRate="48000",
                      src=Path(c["path"]).resolve().as_uri())
    aid = f"r{len(ids) + 2}"
    ET.SubElement(res, "asset", id=aid, name=audio["name"], start="0s", duration=secs(audio["duration"]), hasAudio="1",
                  audioSources="1", audioChannels="2", audioRate="48000", src=Path(audio["path"]).resolve().as_uri())
    lib = ET.SubElement(root, "library")
    ev = ET.SubElement(lib, "event", name="PodStudio")
    proj = ET.SubElement(ev, "project", name=title[:60])
    t0 = shots[0]["a"]
    total = to_frames(shots[-1]["b"] - t0, fps)
    seq = ET.SubElement(proj, "sequence", format="r1", duration=rt(total), tcStart="0s", tcFormat="NDF",
                        audioLayout="stereo", audioRate="48k")
    spine = ET.SubElement(seq, "spine")
    pos = 0
    first = None
    for sh in shots:
        cam = cams[sh["cam"]]
        n = to_frames(sh["b"] - t0, fps) - pos
        start = to_frames(source_time(cam, sh["a"]), fps)
        clip = ET.SubElement(spine, "asset-clip", ref=ids[sh["cam"]], offset=rt(pos), name=cam["name"],
                             start=rt(start), duration=rt(n), format="r1", tcFormat="NDF")
        ET.SubElement(clip, "adjust-volume", amount="-96dB")        # le son des caméras est coupé : on garde le mixage
        if first is None:
            first = (clip, start)
        pos += n
    clip, start = first
    # le mixage est « attaché » au 1er plan (lane -1) ; son offset est exprimé dans le temps source du plan parent
    ET.SubElement(clip, "asset-clip", ref=aid, lane="-1", offset=rt(start), name=audio["name"],
                  start=secs(t0), duration=rt(total), audioRole="dialogue")
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(root, encoding="unicode") + "\n"
