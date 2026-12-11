"""The Signal Viewer: look at recordings made by the Signal Recorder.

``run()`` starts the app: its own log file, taskbar button and icon, the shared
Graphite look, then ``ViewerApp`` with the start window (or straight into a
session given on the command line). One session is open at a time: opening it
hides the start window, closing it shows the start window again.

The viewer reads recordings only through ``src/recording_io`` and looks like
the recorder through ``src/ui_common``; it never imports the recorder
(``tests/test_package_boundaries.py``).
"""
from __future__ import annotations

import logging
from pathlib import Path
import sys

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QApplication

from src.logging_setup import configure_logging, install_excepthooks
from src.recording_io import RecordingError, open_session
from src.ui_common.theme import apply_theme, set_windows_app_id
from src.ui_common.ui_state import CONFIG_DIR, UiState
from src.ui_common.widgets import dialogs
from src.viewer.recent_sessions import RecentSessions
from src.viewer.selections import Selections
from src.viewer.session_window import SessionWindow
from src.viewer.start_window import APP_NAME, StartWindow

logger = logging.getLogger(__name__)

APP_ICON = Path(__file__).parent / "assets" / "app_icon.svg"
WINDOWS_APP_ID = "SignalViewer.App"
# The viewer's remembered state (recent recordings, window size), per checkout (gitignored).
STATE_FILE = CONFIG_DIR / "viewer_state.local.ini"
# Where "Open recording…" starts the first time: the recorder's default output folder.
DEFAULT_FOLDER = Path("recordings")


class ViewerApp(QObject):
    def __init__(self, state_file: Path = STATE_FILE):
        super().__init__()
        self.ui_state = UiState(state_file)
        self.recent = RecentSessions(self.ui_state)
        self.selections = Selections(self.ui_state)
        self.start_window = StartWindow()
        self.start_window.start_folder = self.ui_state.text("open_folder", str(DEFAULT_FOLDER.resolve()))
        self.start_window.open_requested.connect(self.open_path)
        self.start_window.remove_requested.connect(self.remove_recent)
        self.session_window: SessionWindow | None = None
        self._refresh_recent()

    def show(self, path: str | None = None) -> None:
        """The start window, or the session ``path`` belongs to (the start window if it can't be opened)."""
        self.start_window.show()  # the parent of any message, and where a failure leaves the user
        if path:
            self.open_path(path)

    def open_path(self, path: str) -> bool:
        """Open the session ``path`` (any of its files) belongs to; tell the user if that fails."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            reader = open_session(path)
        except RecordingError as error:
            reader, problem = None, str(error)
        except Exception as error:  # an unreadable folder, a reader's bug: never leave the user hanging
            logger.exception("Opening %s failed", path)
            reader, problem = None, f"{Path(path).name} could not be opened: {error}"
        finally:
            QApplication.restoreOverrideCursor()
        if reader is None:
            self._report_failure(path, problem)
            return False
        logger.info("Opened %s (%s)", reader.session.id, reader.session.format)
        self.recent.add(path, reader.session)
        folder = str(Path(path).absolute().parent)
        self.ui_state.set_text("open_folder", folder)
        self.start_window.start_folder = folder
        self._refresh_recent()
        self._show_session(reader)
        return True

    def _report_failure(self, path: str, problem: str) -> None:
        listed = str(Path(path).absolute()) in self.start_window.recent_paths()
        if listed and not Path(path).exists():
            if dialogs.confirm(self.start_window, "Recording not found",
                               f"{problem}\nIt may have been moved, renamed or deleted.",
                               action="Remove from list"):
                self.remove_recent(path)
            return
        dialogs.inform(self.start_window, "Recording not opened", problem, kind="error")

    def _show_session(self, reader) -> None:
        if self.session_window is not None:
            self.session_window.closed.disconnect(self._on_session_closed)
            self.session_window.close()
            self.session_window.reader.close()
        window = SessionWindow(reader, self.selections, self.ui_state)
        geometry = self.ui_state.window_geometry()
        if geometry is not None:
            window.restoreGeometry(geometry)
        window.closed.connect(self._on_session_closed)
        self.session_window = window
        window.show()
        self.start_window.hide()

    def _on_session_closed(self) -> None:
        window, self.session_window = self.session_window, None
        if window is not None:
            self.ui_state.set_window_geometry(window.saveGeometry())
            window.reader.close()
            window.deleteLater()
        self._refresh_recent()  # a file may have gone meanwhile
        self.start_window.show()

    def remove_recent(self, path: str) -> None:
        self.recent.remove(path)
        self._refresh_recent()

    def _refresh_recent(self) -> None:
        self.start_window.set_recent(self.recent.entries())


def run(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    configure_logging(file_name="signal_viewer.log")
    install_excepthooks()
    set_windows_app_id(WINDOWS_APP_ID)  # its own taskbar button and icon, before any window
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    apply_theme(app, window_icon=APP_ICON)
    viewer = ViewerApp()
    viewer.show(argv[1] if len(argv) > 1 else None)
    return app.exec()


if __name__ == "__main__":
    sys.exit(run())
