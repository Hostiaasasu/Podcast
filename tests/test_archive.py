import hashlib
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podstudio import archive as ARC
from podstudio.media import MediaError
from podstudio.server import create_app
from scenario import Ctx, build_single_show


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def wait_kind(c, pid, kind, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = next(x for x in c.get(f"/api/projects/{pid}/jobs").json() if x["kind"] == kind)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.3)
    raise TimeoutError


@pytest.fixture
def show(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    store, pid = build_single_show(tmp_path / "show", seconds=34.0)
    root = store.path(pid)
    (root / "exports").mkdir(exist_ok=True)
    (root / "exports" / "rush.mp4").write_bytes(os.urandom(300_000))
    (root / "recordings" / "take-001").mkdir(parents=True)
    (root / "recordings" / "take-001" / "ch1.wav").write_bytes(os.urandom(500_000))
    (root / "work" / "proxies").mkdir(parents=True, exist_ok=True)
    (root / "work" / "proxies" / "p.mp4").write_bytes(os.urandom(100_000))
    drive = tmp_path / "Drive"
    drive.mkdir()
    return store, pid, root, drive


def test_archive_verifies_then_frees_space_and_restore_roundtrip(show):
    store, pid, root, drive = show
    orig = Path(store.load(pid)["media"][0]["path"])
    orig_sha, ex_sha = sha(orig), sha(root / "exports" / "rush.mp4")
    info = ARC.archive_project(Ctx(), store, pid, str(drive), delete_local=True, include_imported=True, delete_imported=True)
    d = drive / pid
    assert info["state"] == "archived" and (d / "archive.json").exists()
    assert sha(d / "project" / "exports" / "rush.mp4") == ex_sha                 # copie identique
    assert not (d / "project" / "work" / "proxies").exists()                      # proxies recalculables : pas envoyés
    assert not (root / "exports").exists() and not (root / "recordings").exists() and not (root / "work").exists()
    assert not orig.exists() and info["freed_bytes"] > 800_000                    # place libérée, original compris (demandé)
    assert (root / "project.json").exists() and (root / "transcript").exists() and (root / "ARCHIVE.txt").exists()
    assert (d / "_media").is_dir() and sha(next((d / "_media").iterdir())) == orig_sha
    # un épisode archivé refuse les tâches, avec un message clair
    from podstudio.jobs import JobManager
    with pytest.raises(MediaError, match="archivé"):
        JobManager(store).submit(pid, "analyse", lambda c: None)
    with pytest.raises(Exception, match="archivé"):
        store.next_take(pid)
    # restauration : tout revient, chemins corrigés si besoin
    ARC.restore_project(Ctx(), store, pid)
    assert sha(root / "exports" / "rush.mp4") == ex_sha and (root / "recordings" / "take-001" / "ch1.wav").exists()
    proj = store.load(pid)
    assert proj["archive"]["state"] == "restored" and not (root / "ARCHIVE.txt").exists()
    assert sha(proj["media"][0]["path"]) == orig_sha and Path(proj["media"][0]["path"]).is_file()
    assert (drive / pid / "archive.json").exists()                                # l'archive reste au Drive


def test_originals_are_kept_unless_asked(show):
    store, pid, root, drive = show
    orig = Path(store.load(pid)["media"][0]["path"])
    ARC.archive_project(Ctx(), store, pid, str(drive), delete_local=True, include_imported=True, delete_imported=False)
    assert orig.exists() and not (root / "exports").exists()                      # l'original importé n'est PAS supprimé par défaut


def test_nothing_deleted_when_copy_is_corrupted_or_cancelled(show, monkeypatch):
    store, pid, root, drive = show
    real = ARC._hash
    monkeypatch.setattr(ARC, "_hash", lambda p, ctx=None: "0" * 64)              # la relecture de la copie ne correspond pas
    with pytest.raises(MediaError, match="différente de l'original"):
        ARC.archive_project(Ctx(), store, pid, str(drive), delete_local=True, delete_imported=True)
    assert (root / "exports" / "rush.mp4").exists() and (root / "recordings").exists()
    assert Path(store.load(pid)["media"][0]["path"]).exists()
    assert not (drive / pid).exists()                                              # pas d'archive incomplète laissée
    assert "archive" not in store.load(pid)
    monkeypatch.setattr(ARC, "_hash", real)

    class Cancelling(Ctx):
        n = 0
        def check(self):
            Cancelling.n += 1
            if Cancelling.n > 3:
                raise MediaError("Annulé")
    with pytest.raises(MediaError):
        ARC.archive_project(Cancelling(), store, pid, str(drive), delete_local=True)
    assert (root / "exports" / "rush.mp4").exists() and not (drive / pid).exists()


def test_archive_refuses_bad_destinations(show, tmp_path):
    store, pid, root, drive = show
    with pytest.raises(MediaError, match="introuvable"):
        ARC.archive_project(Ctx(), store, pid, str(tmp_path / "nope"))
    with pytest.raises(MediaError, match="dans le dossier de l'épisode"):
        ARC.archive_project(Ctx(), store, pid, str(root))
    (drive / pid).mkdir()
    (drive / pid / "x").write_text("1")
    with pytest.raises(MediaError, match="existe déjà"):
        ARC.archive_project(Ctx(), store, pid, str(drive))
    assert (root / "exports" / "rush.mp4").exists()


def test_archive_api_and_page(show, monkeypatch):
    store, pid, root, drive = show
    app = create_app(fake_audio=True, fake_transcriber=True, workdir=str(store.workdir))
    with TestClient(app) as c:
        st = c.get(f"/api/projects/{pid}/archive").json()
        assert st["archived"] is False and st["sizes"]["exports"] >= 300_000 and len(st["imported"]) == 1
        assert c.post(f"/api/projects/{pid}/archive", json={"dest": str(drive)}).status_code == 200
        j = wait_kind(c, pid, "archive")
        assert j["status"] == "done", j
        assert c.get(f"/api/projects/{pid}/archive").json()["archived"] is True
        r = c.post(f"/api/projects/{pid}/analyze", json={})                      # tâche refusée : message lisible, pas une erreur 500
        assert r.status_code == 400 and "archivé" in r.json()["detail"]
        assert c.post(f"/api/projects/{pid}/archive/restore").status_code == 200
        assert wait_kind(c, pid, "archive-restore")["status"] == "done"
        assert c.get("/archive").status_code == 200 and c.get("/api/archive/last").json()["dest"] == str(drive)
