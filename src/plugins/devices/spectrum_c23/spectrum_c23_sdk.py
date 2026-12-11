"""
Spectrum C23 SDK device implementation using REST API.

This device uses the Cortivision SDK REST API for device control
and LSL for data streaming.
"""

import asyncio
import json
import logging
import requests
from pathlib import Path
from datetime import datetime
from ..base_device import BaseDevice
from ..config_schema import ConfigField
from .lsl_reader import LslReader
from .settings import (
    SIGNAL_FILTER_FIELDS,
    TEMPLATE_PATH,
    signal_filter_problems,
    template_problems,
)

logger = logging.getLogger(__name__)


class SpectrumC23Sdk(BaseDevice):
    """Device implementation for Spectrum C23 using SDK REST API.
    
    This device:
    - Connects to Spectrum C23 via SDK REST API
    - Requires calibration before data acquisition
    - Uses LSL for data streaming after calibration
    - Manages complete device lifecycle via API
    """
    
    LSL_STREAM_NAME = "cortivision_data"
    STREAM_NAME = "DATA"
    AVAILABLE_STREAMS = (STREAM_NAME,)
    DESCRIPTION = "Cortivision Spectrum C23 fNIRS headset, through the C23 REST SDK."
    ICON = "brain"
    requires_calibration = True

    def __init__(
        self,
        device_name: str = "Cortivision Spectrum C23 SDK",
        api_host: str = "localhost",
        api_port: int = 9600,
        template_path: str = None,
        calibration_timeout: int = 120,
        read_raw_signals: bool = True,
        read_haemo_signals: bool = True,
        streams=None,
    ):
        """Initialize SpectrumC23 SDK device.
        
        Args:
            device_name: Human-readable name for this device instance
            api_host: SDK API host address
            api_port: SDK API port number
            template_path: Path to calibration template JSON file
            calibration_timeout: Calibration timeout in seconds
            read_raw_signals: Include nirs_raw channels when True
            read_haemo_signals: Include nirs_hbo/nirs_hbr channels when True
        """
        if not isinstance(read_raw_signals, bool) or not isinstance(read_haemo_signals, bool):
            raise TypeError("read_raw_signals and read_haemo_signals must be booleans")
        if not (read_raw_signals or read_haemo_signals):
            raise ValueError("At least one of read_raw_signals/read_haemo_signals must be True")

        super().__init__(device_name, manufacturer="Cortivision", model="Spectrum C23")
        
        self.api_host = api_host
        self.api_port = api_port
        self.api_base_url = f"http://{api_host}:{api_port}/sdk/v1"
        self.template_path = template_path
        self.calibration_timeout = calibration_timeout
        self.read_raw_signals = read_raw_signals
        self.read_haemo_signals = read_haemo_signals
        
        self.device_serial = None
        self.lsl_reader = None

        # Single data stream for this device.
        self.stream = self._add_stream(self.STREAM_NAME)

    @classmethod
    def config_schema(cls):
        return (
            ConfigField("api_host", "localhost", help="SDK API host address"),
            ConfigField("api_port", 9600, help="SDK API port number"),
            ConfigField("template_path", TEMPLATE_PATH, help="Template JSON sent on connect and calibration"),
            ConfigField("calibration_timeout", 120, help="Calibration timeout in seconds"),
            *SIGNAL_FILTER_FIELDS,
        )

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        return (
            super().validate_config(config)
            + signal_filter_problems(config)
            + template_problems(config)
        )

    @classmethod
    def call_timeouts(cls, config: dict) -> dict[str, float]:
        timeouts = super().call_timeouts(config)
        calibration = config.get("calibration_timeout", 120)
        if isinstance(calibration, (int, float)):
            # the calibrate request, then start_measurement (30 s), plus slack
            timeouts["calibrate"] = max(timeouts["calibrate"], float(calibration) + 30.0 + 30.0)
        return timeouts

    async def connect(self) -> bool:
        """Connect to the Spectrum C23 device via SDK API.
        
        Returns:
            bool: True if connection successful, False otherwise
        """
        logger.info(f"[{self.device_name}] Connecting to SDK API at {self.api_base_url}...")
        
        try:
            # Step 1: Get available devices
            response = await asyncio.to_thread(
                requests.get,
                f"{self.api_base_url}/get_devices",
                timeout=10
            )
            
            if response.status_code != 200:
                logger.error(f"[{self.device_name}] Failed to get devices: HTTP {response.status_code}")
                return False
            
            devices = response.json()
            if not devices or len(devices) == 0:
                logger.warning(f"[{self.device_name}] No devices found")
                return False
            
            # Use first available device
            self.device_serial = devices[0].get('sn')
            logger.info(f"[{self.device_name}] Found device: {self.device_serial}")
            
            # Step 2: Load template (required for connect)
            if not self.template_path:
                logger.info(f"[{self.device_name}] No template path provided")
                return False

            template_file = Path(self.template_path)
            if not template_file.exists():
                logger.warning(f"[{self.device_name}] Template file not found: {self.template_path}")
                return False

            with open(template_file, 'r') as f:
                template_data = json.load(f)

            # Step 3: Connect to device
            response = await asyncio.to_thread(
                requests.post,
                f"{self.api_base_url}/connect",
                json={
                    "serial_numbers": [self.device_serial],
                    "template": template_data
                },
                timeout=30
            )

            # print response
            logger.info(f"#### [{self.device_name}] Connect response: {response.text}")
            
            if response.status_code != 200:
                logger.error(f"[{self.device_name}] Failed to connect: HTTP {response.status_code}")
                return False
            
            # print response
            logger.info(f"#### [{self.device_name}] Connect response: {response.text}")
            
            self._connected = True
            logger.info(f"[{self.device_name}] Connected successfully to {self.device_serial}")
            return True
            
        except requests.exceptions.RequestException as e:
            logger.error(f"[{self.device_name}] Connection error: {e}")
            return False
        except Exception as e:
            logger.error(f"[{self.device_name}] Unexpected error: {e}")
            return False
    
    async def disconnect(self) -> bool:
        """Disconnect from the Spectrum C23 device.
        
        Returns:
            bool: True if disconnection successful, False otherwise
        """
        logger.info(f"[{self.device_name}] Disconnecting...")
        
        try:
            # Stop reading if active
            if self._is_reading:
                await self.stop_data_reading()
            
            # Disconnect from device
            if self.device_serial:
                response = await asyncio.to_thread(
                    requests.post,
                    f"{self.api_base_url}/disconnect",
                    json={"serial_numbers": [self.device_serial]},
                    timeout=10
                )
                
                if response.status_code != 200:
                    logger.warning(f"[{self.device_name}] Warning: Disconnect returned HTTP {response.status_code}")

            # print response
            logger.info(f"#### [{self.device_name}] Disconnect response: {response.text}")
            
            self._connected = False
            self._is_calibrated = False
            logger.info(f"[{self.device_name}] Disconnected")
            return True
            
        except Exception as e:
            logger.error(f"[{self.device_name}] Disconnection error: {e}")
            self._connected = False
            return False
    
    async def calibrate(self) -> bool:
        """Calibrate the device using the provided template.
        
        Returns:
            bool: True if calibration successful, False otherwise
        """
        if not self._connected:
            logger.warning(f"[{self.device_name}] Not connected. Call connect() first.")
            return False
        
        if not self.template_path:
            logger.info(f"[{self.device_name}] No template path provided")
            return False
        
        logger.info(f"[{self.device_name}] Starting calibration...")
        
        try:
            # Load template file
            template_file = Path(self.template_path)
            if not template_file.exists():
                logger.warning(f"[{self.device_name}] Template file not found: {self.template_path}")
                return False
            
            with open(template_file, 'r') as f:
                template_data = json.load(f)
            
            logger.info(f"[{self.device_name}] Loaded template from {self.template_path}")
            
            # Call calibrate endpoint
            response = await asyncio.to_thread(
                requests.post,
                f"{self.api_base_url}/calibrate",
                json={
                    "serial_numbers": [self.device_serial],
                    "template": template_data
                },
                timeout=self.calibration_timeout
            )
            
            if response.status_code != 200:
                logger.error(f"[{self.device_name}] Calibration failed: HTTP {response.status_code}")
                return False
            
            logger.info(f"[{self.device_name}] Calibration successful")

            # print response
            logger.info(f"#### [{self.device_name}] Calibration response: {response.text}")
            
            # Start measurement after calibration
            logger.info(f"[{self.device_name}] Starting measurement...")
            response = await asyncio.to_thread(
                requests.post,
                f"{self.api_base_url}/start_measurement",
                json={"serial_numbers": [self.device_serial]},
                timeout=30
            )
            
            if response.status_code != 200:
                logger.error(f"[{self.device_name}] Failed to start measurement: HTTP {response.status_code}")
                return False
            
            # print response
            logger.info(f"#### [{self.device_name}] Start measurement response: {response.text}")
            
            self._is_calibrated = True
            logger.info(f"[{self.device_name}] Measurement started, device ready for data acquisition")
            return True
            
        except requests.exceptions.Timeout:
            logger.info(f"[{self.device_name}] Calibration timeout after {self.calibration_timeout}s")
            return False
        except requests.exceptions.RequestException as e:
            logger.error(f"[{self.device_name}] Calibration error: {e}")
            return False
        except json.JSONDecodeError as e:
            logger.warning(f"[{self.device_name}] Invalid template JSON: {e}")
            return False
        except Exception as e:
            logger.error(f"[{self.device_name}] Unexpected calibration error: {e}")
            return False
    
    async def start_data_reading(self) -> bool:
        """Start data acquisition from LSL stream.
        
        Returns:
            bool: True if started successfully, False otherwise
        """
        if not self._connected:
            logger.warning(f"[{self.device_name}] Not connected. Call connect() first.")
            return False
        
        if not self._is_calibrated:
            logger.info(f"[{self.device_name}] Not calibrated. Call calibrate() first.")
            return False
        
        if self._is_reading:
            logger.warning(f"[{self.device_name}] Already reading")
            return True
        
        logger.info(f"[{self.device_name}] Starting LSL data reading...")
        
        try:
            # Create LSL reader if not exists
            if not self.lsl_reader:
                self.lsl_reader = LslReader(
                    self.LSL_STREAM_NAME,
                    sample_callback=self.stream.increment_sample_count,
                    read_raw_signals=self.read_raw_signals,
                    read_haemo_signals=self.read_haemo_signals,
                )
            
            # Discover and connect to LSL stream
            discovered = await asyncio.to_thread(self.lsl_reader.discover)
            if not discovered:
                logger.error(f"[{self.device_name}] Failed to discover LSL stream")
                return False
            
            connected = await asyncio.to_thread(self.lsl_reader.connect)
            if not connected:
                logger.error(f"[{self.device_name}] Failed to connect to LSL stream")
                return False
            
            # Start reading from LSL stream
            started = await asyncio.to_thread(self.lsl_reader.start)
            if started:
                self._is_reading = True
                self.stream.data_queue = self.lsl_reader.get_data_queue()
                self._sync_stream_metadata()
                logger.info(f"[{self.device_name}] LSL data reading started")

                # Start device recording via SDK
                recording_output_path = str(f"sdk_test")

                response = await asyncio.to_thread(
                    requests.post,
                    f"{self.api_base_url}/start_record",
                    json={
                        "filename": recording_output_path,
                        "serial_numbers": [self.device_serial]
                    },
                    timeout=10
                )

                if response.status_code != 200:
                    logger.error(f"[{self.device_name}] Failed to start recording: HTTP {response.status_code}")
                    self._is_reading = False
                    return False

                logger.info(f"#### [{self.device_name}] Start record response: {response.text}")
                # print recording path
                logger.info(f"Recording output path: {recording_output_path}")
                return True
            
            logger.error(f"[{self.device_name}] Failed to start LSL reading")
            return False
            
        except Exception as e:
            logger.error(f"[{self.device_name}] Start reading error: {e}")
            return False
    
    async def stop_data_reading(self) -> bool:
        """Stop data acquisition.
        
        Returns:
            bool: True if stopped successfully, False otherwise
        """
        if not self._is_reading:
            logger.warning(f"[{self.device_name}] Not reading")
            return True
        
        logger.info(f"[{self.device_name}] Stopping data reading...")
        
        try:
            # Stop recording via API
            response = await asyncio.to_thread(
                requests.post,
                f"{self.api_base_url}/stop_record",
                json={"serial_numbers": [self.device_serial]},
                timeout=10
            )

            if response.status_code != 200:
                logger.warning(f"[{self.device_name}] Warning: Stop record returned HTTP {response.status_code}")

            # Stop LSL reading
            if self.lsl_reader:
                await asyncio.to_thread(self.lsl_reader.stop)
            
            # Stop measurement via API
            response = await asyncio.to_thread(
                requests.post,
                f"{self.api_base_url}/stop_measurement",
                json={"serial_numbers": [self.device_serial]},
                timeout=10
            )
            
            if response.status_code != 200:
                logger.warning(f"[{self.device_name}] Warning: Stop measurement returned HTTP {response.status_code}")
            
            self._is_reading = False
            logger.info(f"[{self.device_name}] Data reading stopped")
            return True
            
        except Exception as e:
            logger.error(f"[{self.device_name}] Stop reading error: {e}")
            self._is_reading = False
            return False
    
    def _sync_stream_metadata(self) -> None:
        """Copy channel names and sampling rate from the LSL reader to the stream."""
        if not self.lsl_reader:
            return
        names, details = self.lsl_reader.get_channel_info()
        self.stream.set_signals_info(names, details)
        self.stream.set_sampling_rate(self.lsl_reader.get_sampling_rate())

    def get_device_info(self) -> dict:
        info = super().get_device_info()
        if self.lsl_reader is not None:
            info.update(self.lsl_reader.get_device_info())
        if self.device_serial:
            info.setdefault("serial_number", self.device_serial)
        return info

    def test_connection(self) -> bool:
        """Test if the device is currently connected.
        
        Returns:
            bool: True if connected, False otherwise
        """
        if not self._connected or not self.device_serial:
            return False
        
        try:
            # Check API connectivity
            response = requests.get(f"{self.api_base_url}/info", timeout=5)
            return response.status_code == 200
        except:
            return False

    async def restore_connection(self) -> bool:
        """Restore procedure placeholder for Spectrum C23 SDK."""
        return False
