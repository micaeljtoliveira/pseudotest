"""Unit tests for pseudotest.left_files."""

import os
import time

from pseudotest.left_files import LeftFiles


def test_only_unchanged_files_are_left(tmp_path):
    for name in ("old", "touched", "rewritten"):
        (tmp_path / name).write_text("1")
    files = LeftFiles(tmp_path)

    status = (tmp_path / "rewritten").stat()
    (tmp_path / "rewritten").write_text("2")
    # The date of the content can be set by the program
    os.utime(tmp_path / "rewritten", ns=(status.st_atime_ns, status.st_mtime_ns))
    (tmp_path / "touched").touch()
    (tmp_path / "new").write_text("1")

    names = ["old", "touched", "rewritten", "new", "missing"]
    assert [name for name in names if tmp_path / name in files] == ["old"]


def test_files_that_cannot_be_examined(tmp_path):
    """Only root can, for which this test checks nothing."""
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "f").write_text("")
    (tmp_path / "secret").chmod(0o400)
    files = LeftFiles(tmp_path)
    assert (tmp_path / "secret" / "f" in files) == (os.geteuid() == 0)
    (tmp_path / "secret").chmod(0o700)


def test_no_files(tmp_path):
    assert not LeftFiles(tmp_path)


def test_waits_for_the_clock(tmp_path, monkeypatch):
    """Two changes made at nearly the same time can have the same date."""
    waits = []
    monkeypatch.setattr(time, "sleep", waits.append)
    (tmp_path / "f").write_text("")
    monkeypatch.setattr(time, "time_ns", lambda: (tmp_path / "f").stat().st_ctime_ns)
    LeftFiles(tmp_path)
    assert waits == [0.02]
