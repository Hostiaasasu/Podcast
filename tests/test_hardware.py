from podstudio.hardware import Hardware, choose_profile


def hw(**kw):
    base = dict(system="Darwin", arch="arm64", chip="Apple M4", ram_gb=16.0, cores=10, macos="26.6.1")
    base.update(kw)
    return Hardware(**base)


def test_m4_16gb_gets_the_fast_path():
    p = choose_profile(hw())
    assert (p.whisper_backend, p.whisper_model, p.video_hw_hevc, p.parallel_jobs) == ("mlx", "large-v3-turbo", True, 2)


def test_intel_2016_gets_cpu_fallback():
    p = choose_profile(hw(arch="x86_64", chip="Intel Core i5", ram_gb=8.0, cores=4, macos="12.7"))
    assert p.whisper_backend == "faster-whisper" and p.whisper_model == "small"
    assert p.video_hw_hevc is False and p.notes


def test_low_ram_apple_silicon_is_serialised():
    assert choose_profile(hw(ram_gb=8.0)).parallel_jobs == 1
