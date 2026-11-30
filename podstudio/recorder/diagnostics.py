"""Test micro : transforme des mesures en conseils clairs (en français)."""
from __future__ import annotations


def _level(peak_db: float) -> tuple[str, str]:
    if peak_db >= -1:
        return "bad", "Saturation : baisse le gain de la carte son (le son est écrêté, c'est irrécupérable)."
    if peak_db > -6:
        return "warn", "Trop fort : baisse un peu le gain pour garder de la marge (visé : crêtes vers -12 dB)."
    if peak_db >= -18:
        return "ok", "Niveau de voix bon."
    if peak_db >= -26:
        return "warn", "Un peu faible : monte le gain (visé : crêtes vers -12 dB)."
    return "bad", "Trop faible : monte le gain ou rapproche le micro (5 à 15 cm de la bouche)."


def build_report(labels: list[str], silence: dict, speech: dict[int, dict]) -> dict:
    """labels : nom de chaque micro testé (ordre des canaux ouverts).

    silence / speech[i] : {"channels": [{"peak_db", "rms_db", "p90_db", "zero"}, ...]}
    """
    mics = []
    overall = "ok"
    rank = {"ok": 0, "warn": 1, "bad": 2}
    for i, label in enumerate(labels):
        msgs: list[tuple[str, str]] = []
        item = {"label": label}
        noise = silence["channels"][i]
        sp = speech.get(i)
        if noise["zero"] and (sp is None or sp["channels"][i]["zero"]):
            msgs.append(("bad", "Aucun signal (silence absolu). Vérifie le câble, le bouton 48V et "
                                "l'autorisation du micro (Réglages Système > Confidentialité > Micro)."))
            item.update(noise_floor_db=None, speech_peak_db=None, snr_db=None, bleed_db=None)
        else:
            item["noise_floor_db"] = round(noise["rms_db"], 1)
            nf = noise["rms_db"]
            if nf > -52:
                msgs.append(("bad", f"Bruit de fond élevé ({nf:.0f} dB) : ventilateur, pièce bruyante ou gain trop haut. "
                                    "Un micro à condensateur capte tout : coupe clim/ordi bruyant, ferme les fenêtres."))
            elif nf > -60:
                msgs.append(("warn", f"Bruit de fond moyen ({nf:.0f} dB). Le traitement audio (phase 3) le réduira."))
            if sp is None:
                msgs.append(("warn", "Voix non testée."))
                item.update(speech_peak_db=None, snr_db=None, bleed_db=None)
            else:
                main = sp["channels"][i]
                item["speech_peak_db"] = round(main["peak_db"], 1)
                lvl, text = _level(main["peak_db"])
                msgs.append((lvl, text))
                snr = main["p90_db"] - nf
                item["snr_db"] = round(snr, 1)
                if snr < 35:
                    msgs.append(("warn" if snr >= 28 else "bad",
                                 f"Rapport signal/bruit faible ({snr:.0f} dB) : rapproche le micro de la bouche."))
                others = [sp["channels"][k]["p90_db"] for k in range(len(labels)) if k != i]
                if others:
                    bleed = max(others) - main["p90_db"]
                    item["bleed_db"] = round(bleed, 1)
                    if bleed > -15:
                        msgs.append(("bad", f"Forte diaphonie : l'autre micro capte cette voix à {bleed:.0f} dB. "
                                            "Éloigne les micros l'un de l'autre, oriente-les dos à dos, "
                                            "rapproche chacun de sa bouche. Le gate de la phase 3 aidera aussi."))
                    elif bleed > -25:
                        msgs.append(("warn", f"Diaphonie moyenne ({bleed:.0f} dB) : sera atténuée par le gate (phase 3)."))
                else:
                    item["bleed_db"] = None
        worst = max((m[0] for m in msgs), key=lambda k: rank[k], default="ok")
        item["status"] = worst
        item["messages"] = [{"level": l, "text": t} for l, t in msgs]
        overall = max(overall, worst, key=lambda k: rank[k])
        mics.append(item)
    return {"overall": overall, "mics": mics}
