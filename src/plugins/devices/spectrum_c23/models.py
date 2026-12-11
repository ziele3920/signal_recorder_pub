from dataclasses import dataclass, field


@dataclass
class Channel:
    """Represents a single channel from an LSL NIRS stream.
    
    Attributes:
        label: Channel label from stream metadata
        type: Channel type (e.g., 'nirs_raw', 'nirs_hbo', 'nirs_hbr')
        unit: Measurement unit
        subject: Subject identifier
        custom_name: Custom channel name (e.g., 'S1-D1')
        distance: Source-detector distance
        wavelength: Light wavelength in nm (0/1 if not applicable)
    """
    label: str = ""
    type: str = ""
    unit: str = ""
    subject: str = ""
    custom_name: str = ""
    distance: float = 0.0
    wavelength: int = 0

    def __str__(self) -> str:
        return (
            f"Label: {self.label}, Type: {self.type}, Unit: {self.unit}, "
            f"Subject: {self.subject}, CustomName: {self.custom_name}, "
            f"Distance: {self.distance}, Wavelength: {self.wavelength}"
        )


@dataclass
class SessionDetails:
    """Holds session-level metadata extracted from an LSL NIRS stream.
    
    Attributes:
        source_id: Stream source identifier
        type: Stream type
        session_id: Session identifier
        device_name: Name of the hardware device
        source_type: Type of light source
        detector_type: Type of detector
        serial_number: Device serial number
        no_sources: Number of light sources
        no_detectors: Number of detectors
        no_steps_per_frame: Number of steps per frame
        sampling_rate: Sampling rate in Hz
        hyperscan: Whether hyperscan mode is enabled
        channels: List of Channel objects for this session
    """
    source_id: str = ""
    type: str = ""
    session_id: str = ""
    device_name: str = ""
    source_type: str = ""
    detector_type: str = ""
    serial_number: str = ""
    no_sources: int = 0
    no_detectors: int = 0
    no_steps_per_frame: int = 0
    sampling_rate: float = 0.0
    hyperscan: bool = False
    channels: list = field(default_factory=list)

    def device_info(self) -> dict:
        """Hardware facts for the session manifest (empty values left out)."""
        info = {
            "serial_number": self.serial_number,
            "hardware": self.device_name,
            "source_type": self.source_type,
            "detector_type": self.detector_type,
            "sources": self.no_sources,
            "detectors": self.no_detectors,
            "steps_per_frame": self.no_steps_per_frame,
            "hyperscan": self.hyperscan,
            "lsl_source_id": self.source_id,
            "lsl_session_id": self.session_id,
        }
        return {key: value for key, value in info.items() if value not in ("", None)}

    def __str__(self) -> str:
        return (
            f"SourceId: {self.source_id}, Type: {self.type}, "
            f"SessionID: {self.session_id}, DeviceName: {self.device_name}, "
            f"SourceType: {self.source_type}, DetectorType: {self.detector_type}, "
            f"SerialNumber: {self.serial_number}, NoSources: {self.no_sources}, "
            f"NoDetectors: {self.no_detectors}, NoStepsPerFrame: {self.no_steps_per_frame}, "
            f"SamplingRate: {self.sampling_rate}, Hyperscan: {self.hyperscan}"
        )
