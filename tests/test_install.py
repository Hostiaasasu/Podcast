"""Scripts d'installation : testés hors Mac avec des commandes factices (Mac simulé, aucun téléchargement)."""
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash requis")


def make_tarball(dst: Path) -> Path:
    with tarfile.open(dst, "w:gz") as t:
        for f in ("install.sh", "Lancer.command", "Installer PodStudio.command", "Mettre a jour.command", "get-podstudio.sh", "pyproject.toml"):
            t.add(ROOT / f, arcname=f"Podcast-main/{f}")
    return dst


def test_one_line_install_updates_code_and_keeps_environment(tmp_path):
    src = make_tarball(tmp_path / "src.tgz")
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    env = dict(os.environ, HOME=str(home), PODSTUDIO_TEST="1", PODSTUDIO_SKIP_INSTALL="1", PODSTUDIO_SRC_TARBALL=str(src))
    r = subprocess.run(["bash", str(ROOT / "get-podstudio.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    app = home / "PodStudio-app"
    assert (app / "install.sh").exists() and os.access(app / "Lancer.command", os.X_OK) and os.access(app / "install.sh", os.X_OK)
    (app / ".venv").mkdir()
    (app / ".venv" / "keep").write_text("x")
    (app / "obsolete.txt").write_text("vieux")
    r = subprocess.run(["bash", str(ROOT / "get-podstudio.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 0
    assert (app / ".venv" / "keep").exists() and not (app / "obsolete.txt").exists()          # mise à jour : code remplacé, environnement gardé


def test_private_repo_message_is_clear(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text("#!/bin/bash\nexit 22\n")
    (bin_ / "curl").chmod(0o755)
    env = dict(os.environ, HOME=str(tmp_path / "h"), PODSTUDIO_TEST="1", PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["bash", str(ROOT / "get-podstudio.sh")], env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "PodStudio.zip" in r.stderr


def test_install_fast_creates_desktop_shortcut_and_installs_extras_in_background(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    shutil.copy(ROOT / "install.sh", app / "install.sh")
    (app / "Lancer.command").write_text("#!/bin/bash\n")
    (app / "remotion").mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in {"uv": "exit 0", "xattr": "exit 0", "uname": "echo Darwin", "sw_vers": "echo 14.7.6", "curl": "exit 1"}.items():
        (bin_ / name).write_text(f"#!/bin/bash\n{body}\n")
        (bin_ / name).chmod(0o755)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    env = dict(os.environ, HOME=str(home), PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["bash", str(app / "install.sh"), "--fast"], env=env, capture_output=True, text=True, cwd=app, timeout=60)
    assert r.returncode == 0, r.stderr
    sc = home / "Desktop" / "PodStudio.command"
    assert sc.exists() and os.access(sc, os.X_OK) and str(app) in sc.read_text()
    assert "arrière-plan" in r.stdout
    log = home / "PodStudio" / "installation-suite.log"
    import time
    for _ in range(30):
        if log.exists() and "Remotion non installé" in log.read_text():
            break
        time.sleep(0.2)
    assert log.exists() and "Habillage animé" in log.read_text()
