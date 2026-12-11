import logging
import queue as queue_mod
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from src import shared_clock
from src.naming import name_problem
from src.backend import session_manifest
from src.backend.devices_controller import DevicesController
from src.backend.session_writers import CSV, OUTPUT_FORMATS, SessionWriter, make_writer
from src.plugins.devices.base_device import BaseDevice, DeviceStream, SampleBlock

logger = logging.getLogger(__name__)

# Markers CSV type of the markers a device's marker stream delivers.
DEVICE_MARKER = "device_marker"


class RecordingController:
    """Controller for recording data from all device streams.

    This controller:
    - Subscribes to each stream's data queue across all reading devices
    - Runs one recording thread per (device, stream)
    - Records the session's markers (markers, notes, the markers of devices'
      marker streams, and automatic events such as pauses and stalls) and its
      session manifest (session_manifest.py)
    - Handles start/stop/pause/resume recording operations

    How it is stored is the job of a ``SessionWriter`` of the output format
    (session_writers.py): CSV files, or one XDF file.
    """

    def __init__(self, devices_controller: DevicesController, output_dir: str = None,
                 output_format: str = CSV, snirf: bool = False):
        """Initialize the recording controller.

        Args:
            devices_controller: DevicesController instance managing the devices
            output_dir: Directory to save recordings (default: current directory)
            output_format: One of ``OUTPUT_FORMATS`` (CSV files, one XDF file, or one HDF5 file)
            snirf: HDF5 only: also a SNIRF group for each fNIRS device
        """
        if output_format not in OUTPUT_FORMATS:
            raise ValueError(f"Unknown output format {output_format!r} (one of {', '.join(OUTPUT_FORMATS)})")
        self.devices_controller = devices_controller
        self.output_dir = Path(output_dir) if output_dir else Path.cwd()
        self.output_format = output_format
        self.snirf = bool(snirf)
        self.recording = False
        self.paused = False
        # Keyed by (device_name, stream_name).
        self.recording_threads: dict[tuple[str, str], threading.Thread] = {}
        self._writer: Optional[SessionWriter] = None
        # The last session's writer while it has work after Stop (``complete_output``).
        self._finished_writer: Optional[SessionWriter] = None
        self.recording_start_time = None
        self.buffer_size = 100  # Write every 100 samples...
        # ...or after this long, so a crash loses at most ~1 s of a slow stream.
        self.flush_interval_s = 1.0
        # Queue items a recording thread takes at once (single samples or blocks).
        self.max_items_per_batch = 1000
        self.preview_batch_size = 20
        # Flush partial preview batches after this long so slow streams
        # (e.g. 1 Hz) still update the GUI promptly (the plots show the last
        # samples about DISPLAY_DELAY_S after they were taken).
        self.preview_max_interval_s = 0.1
        self._preview_callback: Optional[Callable[[str, str, "np.ndarray | list[list[float]]"], None]] = None
        # Called with (device, stream, timestamp, number, name) for each device marker.
        self._marker_callback: Optional[Callable[[str, str, float, int, str], None]] = None
        # Marker number -> name (the GUI's marker list), for device markers.
        self._marker_names: dict[int, str] = {}
        self._state_lock = threading.Lock()
        self._markers_lock = threading.Lock()
        # The session manifest: written at start, completed at stop.
        self._manifest: Optional[dict] = None
        # Per (device, stream): rows written and their first/last timestamp.
        self._stream_stats: dict[tuple[str, str], dict] = {}
        self._started_monotonic = 0.0
        self._paused_since: Optional[float] = None  # time.monotonic() of the pause
        self._paused_total_s = 0.0

    def set_preview_callback(self, callback: Optional[Callable[[str, str, "np.ndarray | list[list[float]]"], None]]) -> None:
        """Set callback for preview sample batches.

        Args:
            callback: Function called with (device_name, stream_name, rows):
                rows ``[timestamp, *signal_values]`` as one 2-D float array
                (made here, off the GUI thread), or as lists when the rows have
                different lengths
        """
        self._preview_callback = callback

    def set_marker_callback(self, callback: Optional[Callable[[str, str, float, int, str], None]]) -> None:
        """Set the callback for device markers: (device, stream, timestamp, number, name)."""
        self._marker_callback = callback

    def start_recording(self, session_info: Optional[dict] = None,
                        marker_names: Optional[dict[int, str]] = None) -> bool:
        """Start recording from all reading device streams.

        All or nothing: if the folder or any file can't be created, the
        threads already started are stopped, the files created so far are
        removed and False is returned, so a later start begins clean.

        Args:
            session_info: Extra facts for the session manifest, e.g.
                ``{"preset": name}``.
            marker_names: Marker number -> name, used for the markers of
                devices' marker streams (others are named by their number).

        Returns:
            bool: True if recording started successfully, False otherwise
        """
        devices = self.devices_controller.get_reading_devices()

        if not devices:
            logger.error("No devices are currently reading. Start reading first.")
            return False

        if self.recording:
            logger.warning("Recording already in progress")
            return True

        with self._state_lock:
            self.paused = False
        self._paused_since = None
        self._paused_total_s = 0.0
        self._marker_names = {int(number): str(name) for number, name in (marker_names or {}).items()}

        # Create output directory if it doesn't exist
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.error("Cannot create the recording folder %s: %s", self.output_dir, exc)
            return False

        # Set recording start time
        self.recording_start_time = datetime.now()
        self._started_monotonic = time.monotonic()  # duration, immune to clock changes
        timestamp_str = self.recording_start_time.strftime('%Y%m%d_%H%M%S')

        signal_streams = [
            (device, stream)
            for device in devices
            for stream in device.get_streams().values()
            if not stream.is_marker_stream
        ]
        # Marker streams have no file of their own: their markers go with the session's markers.
        marker_streams = [
            (device, stream)
            for device in devices
            for stream in device.get_streams().values()
            if stream.is_marker_stream
        ]
        # Files of each device's last calibration (its report's "files"), saved with the recording.
        calibration_files = [
            (device, name, content)
            for device in devices
            for name, content in self._calibration_files(device).items()
        ]
        writer = make_writer(self.output_format, self.output_dir, f"recording_{timestamp_str}", snirf=self.snirf)
        files = writer.plan(signal_streams, marker_streams, calibration_files)
        # A session started in the same second reuses the timestamp, and two streams may map to
        # one file: refuse to start rather than overwrite a recording or mix two streams.
        problem = self._output_files_problem(files.paths)
        if problem:
            logger.error(problem)
            return False

        logger.info(
            "Starting recording at %s",
            self.recording_start_time.strftime('%Y-%m-%d %H:%M:%S'),
        )

        # Mark recording active before launching threads so each recording
        # thread's `while self.recording` loop does not exit immediately.
        with self._state_lock:
            self.recording = True

        try:
            per_device: dict[str, dict[str, str]] = {device.device_name: {} for device in devices}
            for (device_name, stream_name), file_name in files.stream_files.items():
                per_device[device_name][stream_name] = file_name
            self._manifest = session_manifest.new_manifest(
                self.recording_start_time,
                [(device, per_device[device.device_name]) for device in devices],
                files.markers_file,
                session_info,
                files.calibration_files,
                output_format=self.output_format,
            )
            # Every file now (the manifest too, so it exists even if the app crashes).
            writer.open(files, signal_streams, calibration_files, self._manifest)
            self._writer = writer

            for device, stream in signal_streams + marker_streams:
                key = (device.device_name, stream.name)
                self._stream_stats[key] = {
                    "rows_written": 0, "first_timestamp": None, "last_timestamp": None,
                }
                marker = stream.is_marker_stream
                thread = threading.Thread(
                    target=self._record_markers if marker else self._record_stream,
                    args=(device, stream),
                    daemon=True,
                    name=f"{'Markers' if marker else 'Rec'}-{device.device_name}/{stream.name}",
                )
                self.recording_threads[key] = thread
                thread.start()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            logger.error("Cannot create the recording files in %s: %s", self.output_dir, exc)
            self._abort_start(writer)
            return False

        logger.info(
            "Recording started for %d streams (%d marker streams) across %d devices",
            len(signal_streams) + len(marker_streams),
            len(marker_streams),
            len(devices),
        )

        return True

    def _abort_start(self, writer: SessionWriter) -> None:
        """Undo a partly done start: stop its threads, close and remove its files."""
        with self._state_lock:
            self.recording = False
        for thread in self.recording_threads.values():
            thread.join(timeout=2.0)
        with self._markers_lock:
            self._writer = None
        writer.abort()
        self.recording_threads.clear()
        self._stream_stats.clear()
        self._manifest = None

    @staticmethod
    def _calibration_files(device) -> dict[str, bytes]:
        """The files of a device's last calibration (its report's ``files``): name -> bytes."""
        try:
            report = device.get_calibration_report()
        except Exception:
            logger.exception("[%s] get_calibration_report failed", device.device_name)
            return {}
        files = report.get("files") if isinstance(report, dict) else None
        if not isinstance(files, dict):
            return {}
        result = {}
        for name, content in files.items():
            if isinstance(content, str):
                content = content.encode("utf-8")
            problem = name_problem(name) if isinstance(name, str) else "must be text"
            if problem or not isinstance(content, (bytes, bytearray)):
                logger.warning("[%s] Calibration file %r not saved: its name %s or its content is not "
                               "bytes or text", device.device_name, name, problem or "is fine")
                continue
            result[name] = bytes(content)
        return result

    @staticmethod
    def _output_files_problem(filenames: list[Path]) -> Optional[str]:
        """Return why these session files can't be created, or None if they can."""
        seen: set[str] = set()
        for filename in filenames:
            # Windows file names are case-insensitive.
            key = filename.name.casefold()
            if key in seen:
                return (
                    f"Two streams would be recorded into the same file {filename.name}. "
                    "Rename a device or stream."
                )
            seen.add(key)
            if filename.exists():
                return f"Recording file already exists, not overwriting it: {filename}"
        return None

    def stop_recording(self) -> bool:
        """Stop recording from all devices.

        Returns:
            bool: True if stopped successfully, False otherwise
        """
        if not self.recording:
            logger.warning("Not currently recording")
            return False

        logger.info("Stopping recording...")
        with self._state_lock:
            self.recording = False
            self.paused = False
        if self._paused_since is not None:
            self._paused_total_s += time.monotonic() - self._paused_since
            self._paused_since = None

        # Wait for all recording threads to finish (marker threads write their last markers)
        for thread in self.recording_threads.values():
            thread.join(timeout=2.0)

        # Calculate duration
        if self.recording_start_time:
            duration = datetime.now() - self.recording_start_time
            logger.info(
                "Total recording duration: %.2f seconds", duration.total_seconds()
            )

        with self._markers_lock:
            writer, self._writer = self._writer, None
        if writer is not None:
            try:
                writer.finish(self._completed_manifest())
                if writer.needs_completion():
                    self._finished_writer = writer
            except Exception:
                logger.exception("Could not complete the recording files")

        # Clear state
        self.recording_threads.clear()
        self._stream_stats.clear()

        logger.info("Recording stopped.")
        return True

    def output_needs_completion(self) -> bool:
        """Whether the stopped session's files have work left (e.g. building the HDF5 file)."""
        return self._finished_writer is not None

    def complete_output(self, progress: Optional[Callable[[float], None]] = None) -> bool:
        """After Stop: finish the session's files (the HDF5 output builds its file from the XDF).

        Slow (reads and writes the whole session): call it off the event loop. Returns False
        (and logs why) if that failed; the recorded data is kept as it is then (the XDF file).
        """
        writer, self._finished_writer = self._finished_writer, None
        if writer is None:
            return True
        try:
            writer.complete(progress)
        except Exception as error:
            logger.error("%s The recording is kept as %s.", error, getattr(writer, "path", "is"))
            return False
        return True

    def _completed_manifest(self) -> Optional[dict]:
        """The session manifest with the stop time, durations and rows written."""
        manifest = self._manifest
        self._manifest = None
        if manifest is None:
            return None
        stopped_at = datetime.now()
        manifest["stopped_at"] = stopped_at.astimezone().isoformat(timespec="milliseconds")
        manifest["duration_s"] = round(time.monotonic() - self._started_monotonic, 3)
        manifest["paused_s"] = round(self._paused_total_s, 3)
        manifest["clock"]["at_stop"] = session_manifest.clock_reading()
        for device in manifest["devices"]:
            for stream in device["streams"]:
                stats = self._stream_stats.get((device["name"], stream["name"]), {})
                stream.update(session_manifest.plain(stats))
        return manifest

    def pause_recording(self) -> bool:
        """Pause writing samples to the output files.

        Device data acquisition keeps running; only file persistence pauses.

        Returns:
            bool: True if state changed to paused, False otherwise
        """
        with self._state_lock:
            if not self.recording:
                logger.warning("Cannot pause: recording is not active")
                return False
            if self.paused:
                logger.warning("Recording already paused")
                return True
            self.paused = True
        self._paused_since = time.monotonic()
        self.append_event("pause")

        logger.info("Recording paused")
        return True

    def resume_recording(self) -> bool:
        """Resume writing samples to the output files.

        Returns:
            bool: True if state changed to running, False otherwise
        """
        with self._state_lock:
            if not self.recording:
                logger.warning("Cannot resume: recording is not active")
                return False
            if not self.paused:
                logger.warning("Recording is not paused")
                return True
            self.paused = False
        if self._paused_since is not None:
            self._paused_total_s += time.monotonic() - self._paused_since
            self._paused_since = None
        self.append_event("resume")

        logger.info("Recording resumed")
        return True

    def is_recording(self) -> bool:
        """Check if currently recording.

        Returns:
            bool: True if recording, False otherwise
        """
        with self._state_lock:
            return self.recording

    def is_paused(self) -> bool:
        """Check if currently paused.

        Returns:
            bool: True if recording writes are paused
        """
        with self._state_lock:
            return self.paused

    def get_recording_duration(self) -> float:
        """Get current recording duration.

        Returns:
            float: Duration in seconds, or 0 if not recording
        """
        if self.recording and self.recording_start_time:
            return (datetime.now() - self.recording_start_time).total_seconds()
        return 0.0

    def append_marker(self, timestamp: float, marker_type: str, number: int, name: str) -> None:
        """Record a marker (or note, or event) with the session's markers. Thread-safe."""
        with self._markers_lock:
            if self._writer is not None:
                try:
                    self._writer.write_event(timestamp, marker_type, number, name)
                except Exception:
                    logger.exception("Could not write the marker %s %s", marker_type, number)

    def append_event(self, event_type: str, name: str = "", number: int = 0) -> None:
        """Append an automatic event (pause, stall, reconnect, ...) to the markers CSV.

        Stamped now on the shared clock, like markers and samples. Thread-safe;
        ignored when no recording is active.
        """
        self.append_marker(shared_clock.now(), event_type, number, name)

    def _record_stream(self, device: BaseDevice, stream: DeviceStream) -> None:
        """Record data from a single device stream (runs in separate thread).

        Args:
            device: Device instance owning the stream
            stream: The stream to record from
        """
        key = (device.device_name, stream.name)
        label = f"{device.device_name}/{stream.name}"

        logger.info("Started recording thread for %s", label)

        # Buffer for batch writing
        write_buffer = []
        preview_buffer = []
        last_preview_emit = time.monotonic()
        last_write = time.monotonic()

        while self.recording:
            try:
                # Device reconnect paths may swap queue instances; always read current queue.
                data_queue = stream.get_data_queue()

                # Wait for data (no polling), then take everything already queued.
                try:
                    items = [data_queue.get(timeout=0.1)]
                except queue_mod.Empty:
                    items = []
                while items and len(items) < self.max_items_per_batch:
                    try:
                        items.append(data_queue.get_nowait())
                    except queue_mod.Empty:
                        break

                if items:
                    rows = self._rows(items)
                    # Preview regardless of paused write state.
                    preview_buffer.extend(rows)
                    # During pause, keep acquisition alive but skip file persistence
                    if not self.is_paused():
                        write_buffer.extend(rows)

                # Write when the buffer is full or old (rows from before a
                # pause too).
                if write_buffer and (
                    len(write_buffer) >= self.buffer_size
                    or time.monotonic() - last_write >= self.flush_interval_s
                ):
                    self._write_rows(key, write_buffer)
                    write_buffer = []
                    last_write = time.monotonic()

                # Flush previews on size or age so slow streams update promptly.
                if preview_buffer and (
                    len(preview_buffer) >= self.preview_batch_size
                    or time.monotonic() - last_preview_emit >= self.preview_max_interval_s
                ):
                    self._emit_preview_batch(device.device_name, stream.name, preview_buffer)
                    preview_buffer = []
                    last_preview_emit = time.monotonic()

            except Exception:
                logger.exception("Error recording from %s", label)
                break

        # Write any remaining buffered data if not paused
        if write_buffer and not self.is_paused():
            self._write_rows(key, write_buffer)

        if preview_buffer:
            self._emit_preview_batch(device.device_name, stream.name, preview_buffer)

        logger.info("Stopped recording thread for %s", label)

    def _record_markers(self, device: BaseDevice, stream: DeviceStream) -> None:
        """Write a marker stream's markers to the markers CSV (runs in a separate thread).

        Markers are kept during a pause, like the GUI's markers; the ones still
        queued when recording stops are written too.
        """
        key = (device.device_name, stream.name)
        label = f"{device.device_name}/{stream.name}"
        logger.info("Started marker thread for %s", label)

        def take_all(first=None) -> list:
            items = [] if first is None else [first]
            while len(items) < self.max_items_per_batch:
                try:
                    items.append(stream.get_data_queue().get_nowait())
                except queue_mod.Empty:
                    break
            return items

        while self.recording:
            try:
                first = stream.get_data_queue().get(timeout=0.1)
            except queue_mod.Empty:
                continue
            try:
                self._write_device_markers(key, take_all(first))
            except Exception:
                logger.exception("Error recording markers from %s", label)
        try:
            while True:
                rest = take_all()
                if not rest:
                    break
                self._write_device_markers(key, rest)
        except Exception:
            logger.exception("Error recording markers from %s", label)
        logger.info("Stopped marker thread for %s", label)

    def _write_device_markers(self, key: tuple[str, str], items: list) -> None:
        for row in self._rows(items):
            if len(row) < 2:
                continue
            timestamp, number = row[0], int(round(row[1]))
            name = self._marker_names.get(number, str(number))
            self.append_marker(timestamp, DEVICE_MARKER, number, name)
            stats = self._stream_stats.get(key)
            if stats is not None:
                stats["rows_written"] += 1
                if stats["first_timestamp"] is None:
                    stats["first_timestamp"] = timestamp
                stats["last_timestamp"] = timestamp
            if self._marker_callback is not None:
                try:
                    self._marker_callback(key[0], key[1], timestamp, number, name)
                except Exception:
                    logger.exception("Marker callback failed for %s/%s", *key)

    @staticmethod
    def _rows(items) -> list[list]:
        """``[timestamp, *values]`` rows of queue items (single samples and blocks)."""
        rows: list[list] = []
        for item in items:
            if isinstance(item, SampleBlock):
                rows.extend(item.rows())
            else:
                rows.append([item["timestamp"], *item["data"]])
        return rows

    def _write_rows(self, key: tuple[str, str], rows: list[list]) -> None:
        """Write a stream's rows and count them for the manifest."""
        writer = self._writer
        if writer is None:
            return
        try:
            writer.write_rows(key, rows)
        except Exception:
            logger.exception("Error writing to file")
            return
        stats = self._stream_stats.get(key)
        if stats is not None:
            stats["rows_written"] += len(rows)
            if stats["first_timestamp"] is None:
                stats["first_timestamp"] = rows[0][0]
            stats["last_timestamp"] = rows[-1][0]

    @staticmethod
    def _preview_block(rows: list[list]):
        """The rows as one (n, 1 + channels) float array, or as they are if ragged."""
        try:
            block = np.asarray(rows, dtype=np.float64)
        except (ValueError, TypeError):
            return rows
        return block if block.ndim == 2 else rows

    def _emit_preview_batch(self, device_name: str, stream_name: str, rows: list[list[float]]) -> None:
        """Send preview sample rows to optional callback.

        Args:
            device_name: Device name that produced these rows
            stream_name: Stream name that produced these rows
            rows: [timestamp, *signal_values] rows
        """
        if not self._preview_callback or not rows:
            return

        try:
            self._preview_callback(device_name, stream_name, self._preview_block(rows))
        except Exception:
            logger.exception(
                "Preview callback failed for %s/%s", device_name, stream_name
            )
