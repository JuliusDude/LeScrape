"""Reserve the local eCourts request budget across V2 processes."""
import errno
import os
import tempfile
from pathlib import Path
from typing import BinaryIO


LOCK_PATH = Path(tempfile.gettempdir()) / "lescrape-ecourts-v2.lock"


class ScrapeInProgress(RuntimeError):
    def __init__(self):
        super().__init__("A LeScrape capture is already running on this computer. "
                         "Wait for it to finish before starting another.")


def reserve_scrape() -> BinaryIO:
    """Hold the returned file open through the run. The OS unlocks it on close or process exit."""
    handle = LOCK_PATH.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise ScrapeInProgress() from exc
        raise
    return handle
