from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import ClassVar

import pylsl

from ..base_device import BaseDevice
from ..config_schema import ConfigField

try:
    import msvcrt
except ImportError:  # not Windows
    msvcrt = None
    import fcntl

logger = logging.getLogger(__name__)


class MuseSAthena(BaseDevice):
    """Multi-stream Muse S Athena device using the bundled OpenMuse package.

    A single BLE connection (one OpenMuse subprocess) can publish several
    sensor streams concurrently: ``EEG`` (256 Hz), ``ACCGYRO`` (52 Hz) and
    ``OPTICS`` (64 Hz). Each enabled stream is exposed as a ``DeviceStream``
    with its own queue, sample counter, channels and sampling rate, and is read
    by its own LSL inlet/reader thread.
    """

    STREAM_KINDS: ClassVar[tuple[str, ...]] = ("EEG", "ACCGYRO", "OPTICS")
    AVAILABLE_STREAMS: ClassVar[tuple[str, ...]] = STREAM_KINDS
    DESCRIPTION = "Muse S Athena headband over Bluetooth LE: EEG, motion and optical sensors."
    ICON = "brain-circuit"
    DEFAULT_PRESET: ClassVar[str] = "p1041"
    # OpenMuse presets offered in the GUI (other values can still be typed).
    PRESETS: ClassVar[tuple[str, ...]] = (
        "p20", "p21", "p50", "p51", "p60", "p61", "p1034", "p1035",
        "p1041", "p1042", "p1043", "p1044", "p1045", "p1046", "p4129",
    )
    SCAN_TIMEOUT_S: ClassVar[float] = 6.0
    STREAM_DISCOVERY_TIMEOUT_S: ClassVar[float] = 12.0
    PROCESS_SHUTDOWN_TIMEOUT_S: ClassVar[float] = 3.0

    def __init__(
        self,
        device_name: str = "MuseSAthena",
        streams=None,
        address: str | None = None,
        preset: str = DEFAULT_PRESET,
    ):
        enabled_kinds = self._normalize_stream_kinds(streams)

        normalized_address = str(address).strip() if address is not None else ""
        normalized_preset = str(preset).strip()
        if not normalized_preset:
            raise ValueError("preset must be a non-empty string")

        super().__init__(device_name, manufacturer="Interaxon", model="Muse S Athena")

        self.enabled_kinds = enabled_kinds
        self.address = normalized_address or None
        self.preset = normalized_preset

        # One DeviceStream per enabled sensor kind.
        for kind in self.enabled_kinds:
            self._add_stream(kind)

        self._repo_root = Path(__file__).resolve().parents[4]
        self._resolved_address: str | None = None
        self._resolved_device_name: str | None = None
        self._stream_process: subprocess.Popen[bytes] | None = None
        self._inlets: dict[str, pylsl.StreamInlet] = {}
        self._reader_threads: dict[str, threading.Thread] = {}
        self._reader_running = False
        # Open, locked file claiming the headset (see _acquire_address_lock).
        self._address_lock_fd: int | None = None

    @classmethod
    def config_schema(cls):
        return (
            ConfigField("address", "",
                        help="Bluetooth address of the headset; empty = the only Muse found"),
            ConfigField("preset", cls.DEFAULT_PRESET, choices=cls.PRESETS,
                        help="OpenMuse preset (which sensors and rates the headset sends)"),
        )

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        problems = super().validate_config(config)
        preset = config.get("preset", cls.DEFAULT_PRESET)
        if isinstance(preset, str) and not preset.strip():
            problems.append("preset must not be empty")
        return problems

    @classmethod
    def _normalize_stream_kinds(cls, streams) -> list[str]:
        """Validate and normalize the requested stream kinds.

        Defaults to all available kinds when nothing is requested.
        """
        if streams is None:
            return list(cls.STREAM_KINDS)

        if isinstance(streams, str):
            streams = [streams]

        normalized: list[str] = []
        for raw in streams:
            kind = str(raw).strip().upper()
            if not kind:
                continue
            if kind not in cls.STREAM_KINDS:
                supported = ", ".join(cls.STREAM_KINDS)
                raise ValueError(f"stream kind '{raw}' invalid; must be one of: {supported}")
            if kind not in normalized:
                normalized.append(kind)

        if not normalized:
            raise ValueError("At least one Muse stream must be enabled")
        return normalized

    async def connect(self) -> bool:
        logger.info(f"[{self.device_name}] Connecting...")

        try:
            self._configure_lsl_environment()
            device = await asyncio.to_thread(self._discover_device)
        except Exception as exc:
            logger.error(f"[{self.device_name}] Connection error: {exc}")
            return False

        self._resolved_address = str(device["address"])
        self._resolved_device_name = str(device.get("name") or self.device_name)
        self._connected = True
        logger.info(
            f"[{self.device_name}] Connected to "
            f"{self._resolved_device_name} ({self._resolved_address}) "
            f"streams: {', '.join(self.enabled_kinds)}"
        )
        return True

    async def disconnect(self) -> bool:
        logger.info(f"[{self.device_name}] Disconnecting...")

        try:
            if self._is_reading:
                await self.stop_data_reading()
        except Exception as exc:
            logger.error(f"[{self.device_name}] Disconnect cleanup error: {exc}")
            return False

        self._connected = False
        self._resolved_address = None
        self._resolved_device_name = None
        for stream in self.streams.values():
            stream.set_signals_info([])
            stream.set_sampling_rate(0.0)
        logger.info(f"[{self.device_name}] Disconnected")
        return True

    async def calibrate(self) -> bool:
        logger.info(f"[{self.device_name}] Calibration not required")
        self._is_calibrated = True
        return True

    async def start_data_reading(self) -> bool:
        if not self._connected or not self._resolved_address:
            logger.warning(f"[{self.device_name}] Not connected. Call connect() first.")
            return False

        if self._is_reading:
            logger.warning(f"[{self.device_name}] Already reading")
            return True

        if not self._acquire_address_lock():
            logger.error(
                f"[{self.device_name}] Another MuseSAthena instance is already using "
                f"{self._resolved_address}. Use one row per physical headset."
            )
            return False

        logger.info(
            f"[{self.device_name}] Starting streams {', '.join(self.enabled_kinds)} "
            f"for {self._resolved_address}..."
        )

        for stream in self.streams.values():
            stream.reset_queue()
            stream.reset_sample_count()

        try:
            self._configure_lsl_environment()
            self._start_stream_process()
            await asyncio.to_thread(self._attach_all_streams)
        except Exception as exc:
            logger.error(f"[{self.device_name}] Start reading error: {exc}")
            self._cleanup_runtime()
            self._release_address_lock()
            return False

        self._reader_running = True
        self._reader_threads = {}
        for kind in self.enabled_kinds:
            thread = threading.Thread(
                target=self._pull_samples,
                args=(kind,),
                daemon=True,
            )
            self._reader_threads[kind] = thread
            thread.start()

        self._is_reading = True
        logger.info(f"[{self.device_name}] Data reading started")
        return True

    async def stop_data_reading(self) -> bool:
        if not self._is_reading:
            logger.warning(f"[{self.device_name}] Not reading")
            return True

        logger.info(f"[{self.device_name}] Stopping reading...")
        self._reader_running = False

        for thread in self._reader_threads.values():
            thread.join(timeout=2.0)
        self._reader_threads = {}

        self._cleanup_runtime()
        self._release_address_lock()
        self._is_reading = False
        logger.info(f"[{self.device_name}] Reading stopped")
        return True

    async def restore_connection(self) -> bool:
        """Restore Muse streams by reconnecting and resuming reading."""
        with self._restore_lock:
            if self._is_restoring_connection:
                logger.warning(f"[{self.device_name}] Restore connection already in progress")
                return False
            self._is_restoring_connection = True

        try:
            await self.stop_data_reading()
            await self.disconnect()
            connected = await self.connect()

            if connected:
                if await self.start_data_reading():
                    return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Restore connection error: {e}")
        finally:
            with self._restore_lock:
                self._is_restoring_connection = False
        return False

    def get_device_info(self) -> dict:
        info = {**super().get_device_info(), "preset": self.preset}
        if self._resolved_address:
            info["address"] = self._resolved_address
        if self._resolved_device_name:
            info["bluetooth_name"] = self._resolved_device_name
        return info

    def test_connection(self) -> bool:
        if not self._connected:
            return False
        if self._is_reading:
            return self._stream_process is not None and self._stream_process.poll() is None
        return self._resolved_address is not None

    def _discover_device(self) -> dict[str, str]:
        from .OpenMuse.muse import find_muse

        devices = find_muse(timeout=self.SCAN_TIMEOUT_S, verbose=False)
        if not devices:
            raise RuntimeError("No Muse S Athena headset found during BLE discovery")

        if self.address:
            target = self.address.casefold()
            for device in devices:
                candidate = str(device.get("address") or "")
                if candidate.casefold() == target:
                    return {
                        "name": str(device.get("name") or self.device_name),
                        "address": candidate,
                    }
            raise RuntimeError(f"Configured Muse address not found: {self.address}")

        if len(devices) > 1:
            raise RuntimeError(
                "Multiple Muse devices found. Set 'address' in init_kwargs to choose one."
            )

        device = devices[0]
        return {
            "name": str(device.get("name") or self.device_name),
            "address": str(device.get("address") or ""),
        }

    def _start_stream_process(self) -> None:
        if not self._resolved_address:
            raise RuntimeError("No resolved Muse address available")

        # One subprocess streams every enabled sensor over a single BLE link.
        stream_command = (
            "from src.plugins.devices.muse_s_athena.OpenMuse.stream import stream; "
            "import sys; "
            "stream(address=sys.argv[1], preset=sys.argv[2], verbose=False, "
            "sensors=sys.argv[3].split(','))"
        )
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        self._stream_process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                stream_command,
                self._resolved_address,
                self.preset,
                ",".join(self.enabled_kinds),
            ],
            cwd=str(self._repo_root),
            env=dict(os.environ),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )

    def _attach_all_streams(self) -> None:
        """Resolve one LSL inlet per enabled sensor and populate stream metadata."""
        if not self._resolved_address:
            raise RuntimeError("No resolved Muse address available")

        self._inlets = {}
        pending = list(self.enabled_kinds)
        deadline = time.monotonic() + self.STREAM_DISCOVERY_TIMEOUT_S

        while pending and time.monotonic() < deadline:
            if self._stream_process is not None and self._stream_process.poll() is not None:
                raise RuntimeError(
                    "OpenMuse stream process exited before the LSL streams became available"
                )

            for kind in list(pending):
                streams = pylsl.resolve_byprop("name", self._stream_name(kind), timeout=1.0)
                if not streams:
                    continue

                inlet = pylsl.StreamInlet(streams[0])
                info = inlet.info()
                channel_names = self._read_channel_names(info)
                self._inlets[kind] = inlet

                stream = self.streams[kind]
                stream.set_signals_info(channel_names)
                stream.set_sampling_rate(float(info.nominal_srate() or 0.0))
                pending.remove(kind)

            if pending:
                time.sleep(0.25)

        if pending:
            raise RuntimeError(
                f"Timed out waiting for Muse LSL streams: {', '.join(pending)}"
            )

    def _pull_samples(self, kind: str) -> None:
        inlet = self._inlets.get(kind)
        stream = self.streams.get(kind)
        if inlet is None or stream is None:
            return

        while self._reader_running:
            try:
                sample, timestamp = inlet.pull_sample(timeout=1.0)
            except Exception as exc:
                logger.error(f"[{self.device_name}] Error pulling {kind} sample: {exc}")
                break

            if not sample:
                continue

            row = [float(value) for value in sample]
            stream.data_queue.put({"timestamp": float(timestamp), "data": row})
            stream.increment_sample_count()

    def _cleanup_runtime(self) -> None:
        inlets = self._inlets
        self._inlets = {}
        for inlet in inlets.values():
            try:
                inlet.close_stream()
            except Exception:
                pass

        process = self._stream_process
        self._stream_process = None
        if process is not None:
            try:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=self.PROCESS_SHUTDOWN_TIMEOUT_S)
            except Exception:
                try:
                    process.kill()
                    process.wait(timeout=self.PROCESS_SHUTDOWN_TIMEOUT_S)
                except Exception:
                    pass

    def _acquire_address_lock(self) -> bool:
        """Claim the headset so a second device row cannot stream it too.

        Every device runs in its own worker process, so the claim is an OS lock
        on a per-address file rather than process memory. The OS releases it
        when the process exits, so a crashed worker never leaves it claimed.
        """
        if not self._resolved_address:
            return False
        if self._address_lock_fd is not None:
            return True

        safe_address = re.sub(r"[^0-9A-Za-z]", "_", self._resolved_address)
        lock_path = os.path.join(
            tempfile.gettempdir(), f"signal_recorder_muse_{safe_address}.lock"
        )
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT)
        try:
            if msvcrt is not None:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._address_lock_fd = fd
        return True

    def _release_address_lock(self) -> None:
        fd = self._address_lock_fd
        if fd is None:
            return
        self._address_lock_fd = None
        try:
            if msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(fd)

    def _stream_name(self, kind: str) -> str:
        if not self._resolved_address:
            raise RuntimeError("No resolved Muse address available")
        return f"Muse-{kind} ({self._resolved_address})"

    @staticmethod
    def _read_channel_names(info: pylsl.StreamInfo) -> list[str]:
        channel_names: list[str] = []

        try:
            channel_node = info.desc().child("channels").child("channel")
            for _ in range(info.channel_count()):
                if channel_node.empty():
                    break
                label = channel_node.child_value("label") or ""
                channel_names.append(label or f"ch_{len(channel_names) + 1}")
                channel_node = channel_node.next_sibling()
        except Exception:
            channel_names = []

        if channel_names:
            return channel_names

        return [f"ch_{index + 1}" for index in range(info.channel_count())]

    @staticmethod
    def _configure_lsl_environment() -> None:
        from .OpenMuse.utils import configure_lsl_api_cfg

        configure_lsl_api_cfg()
