import asyncio
import logging

from ..base_device import BaseDevice
from .lsl_reader import LslReader
from .settings import SIGNAL_FILTER_FIELDS, signal_filter_problems

logger = logging.getLogger(__name__)


class SpectrumC23Lsl(BaseDevice):
    """Device implementation for Spectrum C23 using LSL (cortivision_data stream).
    
    This device:
    - Connects to the 'cortivision_data' LSL stream
    - Manages data acquisition lifecycle
    - Exposes a data queue for the recording controller
    """
    
    LSL_STREAM_NAME = "cortivision_data"
    STREAM_NAME = "DATA"
    AVAILABLE_STREAMS = (STREAM_NAME,)
    DESCRIPTION = "Cortivision Spectrum C23 fNIRS headset, read from its LSL stream."
    ICON = "brain"

    def __init__(
        self,
        device_name: str = "Cortivision Spectrum C23",
        read_raw_signals: bool = True,
        read_haemo_signals: bool = True,
        streams=None,
    ):
        """Initialize SpectrumC23 LSL device.

        Args:
            device_name: Human-readable name for this device instance
            read_raw_signals: Include nirs_raw channels when True
            read_haemo_signals: Include nirs_hbo/nirs_hbr channels when True
            streams: Accepted for interface uniformity; this is a single-stream device.
        """
        if not isinstance(read_raw_signals, bool) or not isinstance(read_haemo_signals, bool):
            raise TypeError("read_raw_signals and read_haemo_signals must be booleans")
        if not (read_raw_signals or read_haemo_signals):
            raise ValueError("At least one of read_raw_signals/read_haemo_signals must be True")

        super().__init__(device_name, manufacturer="Cortivision", model="Spectrum C23")
        self.read_raw_signals = read_raw_signals
        self.read_haemo_signals = read_haemo_signals

        # Single data stream for this device.
        self.stream = self._add_stream(self.STREAM_NAME)

        # Pass callback to increment the stream's sample counter when data arrives.
        self.lsl_reader = LslReader(
            self.LSL_STREAM_NAME,
            sample_callback=self.stream.increment_sample_count,
            read_raw_signals=self.read_raw_signals,
            read_haemo_signals=self.read_haemo_signals,
        )

    @classmethod
    def config_schema(cls):
        return SIGNAL_FILTER_FIELDS

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        return super().validate_config(config) + signal_filter_problems(config)

    async def connect(self) -> bool:
        """Discover and connect to the cortivision_data LSL stream asynchronously.
        
        Returns:
            bool: True if connection successful, False otherwise
        """
        logger.info(f"[{self.device_name}] Connecting...")
        
        try:
            # Discover the stream
            discovered = await asyncio.to_thread(self.lsl_reader.discover)
            if not discovered:
                logger.error(f"[{self.device_name}] Failed to discover stream")
                return False
            
            # Connect to the stream
            connected = await asyncio.to_thread(self.lsl_reader.connect)
            if not connected:
                logger.error(f"[{self.device_name}] Failed to connect to stream")
                return False

            self._connected = True
            self._sync_stream_metadata()
            logger.info(f"[{self.device_name}] Connected successfully")
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Connection error: {e}")
            return False
    
    async def disconnect(self) -> bool:
        """Disconnect from the LSL stream asynchronously.
        
        Returns:
            bool: True if disconnection successful, False otherwise
        """
        logger.info(f"[{self.device_name}] Disconnecting...")
        
        try:
            # Stop measurement if running
            if self._is_reading:
                await self.stop_data_reading()
            
            self._connected = False
            logger.info(f"[{self.device_name}] Disconnected")
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Disconnection error: {e}")
            return False
    
    async def calibrate(self) -> bool:
        """Calibrate the device (not needed for LSL streams).
        
        Returns:
            bool: Always True as LSL devices don't require calibration
        """
        logger.info(f"[{self.device_name}] Calibration not required for LSL device")
        self._is_calibrated = True
        return True
    
    async def start_data_reading(self) -> bool:
        """Start or resume data acquisition from the LSL stream asynchronously.
        
        Returns:
            bool: True if started successfully, False otherwise
        """
        if not self._connected:
            logger.warning(f"[{self.device_name}] Not connected. Call connect() first.")
            return False
        
        if self._is_reading:
            logger.warning(f"[{self.device_name}] Already reading")
            return True
        
        logger.info(f"[{self.device_name}] Starting data reading...")
        
        try:
            # Run potentially blocking start operation in thread pool
            started = await asyncio.to_thread(self.lsl_reader.start)
            if started:
                self._is_reading = True
                # Point the stream at the LSL reader's queue and refresh metadata.
                self.stream.data_queue = self.lsl_reader.get_data_queue()
                self._sync_stream_metadata()
                logger.info(f"[{self.device_name}] Data reading started")
                return True
            
            logger.error(f"[{self.device_name}] Failed to start data reading")
            return False
        except Exception as e:
            logger.error(f"[{self.device_name}] Start reading error: {e}")
            return False
    
    async def stop_data_reading(self) -> bool:
        """Stop data acquisition from the LSL stream asynchronously.
        
        Returns:
            bool: True if stopped successfully, False otherwise
        """
        if not self._is_reading:
            logger.warning(f"[{self.device_name}] Not reading")
            return True
        
        logger.info(f"[{self.device_name}] Stopping reading...")
        
        try:
            # Run potentially blocking stop operation in thread pool
            await asyncio.to_thread(self.lsl_reader.stop)
            self._is_reading = False
            logger.info(f"[{self.device_name}] Reading stopped")
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Stop reading error: {e}")
            return False
    
    def _sync_stream_metadata(self) -> None:
        """Copy channel names and sampling rate from the LSL reader to the stream."""
        names, details = self.lsl_reader.get_channel_info()
        self.stream.set_signals_info(names, details)
        self.stream.set_sampling_rate(self.lsl_reader.get_sampling_rate())

    def get_device_info(self) -> dict:
        return {**super().get_device_info(), **self.lsl_reader.get_device_info()}

    def test_connection(self) -> bool:
        """Test if the device is currently connected.
        
        Returns:
            bool: True if connected, False otherwise
        """
        if not self._connected:
            return False
        
        if self.lsl_reader.stream_info is None:
            return False
        
        return True

    async def restore_connection(self) -> bool:
        """Restore the LSL stream by disconnecting and reconnecting."""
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
