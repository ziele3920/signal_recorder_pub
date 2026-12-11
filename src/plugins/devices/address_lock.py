"""Claims a device by its address across device worker processes."""

import os
import re
import tempfile

try:
    import msvcrt
except ImportError:  # pragma: no cover - not Windows
    msvcrt = None
    import fcntl


class AddressLock:
    """An OS lock on a per-address file in the temp folder: "this device is in use".

    Every device runs in its own worker process, so the claim can't live in
    process memory. The OS releases the lock when the process exits, so a
    crashed worker never leaves a device claimed.
    """

    def __init__(self, kind: str, address: str):
        safe_address = re.sub(r"[^0-9A-Za-z]", "_", address)
        self.path = os.path.join(tempfile.gettempdir(), f"signal_recorder_{kind}_{safe_address}.lock")
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Claim the device; False if another process holds it."""
        if self._fd is not None:
            return True
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        try:
            if msvcrt is not None:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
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
