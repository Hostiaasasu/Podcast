import pytest

from podstudio.project import ProjectStore
from podstudio.recorder.backends import FakeBackend
from podstudio.recorder.engine import Engine


@pytest.fixture
def setup(tmp_path):
    def make(**kw):
        be = FakeBackend(manual=True, **kw)
        store = ProjectStore(tmp_path / "work")
        eng = Engine(be, store)
        eng.start_beep_delay = 0.0
        eng.beep_settle = 0.0
        proj = store.create("Épisode test")
        eng.open(0, [{"index": 0, "label": "Kays"}, {"index": 1, "label": "Invité"}])
        return be, store, eng, proj
    return make
