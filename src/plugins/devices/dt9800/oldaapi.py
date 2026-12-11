"""ctypes bindings for the Data Translation Open Layers DataAcq API.

Wraps the subset of ``oldaapi64.dll`` / ``olmem64.dll`` (installed system-wide
by the DataAcq SDK) needed for continuous analog input on DT9800-series USB
modules. Constants and prototypes mirror ``OLDAAPI.H`` / ``OLDADEFS.H`` /
``Olmem.h`` from ``C:\\Program Files (x86)\\Data Translation\\Win32\\SDK``.

The DLLs are loaded lazily via :func:`get_api` so that importing the plugin
(e.g. for GUI plugin discovery) works on machines without the SDK runtime.
"""

import ctypes
import sys
from ctypes import wintypes

# ---------------------------------------------------------------------------
#  Constants (OLDADEFS.H)
# ---------------------------------------------------------------------------

OLSUCCESS = 0

# Subsystem types (olss_tag enum)
OLSS_AD = 0

# Subsystem capabilities (olssc_tag enum, implicit values)
OLSSC_MAXSECHANS = 0
OLSSC_MAXDICHANS = 1
OLSSC_NUMGAINS = 4

# Device capabilities (oldc_tag enum)
OLDC_ADELEMENTS = 0

# Channel type
OL_CHNT_SINGLEENDED = 100
OL_CHNT_DIFFERENTIAL = 101

# Encoding
OL_ENC_BINARY = 200
OL_ENC_2SCOMP = 201

# Trigger / clock
OL_TRG_SOFT = 300
OL_CLK_INTERNAL = 400

# Data flow
OL_DF_CONTINUOUS = 800

# Wrap modes
OL_WRP_NONE = 1000

# Buffer queues (olDaGetQueueSize)
OL_QUE_READY = 1100
OL_QUE_DONE = 1101
OL_QUE_INPROCESS = 1102

# Windows global-memory flags for olDmAllocBuffer (GMEM_MOVEABLE | GMEM_ZEROINIT)
GHND = 0x0042

# Opaque Open Layers handles
HDEV = ctypes.c_void_p
HDASS = ctypes.c_void_p
HBUF = ctypes.c_void_p

# BOOL CALLBACK (PTSTR pszBrdName, PTSTR pszEntry, LPARAM lParam) — ANSI build
DABRDPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, ctypes.c_char_p, ctypes.c_char_p, wintypes.LPARAM
)


class OpenLayersError(RuntimeError):
    """An Open Layers call returned a nonzero ECODE."""

    def __init__(self, function: str, code: int, message: str):
        super().__init__(f"{function} failed with ECODE {code}: {message}")
        self.function = function
        self.code = code
        self.message = message


class _OpenLayersApi:
    """Loaded DLLs plus bound function prototypes and pythonic helpers."""

    def __init__(self) -> None:
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            da_name, mem_name = "oldaapi64.dll", "olmem64.dll"
        else:
            da_name, mem_name = "oldaapi32.dll", "olmem32.dll"

        try:
            self._da = ctypes.WinDLL(da_name)
            self._mem = ctypes.WinDLL(mem_name)
        except OSError as exc:
            raise OSError(
                f"Could not load Open Layers runtime ({da_name}/{mem_name}). "
                "Install the Data Translation DataAcq SDK / device drivers."
            ) from exc

        # olDaGetErrorString returns LPSTR and must not go through _check.
        self._da.olDaGetErrorString.restype = ctypes.c_char_p
        self._da.olDaGetErrorString.argtypes = [
            ctypes.c_ulong, ctypes.c_char_p, ctypes.c_uint,
        ]

        self._bind(self._da, "olDaInitialize", [ctypes.c_char_p, ctypes.POINTER(HDEV)])
        self._bind(self._da, "olDaTerminate", [HDEV])
        self._bind(self._da, "olDaEnumBoards", [DABRDPROC, wintypes.LPARAM])
        self._bind(self._da, "olDaGetDevCaps", [HDEV, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        self._bind(self._da, "olDaGetDASS", [HDEV, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(HDASS)])
        self._bind(self._da, "olDaReleaseDASS", [HDASS])
        self._bind(self._da, "olDaGetSSCaps", [HDASS, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        self._bind(self._da, "olDaGetResolution", [HDASS, ctypes.POINTER(ctypes.c_uint)])
        self._bind(self._da, "olDaGetEncoding", [HDASS, ctypes.POINTER(ctypes.c_uint)])
        self._bind(self._da, "olDaGetRange", [HDASS, ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)])
        self._bind(self._da, "olDaSetChannelType", [HDASS, ctypes.c_uint])
        self._bind(self._da, "olDaSetDataFlow", [HDASS, ctypes.c_uint])
        self._bind(self._da, "olDaSetChannelListSize", [HDASS, ctypes.c_uint])
        self._bind(self._da, "olDaSetChannelListEntry", [HDASS, ctypes.c_uint, ctypes.c_uint])
        self._bind(self._da, "olDaSetGainListEntry", [HDASS, ctypes.c_uint, ctypes.c_double])
        self._bind(self._da, "olDaSetTrigger", [HDASS, ctypes.c_uint])
        self._bind(self._da, "olDaSetClockSource", [HDASS, ctypes.c_uint])
        self._bind(self._da, "olDaSetClockFrequency", [HDASS, ctypes.c_double])
        self._bind(self._da, "olDaGetClockFrequency", [HDASS, ctypes.POINTER(ctypes.c_double)])
        self._bind(self._da, "olDaSetWrapMode", [HDASS, ctypes.c_uint])
        self._bind(self._da, "olDaConfig", [HDASS])
        self._bind(self._da, "olDaStart", [HDASS])
        self._bind(self._da, "olDaAbort", [HDASS])
        self._bind(self._da, "olDaFlushBuffers", [HDASS])
        self._bind(self._da, "olDaPutBuffer", [HDASS, HBUF])
        self._bind(self._da, "olDaGetBuffer", [HDASS, ctypes.POINTER(HBUF)])
        self._bind(self._da, "olDaGetQueueSize", [HDASS, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)])

        self._bind(self._mem, "olDmAllocBuffer", [ctypes.c_uint, wintypes.DWORD, ctypes.POINTER(HBUF)])
        self._bind(self._mem, "olDmFreeBuffer", [HBUF])
        self._bind(self._mem, "olDmGetValidSamples", [HBUF, ctypes.POINTER(wintypes.DWORD)])
        self._bind(self._mem, "olDmCopyFromBuffer", [HBUF, ctypes.c_void_p, ctypes.c_ulong])

    def _bind(self, dll: ctypes.WinDLL, name: str, argtypes: list) -> None:
        fn = getattr(dll, name)
        fn.restype = ctypes.c_ulong
        fn.argtypes = argtypes
        fn.errcheck = self._make_errcheck(name)
        setattr(self, name, fn)

    def _make_errcheck(self, name: str):
        def _errcheck(result, func, args):
            if result != OLSUCCESS:
                raise OpenLayersError(name, result, self.get_error_string(result))
            return args

        return _errcheck

    # ------------------------------------------------------------------
    #  Pythonic helpers
    # ------------------------------------------------------------------

    def get_error_string(self, code: int) -> str:
        buf = ctypes.create_string_buffer(256)
        self._da.olDaGetErrorString(code, buf, len(buf))
        return buf.value.decode("mbcs", errors="replace")

    def enum_board_names(self) -> list[str]:
        """Return the names of all registered Open Layers boards."""
        names: list[str] = []

        @DABRDPROC
        def _collect(board_name, driver_name, lparam):
            if board_name:
                names.append(board_name.decode("mbcs", errors="replace"))
            return True  # keep enumerating

        self.olDaEnumBoards(_collect, 0)
        return names

    def initialize(self, board_name: str) -> HDEV:
        hdev = HDEV()
        self.olDaInitialize(board_name.encode("mbcs"), ctypes.byref(hdev))
        return hdev

    def get_dev_caps(self, hdev: HDEV, cap: int) -> int:
        value = ctypes.c_uint()
        self.olDaGetDevCaps(hdev, cap, ctypes.byref(value))
        return value.value

    def get_ad_subsystem(self, hdev: HDEV, element: int = 0) -> HDASS:
        hdass = HDASS()
        self.olDaGetDASS(hdev, OLSS_AD, element, ctypes.byref(hdass))
        return hdass

    def get_ss_caps(self, hdass: HDASS, cap: int) -> int:
        value = ctypes.c_uint()
        self.olDaGetSSCaps(hdass, cap, ctypes.byref(value))
        return value.value

    def get_resolution(self, hdass: HDASS) -> int:
        bits = ctypes.c_uint()
        self.olDaGetResolution(hdass, ctypes.byref(bits))
        return bits.value

    def get_encoding(self, hdass: HDASS) -> int:
        enc = ctypes.c_uint()
        self.olDaGetEncoding(hdass, ctypes.byref(enc))
        return enc.value

    def get_range(self, hdass: HDASS) -> tuple[float, float]:
        """Return the subsystem voltage range as ``(min_volts, max_volts)``."""
        vmax = ctypes.c_double()
        vmin = ctypes.c_double()
        self.olDaGetRange(hdass, ctypes.byref(vmax), ctypes.byref(vmin))
        return vmin.value, vmax.value

    def get_clock_frequency(self, hdass: HDASS) -> float:
        freq = ctypes.c_double()
        self.olDaGetClockFrequency(hdass, ctypes.byref(freq))
        return freq.value

    def alloc_buffer(self, samples: int) -> HBUF:
        """Allocate an Open Layers buffer of ``samples`` 2-byte samples."""
        hbuf = HBUF()
        self.olDmAllocBuffer(GHND, samples, ctypes.byref(hbuf))
        return hbuf

    def try_get_buffer(self, hdass: HDASS):
        """Pop a buffer from the done queue; None when the queue is empty."""
        hbuf = HBUF()
        self.olDaGetBuffer(hdass, ctypes.byref(hbuf))
        return hbuf if hbuf.value else None

    def get_valid_samples(self, hbuf: HBUF) -> int:
        count = wintypes.DWORD()
        self.olDmGetValidSamples(hbuf, ctypes.byref(count))
        return count.value

    def get_queue_size(self, hdass: HDASS, queue: int) -> int:
        size = ctypes.c_uint()
        self.olDaGetQueueSize(hdass, queue, ctypes.byref(size))
        return size.value


_api: _OpenLayersApi | None = None


def get_api() -> _OpenLayersApi:
    """Return the process-wide Open Layers binding, loading DLLs on first use."""
    global _api
    if _api is None:
        _api = _OpenLayersApi()
    return _api
