from podstudio.recorder.diagnostics import build_report


def ch(peak, rms, p90, zero=False):
    return {"peak_db": peak, "rms_db": rms, "p90_db": p90, "zero": zero}


def test_good_setup():
    sil = {"channels": [ch(-70, -66, -66), ch(-70, -66, -66)]}
    sp = {0: {"channels": [ch(-12, -28, -20), ch(-40, -50, -45)]},
          1: {"channels": [ch(-45, -55, -50), ch(-13, -29, -21)]}}
    r = build_report(["A", "B"], sil, sp)
    assert r["overall"] == "ok"
    assert r["mics"][0]["bleed_db"] < -20


def test_clipping_and_bleed_flagged():
    sil = {"channels": [ch(-60, -55, -55), ch(-60, -55, -55)]}
    sp = {0: {"channels": [ch(-0.2, -15, -10), ch(-12, -25, -18)]},
          1: {"channels": [ch(-12, -25, -18), ch(-12, -25, -18)]}}
    r = build_report(["A", "B"], sil, sp)
    assert r["overall"] == "bad"
    texts = " ".join(m["text"] for m in r["mics"][0]["messages"])
    assert "Saturation" in texts and "diaphonie" in texts.lower()


def test_no_signal_points_to_permission():
    z = {"channels": [ch(-120, -120, -120, True)]}
    r = build_report(["A"], z, {0: z})
    assert r["overall"] == "bad"
    assert "autorisation" in r["mics"][0]["messages"][0]["text"]
