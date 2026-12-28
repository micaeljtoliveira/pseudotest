"""Files that an input finds in the working directory, and which are only its outputs if it changes them."""

import time
from pathlib import Path

_SECOND = 1_000_000_000
# Time during which two changes of a file can have the same date, in nanoseconds: Linux updates its clock at least every
# 10 ms, but some file systems only store seconds
_CLOCK_RESOLUTION = _SECOND // 100


class LeftFiles:
    """The files found in a working directory before an input runs.

    A path is *in* it if it is still the same file as then, i.e. the input did not write it. A file is known by its
    inode and by the date of the last change of its inode, which a program cannot set, contrary to that of its content.

    Args:
        work_dir: Working directory
        ignored: File to leave out
    """

    def __init__(self, work_dir: Path, ignored: Path | None = None):
        self._files = {}
        for path in work_dir.rglob("*"):
            if path != ignored and path.is_file():
                status = path.stat()
                self._files[status.st_dev, status.st_ino] = status.st_ctime_ns
        dates = self._files.values()
        resolution = _CLOCK_RESOLUTION if any(date % _SECOND for date in dates) else _SECOND
        # A change made just after the last one could have the same date
        if dates and time.time_ns() - max(dates) < 2 * resolution:
            time.sleep(2 * resolution / _SECOND)

    def __contains__(self, path: Path) -> bool:
        if not path.is_file():
            return False
        status = path.stat()
        return self._files.get((status.st_dev, status.st_ino)) == status.st_ctime_ns

    def __bool__(self) -> bool:
        return bool(self._files)
