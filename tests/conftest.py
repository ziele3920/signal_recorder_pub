"""Shared test setup.

- Qt runs offscreen, so GUI tests need no display.
- Every test runs from the repository root, like ``python run_gui.py``, so
  relative defaults (e.g. the Spectrum template path) resolve as in the app.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.helpers import REPO_ROOT  # noqa: E402


@pytest.fixture(autouse=True)
def _run_from_repo_root(monkeypatch):
    monkeypatch.chdir(REPO_ROOT)


@pytest.fixture
def make_orchestrator(tmp_path):
    """Create orchestrators recording into ``tmp_path``; disposed after the test."""
    from src.backend.recording_orchestrator import RecordingOrchestrator

    created = []

    def factory(**kwargs):
        kwargs.setdefault("output_dir", str(tmp_path / "recordings"))
        orchestrator = RecordingOrchestrator(**kwargs)
        created.append(orchestrator)
        return orchestrator

    yield factory
    for orchestrator in created:
        orchestrator.dispose()


@pytest.fixture
def devices_controller():
    """A DevicesController whose worker log listener is stopped after the test."""
    from src.backend.devices_controller import DevicesController

    controller = DevicesController()
    yield controller
    controller.shutdown()
