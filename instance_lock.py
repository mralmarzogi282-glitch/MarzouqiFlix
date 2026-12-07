"""Cross-process singleton lock for the MarzouqiFlix server/desktop manager."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path

from runtime_paths import APP_HOME


class SingleInstanceLock:
    def __init__(self, name: str = "MarzouqiFlix.Server.Singleton", lock_path: str | os.PathLike | None = None):
        self.name = name
        self.lock_path = Path(lock_path) if lock_path else APP_HOME / "data" / "marzouqiflix-instance.lock"
        self._handle = None
        self._fd = None

    def acquire(self) -> bool:
        if self._handle is not None or self._fd is not None:
            return True
        if os.name == "nt":
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel.CreateMutexW.restype = wintypes.HANDLE
            ctypes.set_last_error(0)
            handle = kernel.CreateMutexW(None, False, f"Local\\{self.name}")
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                kernel.CloseHandle(handle)
                return False
            self._handle = handle
            return True
        import fcntl
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        if self._handle is not None:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CloseHandle(self._handle)
            self._handle = None
        if self._fd is not None:
            import fcntl
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_args):
        self.release()
