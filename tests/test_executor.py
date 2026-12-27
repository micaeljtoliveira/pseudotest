"""Unit tests for pseudotest.executor."""

import stat
import time
from collections import ChainMap
from pathlib import Path

import pytest

from pseudotest import executor
from pseudotest.exceptions import UsageError
from pseudotest.executor import ExecutionResult, TestExecutor


@pytest.fixture
def work_dir(tmp_path):
    path = tmp_path / "work"
    path.mkdir()
    return path


@pytest.fixture
def program(tmp_path):
    """Return a function writing a shell script and returning its path."""

    def write(script: str) -> Path:
        path = tmp_path / "prog"
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    return write


class TestResolveExecutable:
    def test_missing_executable(self, tmp_path):
        with pytest.raises(UsageError, match="not available"):
            TestExecutor._resolve_executable(ChainMap({"Executable": "does_not_exist.py"}), tmp_path)

    def test_missing_executable_key(self, tmp_path):
        with pytest.raises(UsageError, match="No 'Executable'"):
            TestExecutor._resolve_executable(ChainMap({}), tmp_path)

    def test_non_executable_file(self, tmp_path, program):
        program("").chmod(0o644)
        with pytest.raises(UsageError, match="not executable"):
            TestExecutor._resolve_executable(ChainMap({"Executable": "prog"}), tmp_path)

    def test_relative_directory(self, tmp_path, program, monkeypatch):
        """The command does not run in the current directory, so its path must be absolute."""
        path = program("")
        monkeypatch.chdir(tmp_path)
        assert TestExecutor._resolve_executable(ChainMap({"Executable": "prog"}), Path()) == path


class TestCheckFiles:
    def check(self, tmp_path, program, scope):
        program("")
        TestExecutor().check_files(ChainMap({"Executable": "prog"}, scope), Path("input.txt"), tmp_path, tmp_path)

    def test_missing_input_file(self, tmp_path, program):
        with pytest.raises(UsageError, match="Input file not found"):
            self.check(tmp_path, program, {})

    @pytest.mark.parametrize("name", ["does_not_exist.dat", "directory"])
    def test_missing_extra_file(self, tmp_path, program, name):
        (tmp_path / "input.txt").write_text("data\n")
        (tmp_path / "directory").mkdir()
        with pytest.raises(UsageError, match="Extra file not found"):
            self.check(tmp_path, program, {"ExtraFiles": ["input.txt", name]})


class TestPrepareFiles:
    def test_files_are_copied_flat(self, tmp_path, work_dir):
        (tmp_path / "inputs").mkdir()
        (tmp_path / "inputs" / "case.in").write_text("data\n")
        (tmp_path / "inputs" / "extra.dat").write_text("extra\n")

        files = TestExecutor._prepare_files(Path("inputs/case.in"), tmp_path, work_dir, ["inputs/extra.dat"], "inp")
        assert files.input_name == "inp"
        assert files.sources == {
            "inp": tmp_path / "inputs" / "case.in",
            "extra.dat": tmp_path / "inputs" / "extra.dat",
        }
        assert (work_dir / "inp").read_text() == "data\n"
        assert (work_dir / "extra.dat").read_text() == "extra\n"

    def test_copy_is_replaced(self, tmp_path, work_dir):
        """The copy left by a previous input can be read-only, so it is removed instead of being written again."""
        (tmp_path / "input.txt").write_text("data\n")
        target = tmp_path / "target"
        target.write_text("target\n")
        (work_dir / "input.txt").symlink_to(target)

        TestExecutor._prepare_files(Path("input.txt"), tmp_path, work_dir, [], "input.txt")
        assert (work_dir / "input.txt").read_text() == "data\n"
        assert target.read_text() == "target\n"


class TestBuildCommand:
    EXE = Path("/bin/prog")

    @pytest.mark.parametrize(
        ("method", "command"), [("argument", [EXE, "input.txt"]), ("stdin", [EXE]), ("rename", [EXE])]
    )
    def test_input_method(self, monkeypatch, method, command):
        monkeypatch.delenv("MPIEXEC", raising=False)
        assert TestExecutor._build_command(self.EXE, "input.txt", method, ChainMap({"Processors": 4})) == command

    @pytest.mark.parametrize(
        ("mpiexec", "launcher"),
        [
            ("/usr/bin/mpiexec", ["/usr/bin/mpiexec", "-np", "4"]),
            ("/usr/bin/srun", ["/usr/bin/srun", "-n", "4"]),
            ("/usr/bin/aprun", ["/usr/bin/aprun", "-n", "4"]),
            # An unknown launcher falls back to -np
            ("/opt/custom_mpi", ["/opt/custom_mpi", "-np", "4"]),
            # MPIEXEC can include options of the launcher, and its flag is found from its name
            ("/usr/bin/srun --mpi=pmix -c 'a b'", ["/usr/bin/srun", "--mpi=pmix", "-c", "a b", "-n", "4"]),
            (" ", []),
        ],
    )
    def test_mpi_launcher(self, monkeypatch, mpiexec, launcher):
        monkeypatch.setenv("MPIEXEC", mpiexec)
        command = TestExecutor._build_command(self.EXE, "input.txt", "argument", ChainMap({"Processors": 4}))
        assert command == [*launcher, self.EXE, "input.txt"]

    def test_default_number_of_processors(self, monkeypatch):
        monkeypatch.setenv("MPIEXEC", "mpirun")
        assert TestExecutor._build_command(self.EXE, "inp", "rename", ChainMap()) == ["mpirun", "-np", "1", self.EXE]

    def test_invalid_launcher(self, monkeypatch):
        monkeypatch.setenv("MPIEXEC", "mpirun 'a")
        with pytest.raises(UsageError, match="Invalid MPIEXEC"):
            TestExecutor._build_command(self.EXE, "inp", "rename", ChainMap())


class TestRunSubprocess:
    def run(self, command, work_dir, timeout=30):
        return TestExecutor._run_subprocess([command], Path("/dev/null"), work_dir, timeout)

    def test_exit_code(self, program, work_dir):
        result = self.run(program("echo out; echo err >&2; exit 3"), work_dir)
        assert (result.exit_code, result.error) == (3, None)
        assert result.elapsed > 0
        assert (work_dir / "stdout").read_text() == "out\n"
        assert (work_dir / "stderr").read_text() == "err\n"

    def test_failed_launch(self, work_dir):
        result = self.run("/does/not/exist", work_dir)
        assert result.exit_code is None
        assert result.error.startswith("failed to run: [Errno 2]")

    @pytest.mark.parametrize("trap", ["", "trap '' TERM\n"], ids=["terminated", "killed"])
    def test_timeout_stops_the_started_processes(self, program, work_dir, monkeypatch, trap):
        """A process that ignores the request to stop is killed, with those it started."""
        monkeypatch.setattr(executor, "_GRACE_PERIOD", 0.2)
        script = f"{trap}(while true; do echo x >> alive; sleep 0.05; done) &\nwait\nsleep 30"
        result = self.run(program(script), work_dir, timeout=0.5)
        assert (result.exit_code, result.error) == (None, "timed out after 0.5 s")

        size = (work_dir / "alive").stat().st_size
        assert size > 0
        time.sleep(0.3)
        assert (work_dir / "alive").stat().st_size == size


@pytest.mark.parametrize(
    ("exit_code", "expected_failure", "expected"),
    [(0, False, True), (1, False, False), (0, True, False), (1, True, True), (None, False, False), (None, True, False)],
)
def test_expected_result(exit_code, expected_failure, expected):
    assert ExecutionResult(exit_code).is_expected(expected_failure) is expected
