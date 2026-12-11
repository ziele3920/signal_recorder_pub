import logging
import threading
from queue import Queue
from typing import Optional, List

import pylsl

logger = logging.getLogger(__name__)

from .models import Channel, SessionDetails
from ..timebase import TimebaseReconstructor


class LslReader:
    """Single-stream LSL reader that manages connection to one LSL stream.
    
    This class handles:
    - Stream discovery and connection
    - Session and channel metadata extraction
    - Continuous data acquisition in a background thread
    - Data buffering in a queue for external consumers
    """
    
    def __init__(
        self,
        stream_name: str,
        sample_callback=None,
        read_raw_signals: bool = True,
        read_haemo_signals: bool = True,
    ):
        """Initialize LSL reader for a specific stream.
        
        Args:
            stream_name: Name of the LSL stream to connect to
            sample_callback: Optional callback function called when sample is received
            read_raw_signals: Include nirs_raw channels when True
            read_haemo_signals: Include nirs_hbo/nirs_hbr channels when True
        """
        if not isinstance(read_raw_signals, bool) or not isinstance(read_haemo_signals, bool):
            raise TypeError("read_raw_signals and read_haemo_signals must be booleans")
        if not (read_raw_signals or read_haemo_signals):
            raise ValueError("At least one of read_raw_signals/read_haemo_signals must be True")

        self.stream_name = stream_name
        self.stream_info = None
        self.inlet = None
        self.data_queue = Queue()
        self.session_details: Optional[SessionDetails] = None
        self.running = False
        self._thread = None
        self.sample_callback = sample_callback
        self.read_raw_signals = read_raw_signals
        self.read_haemo_signals = read_haemo_signals
        self._selected_channel_indices: List[int] = []
        self._frame_channel_index: Optional[int] = None
        self._reconstructor_fs: float = 0.0
        self._reconstructor: Optional[TimebaseReconstructor] = None

    def discover(self) -> bool:
        """Discover the specified LSL stream.
        
        Returns:
            bool: True if stream was found, False otherwise
        """
        logger.info(f"Discovering LSL stream: {self.stream_name}...")
        all_streams = pylsl.resolve_streams(wait_time=5.0)
        
        for stream in all_streams:
            if stream.name() == self.stream_name:
                self.stream_info = stream
                logger.info(f"Found stream: {self.stream_name}")
                logger.info(f"  Sampling rate: {stream.nominal_srate()} Hz")
                logger.info(f"  Channel count: {stream.channel_count()}")
                return True
        
        logger.warning(f"Stream '{self.stream_name}' not found!")
        return False
    
    def connect(self) -> bool:
        """Connect to the LSL stream and extract session/channel metadata.
        
        Returns:
            bool: True if connection successful, False otherwise
        """
        if not self.stream_info:
            logger.info("Stream not discovered. Call discover() first.")
            return False
        
        try:
            # Clocksync keeps timestamps in the local_clock domain shared by the
            # other devices. Jitter/gap handling is done by the frame-counter
            # reconstruction in _pull_samples, not by LSL post-processing
            # (proc_dejitter would glue real gaps after connection interruptions).
            self.inlet = pylsl.StreamInlet(
                self.stream_info,
                processing_flags=pylsl.proc_clocksync,
            )

            # Read session details and channels from stream metadata
            inlet_info = self.inlet.info()
            self.session_details = self._read_session_details(inlet_info)
            self.session_details.channels = self._read_channels_details(inlet_info)
            self._selected_channel_indices = self._select_channel_indices(self.session_details.channels)

            self._frame_channel_index = next(
                (
                    idx
                    for idx, ch in enumerate(self.session_details.channels)
                    if ch.type == "nirs_frame"
                ),
                None,
            )
            fs = self.session_details.sampling_rate
            if fs <= 0:
                fs = self.stream_info.nominal_srate()
            self._reconstructor_fs = fs
            if self._frame_channel_index is None or fs <= 0:
                logger.warning(
                    f"Stream '{self.stream_name}' has no frame counter channel "
                    "or no valid sampling rate; using raw LSL timestamps."
                )

            logger.info(f"Connected to stream: {self.stream_name}")
            logger.info(f"  Session: {self.session_details}")
            logger.info(
                f"  Channels: {len(self._selected_channel_indices)} selected / "
                f"{len(self.session_details.channels)} total"
            )
            return True
            
        except Exception as e:
            logger.error(f"Error connecting to stream {self.stream_name}: {e}")
            return False
    
    def _read_session_details(self, info: pylsl.StreamInfo) -> SessionDetails:
        """Read session-level metadata from the LSL stream info.
        
        Args:
            info: LSL StreamInfo object (from inlet.info())
            
        Returns:
            SessionDetails: Populated session details
        """
        sd = SessionDetails()
        try:
            sd.source_id = info.source_id() or ""
            sd.type = info.type() or ""
            sd.session_id = info.session_id() or ""
            
            desc = info.desc()
            
            # Hardware details
            hardware = desc.child("hardware")
            sd.device_name = hardware.child_value("device") or ""
            sd.source_type = hardware.child_value("source_type") or ""
            sd.detector_type = hardware.child_value("detector_type") or ""
            sd.serial_number = hardware.child_value("serial_number") or ""
            
            # Montage details
            montage = desc.child("montage")
            sd.no_sources = self._parse_int(montage.child_value("nsources"))
            sd.no_detectors = self._parse_int(montage.child_value("ndetectors"))
            sd.no_steps_per_frame = self._parse_int(montage.child_value("steps_per_frame"))
            sd.sampling_rate = self._parse_float(montage.child_value("sampling_rate"))
            
            hyperscan_str = montage.child_value("hyperscan") or ""
            sd.hyperscan = hyperscan_str.lower() in ("true", "1", "yes")
            
        except Exception as e:
            logger.error(f"Error reading session details for {info.name()}: {e}")
        
        return sd
    
    def _read_channels_details(self, info: pylsl.StreamInfo) -> List[Channel]:
        """Read channel metadata from the LSL stream info.
        
        Follows the C# implementation: skips the first channel (frame counter)
        and reads channel_count - 1 channels.
        
        Args:
            info: LSL StreamInfo object (from inlet.info())
            
        Returns:
            list[Channel]: List of Channel objects
        """
        channels: List[Channel] = []
        
        try:
            desc = info.desc()
            channel_node = desc.child("channels").child("channel")
            channels_count = info.channel_count()
            
            for _ in range(channels_count):
                if channel_node.empty():
                    break
                    
                ch = Channel(
                    label=channel_node.child_value("label") or "",
                    type=channel_node.child_value("type") or "",
                    unit=channel_node.child_value("unit") or "",
                    subject=channel_node.child_value("subject") or "",
                    custom_name=channel_node.child_value("custom_name") or "",
                    distance=self._parse_float(channel_node.child_value("distance")),
                )
                
                wave_l = channel_node.child_value("wavelength")
                if wave_l and wave_l != "":
                    try:
                        ch.wavelength = int(float(wave_l))
                    except (ValueError, TypeError):
                        pass  # Keep wavelength as 0 if conversion fails
                
                channels.append(ch)
                channel_node = channel_node.next_sibling()
                
        except Exception as e:
            logger.error(f"Error reading channel details for {info.name()}: {e}")
        
        # Fallback: generate generic channels if none were found
        if not channels:
            channels = [Channel(label=f"ch_{i}") for i in range(info.channel_count())]
        
        return channels
    
    def start(self) -> bool:
        """Start pulling data from the stream in a background thread."""
        if not self.inlet:
            logger.warning("Not connected. Call connect() first.")
            return False
        
        if self.running:
            logger.warning("Already running.")
            return False

        # Drop samples buffered since connect() so the recording starts at "now",
        # aligned with the other devices, and re-anchor timestamp reconstruction.
        self._flush_backlog()
        if self._frame_channel_index is not None and self._reconstructor_fs > 0:
            # Spectrum's declared rate is unreliable, so refine it online.
            self._reconstructor = TimebaseReconstructor(
                self._reconstructor_fs, estimate_rate=True
            )
        else:
            self._reconstructor = None

        self.running = True
        self._thread = threading.Thread(target=self._pull_samples, daemon=True)
        self._thread.start()
        logger.info(f"Started data acquisition from {self.stream_name}")
        return True
    
    def stop(self) -> bool:
        """Stop pulling data from the stream."""
        if not self.running:
            return True
        
        logger.info(f"Stopping {self.stream_name}...")
        self.running = False
        
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        
        logger.info(f"Stopped {self.stream_name}")
        return True
    
    def _flush_backlog(self) -> None:
        """Discard samples buffered in the inlet before acquisition starts."""
        if not self.inlet:
            return
        try:
            if hasattr(self.inlet, "flush"):
                self.inlet.flush()
            else:
                while True:
                    chunk, _ = self.inlet.pull_chunk(timeout=0.0)
                    if not chunk:
                        break
        except Exception as e:
            logger.error(f"Error flushing backlog for {self.stream_name}: {e}")

    def get_data_queue(self) -> Queue:
        """Get the data queue for external consumers.
        
        Returns:
            Queue: Queue containing samples with timestamps
        """
        return self.data_queue
    
    def get_session_details(self) -> Optional[SessionDetails]:
        """Get the full session details including channels.
        
        Returns:
            SessionDetails or None if not connected
        """
        return self.session_details
    
    def get_device_info(self) -> dict:
        """Hardware facts the LSL stream announces (empty before ``connect``)."""
        return self.session_details.device_info() if self.session_details else {}

    def get_channel_info(self) -> tuple:
        """Get channel names and Channel objects.
        
        Channel names are derived from each Channel's label.
        
        Returns:
            tuple: (channel_names: list[str], channels: list[Channel])
        """
        if self.session_details and self.session_details.channels:
            channels = self._filtered_channels(self.session_details.channels)
            names = [self._channel_display_name(ch) for ch in channels]
            return names, channels
        return [], []
    
    @staticmethod
    def _channel_display_name(ch: 'Channel') -> str:
        """Derive a human-readable display name for a channel.
        
        - nirs_frame → "frame_counter"
        - nirs_raw   → "{custom_name} {wavelength}"
        - nirs_hbo   → "{custom_name} hbo"
        - nirs_hbr   → "{custom_name} hbr"
        - otherwise  → label
        """
        if ch.type == "nirs_frame":
            return "frame_counter"
        if ch.type == "nirs_raw" and ch.custom_name:
            return f"{ch.custom_name} {ch.wavelength}"
        if ch.type == "nirs_hbo" and ch.custom_name:
            return f"{ch.custom_name} hbo"
        if ch.type == "nirs_hbr" and ch.custom_name:
            return f"{ch.custom_name} hbr"
        return ch.label

    def _is_channel_enabled(self, channel: 'Channel') -> bool:
        """Return True when a channel type should be included in output."""
        if channel.type == "nirs_raw":
            return self.read_raw_signals
        if channel.type in ("nirs_hbo", "nirs_hbr"):
            return self.read_haemo_signals
        # Keep all non-raw/non-haemo channels (e.g. frame counter).
        return True

    def _select_channel_indices(self, channels: List['Channel']) -> List[int]:
        """Compute the channel indices to keep for output rows and metadata."""
        return [idx for idx, channel in enumerate(channels) if self._is_channel_enabled(channel)]

    def _filtered_channels(self, channels: List['Channel']) -> List['Channel']:
        """Return channel metadata filtered by selected indices."""
        return [channels[idx] for idx in self._selected_channel_indices if idx < len(channels)]
    
    def get_sampling_rate(self) -> float:
        """Get the nominal sampling rate of the stream.
        
        Returns:
            float: Sampling rate in Hz, or 0 if not connected
        """
        if self.session_details and self.session_details.sampling_rate > 0:
            return self.session_details.sampling_rate
        if self.stream_info:
            return self.stream_info.nominal_srate()
        return 0.0
    
    @staticmethod
    def _parse_int(value: str, default: int = 0) -> int:
        """Safely parse a string to int."""
        try:
            return int(value) if value else default
        except (ValueError, TypeError):
            return default
    
    @staticmethod
    def _parse_float(value: str, default: float = 0.0) -> float:
        """Safely parse a string to float."""
        try:
            return float(value) if value else default
        except (ValueError, TypeError):
            return default
    
    def _pull_samples(self) -> None:
        """Pull samples from the stream and add to queue (runs in background thread)."""
        while self.running:
            try:
                sample, timestamp = self.inlet.pull_sample(timeout=1.0)
                if sample:
                    if (
                        self._reconstructor is not None
                        and self._frame_channel_index < len(sample)
                    ):
                        timestamp = self._reconstructor.timestamp(
                            sample[self._frame_channel_index], timestamp
                        )

                    if self.session_details and self.session_details.channels:
                        filtered_sample = [
                            sample[idx]
                            for idx in self._selected_channel_indices
                            if idx < len(sample)
                        ]
                    else:
                        filtered_sample = sample

                    self.data_queue.put({
                        'timestamp': timestamp,
                        'data': filtered_sample
                    })
                    
                    # Notify callback about new sample
                    if self.sample_callback:
                        self.sample_callback()
                        
            except Exception as e:
                logger.error(f"Error pulling sample from {self.stream_name}: {e}")
                break
        
        logger.info(f"Stopped data acquisition from {self.stream_name}")
    
