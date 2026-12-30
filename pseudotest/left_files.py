"""Files that an input finds in the working directory, and which are only its outputs if it changes them."""

import stat
import time
from pathlib import Path

_SECOND = 1_000_000_000
# Time during which two changes of a file can have the same date, in nanoseconds: Linux updates its clock at least every
# 10 ms, but some file systems only store seconds
_CLOCK_RESOLUTION = _SECOND // 100


def _identity(path: Path, follow_symlinks: bool = True) -> tuple[tuple[int, int], int] | None:
    """Return the inode of a file and the date of its last change, or None if it is not a file or cannot be examined."""
    try:
        status = path.stat(follow_symlinks=follow_symlinks)
    except OSError:
        return None
    return ((status.st_dev, status.st_ino), status.st_ctime_ns) if stat.S_ISREG(status.st_mode) else None


class LeftFiles:
    """The files found in a working directory before an input runs.

    A path is *in* it if it is still the same file as then, i.e. the input did not write it. A file is known by its
    inode and by the date of the last change of its inode, which a program cannot set, contrary to that of its content.

    Args:
        work_dir: Working directory
        ignored: File to leave out
    """

    def __init__(self, work_dir: Path, ignored: Path | None = None):
        paths = [path for path in work_dir.rglob("*") if path != ignored]
        self._files = dict(filter(None, map(_identity, paths)))
        # The working directory can be renamed
        self._places = {path.relative_to(work_dir): _identity(path, follow_symlinks=False) for path in paths}
        dates = self._files.values()
        resolution = _CLOCK_RESOLUTION if any(date % _SECOND for date in dates) else _SECOND
        # A change made just after the last one could have the same date
        if dates and time.time_ns() - max(dates) < 2 * resolution:
            time.sleep(2 * resolution / _SECOND)

    def __contains__(self, path: Path) -> bool:
        identity = _identity(path)
        return identity is not None and self._files.get(identity[0]) == identity[1]

    def is_untouched(self, work_dir: Path, name: str) -> bool:
        """Whether the file called *name* in the working directory is the same as before the input ran.

        Contrary to one that is *in* the left files, it cannot be a link, nor have been moved there with its directory,
        which does not change the date of the file.
        """
        identity = _identity(work_dir / name, follow_symlinks=False)
        return identity is not None and self._places.get(Path(name)) == identity

    def __bool__(self) -> bool:
        return bool(self._files)
