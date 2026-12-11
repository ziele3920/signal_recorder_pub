"""Tie a device worker's process tree to the app's lifetime (Windows Job Object).

Each device worker is put in its own job, created with
``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``. The processes the worker starts (the
OpenMuse streamer, a vendor's service, …) belong to
the job too: normally they join it when they are created, and the ones that
break away at creation are added afterwards (``adopt_descendants``). Killing the
job ends the whole tree at once, and when the app exits, even by crashing,
Windows closes the job and ends the tree as well. So no helper process can
outlive its worker or keep a device (e.g. a Muse's Bluetooth link) busy.

Elsewhere than Windows ``ProcessJob.attach`` returns None and callers fall back
to terminating the worker process alone.
"""

import logging
import sys
import threading

import psutil

logger = logging.getLogger(__name__)

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    # A private kernel32 instance, so these prototypes don't affect other code.
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class _BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),  # ULONG_PTR
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
else:
    _kernel32 = None


class ProcessJob:
    """A job holding one process and everything it starts; see the module docstring."""

    def __init__(self, handle):
        self._handle = handle
        self._lock = threading.Lock()
        # (pid, creation time) of the descendants already offered to the job.
        self._seen: set[tuple[int, float]] = set()

    @classmethod
    def attach(cls, pid: int, label: str = "") -> "ProcessJob | None":
        """Put process ``pid`` in a new kill-on-close job.

        Call it before the process starts any children: only processes created
        after this point join the job. (A venv's ``Scripts\\python.exe`` is a
        launcher that starts the real interpreter as a child at once; device
        workers are fine because multiprocessing starts the real interpreter
        directly.) Returns None where jobs are not available (not Windows) or
        if this fails (logged as a warning).
        """
        if _kernel32 is None:
            return None
        what = label or f"process {pid}"
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            logger.warning("Could not create a job for %s (error %d)", what, ctypes.get_last_error())
            return None

        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        process = None
        try:
            if not _kernel32.SetInformationJobObject(
                job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
            ):
                raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
            process = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
            if not process:
                raise OSError(ctypes.get_last_error(), "OpenProcess failed")
            if not _kernel32.AssignProcessToJobObject(job, process):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        except OSError as exc:
            logger.warning(
                "Could not tie %s to a job (%s); processes it starts may outlive it", what, exc
            )
            _kernel32.CloseHandle(job)
            return None
        finally:
            if process:
                _kernel32.CloseHandle(process)
        return cls(job)

    def adopt_descendants(self, root_pid: int) -> None:
        """Add every current descendant of ``root_pid`` to the job.

        Processes started after ``attach`` normally join the job by themselves,
        but some break away when they are created: from a Microsoft Store
        Python, an executable outside its package (e.g. a venv's ``Scripts\\python.exe``)
        starts outside the job. Adding them afterwards closes the
        gap. A descendant that can't be added (e.g. one a launcher already holds
        in its own kill-on-close job) ends together with the process holding it.
        """
        with self._lock:
            if not self._handle:
                return
            try:
                descendants = psutil.Process(root_pid).children(recursive=True)
            except psutil.Error:
                return
            for process in descendants:
                try:
                    key = (process.pid, process.create_time())
                except psutil.Error:
                    continue
                if key in self._seen:
                    continue
                self._seen.add(key)  # offer each process once
                handle = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, process.pid)
                if not handle:
                    continue
                try:
                    if not _kernel32.AssignProcessToJobObject(self._handle, handle):
                        logger.debug(
                            "Process %d stays outside the job (error %d)", process.pid, ctypes.get_last_error()
                        )
                finally:
                    _kernel32.CloseHandle(handle)

    def kill(self) -> None:
        """End every process in the job now and release it. Idempotent."""
        with self._lock:
            if not self._handle:
                return
            if not _kernel32.TerminateJobObject(self._handle, 1):
                logger.warning("TerminateJobObject failed (error %d)", ctypes.get_last_error())
            _kernel32.CloseHandle(self._handle)  # kill-on-close covers a failed terminate
            self._handle = None
