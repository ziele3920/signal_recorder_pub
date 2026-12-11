"""Each app logs to its own file in logs/."""
import logging

import src.logging_setup as logging_setup


def test_each_app_has_its_own_log_file(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_setup, "_configured", False)
    monkeypatch.setattr(logging_setup, "_enable_faulthandler", lambda log_dir: None)
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        path = logging_setup.configure_logging(log_dir=str(tmp_path), file_name="signal_viewer.log")
        logging.getLogger("test").info("hello")
        assert path == str(tmp_path / "signal_viewer.log")
        assert logging_setup.configure_logging(log_dir=str(tmp_path)) == str(tmp_path / "signal_recorder.log")
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(level)
    assert "hello" in (tmp_path / "signal_viewer.log").read_text(encoding="utf-8")
