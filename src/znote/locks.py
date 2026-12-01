"""An exclusive lock on an open file, on Linux, macOS and Windows.

Linux and macOS use flock. Windows has no flock, so msvcrt.locking locks the first byte. Either
way the lock goes away when the file is closed or the program ends.
"""

from __future__ import annotations

import os
from typing import IO

if os.name == "nt":
    import msvcrt

    def lock(handle: IO[str], wait: bool) -> None:
        """Lock the file. Without `wait`, raise OSError at once when another program holds it."""
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)  # LK_LOCK tries for about ten seconds

else:
    import fcntl

    def lock(handle: IO[str], wait: bool) -> None:
        """Lock the file. Without `wait`, raise OSError at once when another program holds it."""
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
