"""JSON-backed persistent storage for recording presets.

The app reads and writes ``config/presets.local.json``: gitignored, one per
checkout, so selecting or saving presets never shows up in git. On first run it
is created as a copy of the tracked ``config/recording_presets.json`` (the
shipped presets, never written by the app), or with the built-in Simulator
preset if that file is missing or unreadable.

A presets file that can't be read is never overwritten: the store shows the
shipped presets instead, reports the problem in ``load_error`` and refuses to
save (``PresetStoreError``) until the file is fixed. A single preset entry that
can't be read is hidden but kept in the file. Writes go through a temporary
file and ``os.replace``, so a crash mid-write leaves the previous file intact.
"""

import contextlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from src.gui.models.presets import RecordingPreset, default_simulator_preset

logger = logging.getLogger(__name__)

_CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"
LOCAL_PRESETS_FILE = _CONFIG_DIR / "presets.local.json"
SHIPPED_PRESETS_FILE = _CONFIG_DIR / "recording_presets.json"


class PresetStoreError(RuntimeError):
    """Presets could not be saved; the message is meant for the user."""


class _UnreadableFile(Exception):
    pass


def _entry_name(item: Any) -> str:
    """A raw preset entry's name, normalized like ``RecordingPreset.from_dict``."""
    if not isinstance(item, dict):
        return ""
    return str(item.get("name", "UnnamedPreset")).strip() or "UnnamedPreset"


def _same_name(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


class PresetStore:
    """JSON-backed persistent storage for recording presets."""

    def __init__(self, file_path: Path | None = None, seed_path: Path | None = SHIPPED_PRESETS_FILE):
        """
        Args:
            file_path: The presets file the app reads and writes.
            seed_path: Presets copied into a new ``file_path`` and shown while
                it is unreadable; None (or missing/unreadable) uses the
                built-in Simulator preset.
        """
        self.file_path = Path(file_path) if file_path else LOCAL_PRESETS_FILE
        self.seed_path = Path(seed_path) if seed_path else None
        # Set while the presets file can't be read (user-facing message).
        self.load_error: str | None = None
        self._ensure_exists()
        self._read_payload()  # sets load_error right away

    # ------------------------------------------------------------------
    #  Public API
    # ------------------------------------------------------------------

    def list_presets(self) -> list[RecordingPreset]:
        presets = []
        for item in self._read_payload()["presets"]:
            preset = self._parse_preset(item)
            if preset is not None:
                presets.append(preset)
        return presets

    def get_preset(self, name: str) -> RecordingPreset | None:
        for preset in self.list_presets():
            if _same_name(preset.name, name):
                return preset
        return None

    def problems(self) -> list[str]:
        """What could not be read from the presets file, as messages (empty = all fine)."""
        payload = self._read_payload()
        problems = [self.load_error] if self.load_error else []
        if self.load_error is None:
            for index, item in enumerate(payload["presets"], start=1):
                if self._parse_preset(item) is None:
                    problems.append(
                        f"Preset {index} ('{_entry_name(item)}') in {self.file_path} can't be read, "
                        "so it is not shown. It is kept in the file."
                    )
        return problems

    def save_preset(self, preset: RecordingPreset) -> None:
        """Add or replace (same name, ignoring case) a preset and make it the last used.

        Raises:
            PresetStoreError: If the presets file can't be read or written.
        """
        payload = self._writable_payload()
        entries = payload["presets"]
        for index, item in enumerate(entries):
            if _same_name(_entry_name(item), preset.name):
                entries[index] = preset.to_dict()
                break
        else:
            entries.append(preset.to_dict())
        payload["last_used"] = preset.name
        self._write_payload(payload)

    def delete_preset(self, name: str) -> bool:
        """Delete a preset by name (ignoring case); False if there is none.

        Raises:
            PresetStoreError: If the presets file can't be read or written.
        """
        payload = self._writable_payload()
        entries = [item for item in payload["presets"] if not _same_name(_entry_name(item), name)]
        if len(entries) == len(payload["presets"]):
            return False
        payload["presets"] = entries
        if _same_name(str(payload.get("last_used", "")), name):
            remaining = [p for p in (self._parse_preset(item) for item in entries) if p is not None]
            payload["last_used"] = remaining[0].name if remaining else ""
        self._write_payload(payload)
        return True

    def get_last_used_name(self) -> str | None:
        value = str(self._read_payload().get("last_used", "")).strip()
        return value or None

    def set_last_used_name(self, name: str) -> None:
        """Remember the selected preset. Never raises: this is only a convenience."""
        payload = self._read_payload()
        if self.load_error or payload.get("last_used") == name:
            return
        payload["last_used"] = name
        try:
            self._write_payload(payload)
        except PresetStoreError as exc:
            logger.warning("Could not remember the last used preset: %s", exc)

    # ------------------------------------------------------------------
    #  File handling
    # ------------------------------------------------------------------

    def _ensure_exists(self) -> None:
        if self.file_path.exists():
            return
        payload = self._seed_payload()
        try:
            self._write_payload(payload)
        except PresetStoreError as exc:
            logger.error("%s", exc)
            return
        logger.info("Created %s from %s", self.file_path, self.seed_path or "the default preset")

    def _seed_payload(self) -> dict[str, Any]:
        if self.seed_path is not None:
            try:
                return self._load(self.seed_path)
            except _UnreadableFile as exc:
                if self.seed_path.exists():
                    logger.warning("Shipped presets %s can't be read (%s)", self.seed_path, exc)
        default_preset = default_simulator_preset()
        return {"version": 1, "last_used": default_preset.name, "presets": [default_preset.to_dict()]}

    def _read_payload(self) -> dict[str, Any]:
        """The presets file's content; the shipped presets while it can't be read."""
        try:
            payload = self._load(self.file_path)
        except _UnreadableFile as exc:
            message = (
                f"The presets file {self.file_path} can't be read ({exc}). It was left unchanged; "
                "until it is fixed (or deleted, to start again from the shipped presets), "
                "the shipped presets are shown and changes can't be saved."
            )
            if message != self.load_error:
                logger.warning(message)  # the GUI reports problems() to the user
            self.load_error = message
            return self._seed_payload()
        self.load_error = None
        return payload

    def _writable_payload(self) -> dict[str, Any]:
        payload = self._read_payload()
        if self.load_error:
            raise PresetStoreError(self.load_error)
        return payload

    @staticmethod
    def _load(path: Path) -> dict[str, Any]:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:  # ValueError: invalid JSON or text encoding
            raise _UnreadableFile(str(exc)) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("presets", []), list):
            raise _UnreadableFile("not a presets file: expected an object with a 'presets' list")
        payload.setdefault("version", 1)
        payload.setdefault("last_used", "")
        payload.setdefault("presets", [])
        return payload

    @staticmethod
    def _parse_preset(item: Any) -> RecordingPreset | None:
        if not isinstance(item, dict):
            return None
        try:
            return RecordingPreset.from_dict(item)
        except (TypeError, ValueError, KeyError, AttributeError):
            return None

    def _write_payload(self, payload: dict[str, Any]) -> None:
        """Replace the presets file atomically.

        Raises:
            PresetStoreError: If the file can't be written.
        """
        tmp_path = None
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=f"{self.file_path.name}.", suffix=".tmp", dir=self.file_path.parent
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(5):
                try:
                    os.replace(tmp_path, self.file_path)
                    break
                except PermissionError:
                    # Windows: the file can be held briefly (virus scanner, editor).
                    if attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        except (OSError, TypeError, ValueError) as exc:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)
            raise PresetStoreError(f"Could not save the presets to {self.file_path}: {exc}") from exc
