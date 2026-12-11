import asyncio
import logging
import sys

from PyQt6.QtWidgets import QApplication
from qasync import QEventLoop

from src.gui.bridge.log_bridge import GuiLogHandler
from src.gui.main_window import MainWindow
from src.ui_common.theme import apply_theme, set_windows_app_id
from src.logging_setup import (
    configure_logging,
    handle_async_exception,
    install_excepthooks,
)


def run() -> None:
    configure_logging()
    install_excepthooks()

    set_windows_app_id()  # its own taskbar button and icon, before any window
    app = QApplication(sys.argv)
    app.setApplicationName("Signal Recorder")
    apply_theme(app)

    # Route ERROR+ log records to GUI popups; show just the message text.
    gui_log_handler = GuiLogHandler()
    gui_log_handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger().addHandler(gui_log_handler)

    window = MainWindow(log_emitter=gui_log_handler.emitter)
    window.show()

    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    loop.set_exception_handler(handle_async_exception)

    with loop:
        loop.run_forever()


if __name__ == "__main__":
    run()
