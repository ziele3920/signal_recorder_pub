"""Which package may import which.

- ``src/ui_common`` (the shared look) knows neither app nor the backend: both the
  recorder (``src/gui``) and the viewer use it.
- ``src/recording_io`` (the recording readers) is plain Python: no Qt, no app.
- ``src/viewer`` (once it exists) uses only ``src/ui_common`` and the recording
  readers, never the recorder's GUI, backend or plugins.
"""
import ast
from pathlib import Path

import pytest

RULES = {
    "src/ui_common": ("src.gui", "src.backend", "src.plugins", "src.viewer", "src.recording_io"),
    "src/recording_io": ("src.gui", "src.backend", "src.plugins", "src.ui_common", "src.viewer", "PyQt6"),
    "src/viewer": ("src.gui", "src.backend", "src.plugins"),
}


def imported_modules(path: Path) -> set[str]:
    """Every module a file imports (absolute names; relative imports are within its package)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def forbidden_imports(folder: str, forbidden: tuple[str, ...]) -> list[str]:
    found = []
    for path in sorted(Path(folder).rglob("*.py")):
        for name in sorted(imported_modules(path)):
            if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden):
                found.append(f"{path.as_posix()}: {name}")
    return found


@pytest.mark.parametrize("folder", sorted(RULES))
def test_packages_import_only_what_they_may(folder):
    if not Path(folder).is_dir():
        pytest.skip(f"{folder} does not exist yet")
    assert forbidden_imports(folder, RULES[folder]) == []


def test_the_check_sees_forbidden_imports(tmp_path):
    module = tmp_path / "pkg" / "module.py"
    module.parent.mkdir()
    module.write_text("import os\nfrom src.gui import theme\nfrom src.ui_common.widgets import dialogs\n",
                      encoding="utf-8")
    assert forbidden_imports(str(module.parent), ("src.gui",)) == [
        f"{module.as_posix()}: src.gui", f"{module.as_posix()}: src.gui.theme"]
