"""Unit tests for pseudotest.executor."""

import signal
import stat
import subprocess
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
            TestExecutor._resolve_executable(ChainMap({"Executable": "does_not_exist.py"}), "a.inp", tmp_path)

    def test_missing_executable_key(self, tmp_path):
        with pytest.raises(UsageError, match="No 'Executable'"):
            TestExecutor._resolve_executable(ChainMap({}), "a.inp", tmp_path)

    def test_non_executable_file(self, tmp_path, program):
        program("").chmod(0o644)
        with pytest.raises(UsageError, match="not executable"):
            TestExecutor._resolve_executable(ChainMap({"Executable": "prog"}), "a.inp", tmp_path)

    def test_relative_directory(self, tmp_path, program, monkeypatch):
        """The command does not run in the current directory, so its path must be absolute."""
        path = program("")
        monkeypatch.chdir(tmp_path)
        assert TestExecutor._resolve_executable(ChainMap({"Executable": "prog"}), "a.inp", Path()) == path

    def test_directories_of_path(self, tmp_path, program, monkeypatch):
        """An installed program is not tested instead of a build that is missing."""
        path = program("")
        (tmp_path / "empty").mkdir()
        monkeypatch.chdir(tmp_path / "empty")
        monkeypatch.setenv("PATH", "..")
        scope = ChainMap({"Executable": "prog"})
        assert TestExecutor._resolve_executable(scope, "a.inp", None).resolve() == path
        with pytest.raises(UsageError, match="'prog' not available at prog$"):
            TestExecutor._resolve_executable(scope, "a.inp", Path())
        with pytest.raises(UsageError, match="'./prog' not available at prog$"):
            TestExecutor._resolve_executable(ChainMap({"Executable": "./prog"}), "a.inp", None)
        path.unlink()
        with pytest.raises(UsageError, match="'prog' not available at prog nor in PATH$"):
            TestExecutor._resolve_executable(scope, "a.inp", None)


class TestCheckFiles:
    def check(self, tmp_path, program, scope):
        program("")
        TestExecutor().check_files(ChainMap({"Executable": "prog"}, scope), "input.txt", tmp_path, [tmp_path])

    def test_missing_input_file(self, tmp_path, program):
        with pytest.raises(UsageError, match="Input file not found"):
            self.check(tmp_path, program, {})

    @pytest.mark.parametrize("name", ["does_not_exist.dat", "directory/missing"])
    def test_missing_extra_file(self, tmp_path, program, name):
        (tmp_path / "input.txt").write_text("data\n")
        (tmp_path / "directory").mkdir()
        with pytest.raises(UsageError, match="Extra file not found"):
            self.check(tmp_path, program, {"ExtraFiles": ["input.txt", name]})

    def test_files_that_cannot_be_read(self, tmp_path, program, monkeypatch):
        """Root can read everything, so the answers of the system are replaced."""
        (tmp_path / "input.txt").write_text("data\n")
        (tmp_path / "directory").mkdir()

        def fail(path):
            raise PermissionError(13, "Permission denied", str(path))

        with monkeypatch.context() as patch:
            patch.setattr(Path, "iterdir", fail)
            with pytest.raises(UsageError, match=r"Cannot read .*/directory: Permission denied"):
                self.check(tmp_path, program, {"ExtraFiles": ["directory"]})
        monkeypatch.setattr("os.access", lambda *args: False)
        with pytest.raises(UsageError, match=r"Cannot read .*/input\.txt: Permission denied"):
            self.check(tmp_path, program, {})


def test_make_readable(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_text("")
    (tmp_path / "a" / "link").symlink_to("/missing")
    for path, mode in ((tmp_path / "a" / "f", 0o000), (tmp_path / "a", 0o200)):
        path.chmod(mode)
    # Root can read everything
    monkeypatch.setattr("os.access", lambda path, mode: path.stat().st_mode >> 6 & mode == mode)
    executor.make_readable(tmp_path)
    assert (tmp_path / "a").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "a" / "f").stat().st_mode & 0o777 == 0o400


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

    def test_directories_and_patterns(self, tmp_path, work_dir):
        for name in ["input.txt", "data/a.dat", "data/deep/b.dat", "basis/H.gbs", "basis/O.gbs", "basis/notes.md"]:
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(name)
        # The name of a file can contain the characters of a pattern
        (tmp_path / "x[1].dat").write_text("x")

        # The directory can also exist already, with the files of the previous input
        for _ in range(2):
            extra_files = ["data", "basis/*.gbs", "x[1].dat"]
            files = TestExecutor._prepare_files(Path("input.txt"), tmp_path, work_dir, extra_files, "input.txt")
        copies = {"input.txt", "data/a.dat", "data/deep/b.dat", "H.gbs", "O.gbs", "x[1].dat"}
        assert set(files.sources) == copies
        assert {str(p.relative_to(work_dir)) for p in work_dir.rglob("*") if p.is_file()} == copies
        assert (work_dir / "data" / "deep" / "b.dat").read_text() == "data/deep/b.dat"

    def test_pattern_without_files(self, tmp_path, work_dir):
        (tmp_path / "input.txt").write_text("data\n")
        with pytest.raises(UsageError, match="No extra file matches the pattern"):
            TestExecutor._prepare_files(Path("input.txt"), tmp_path, work_dir, ["*.dat"], "input.txt")

    def prepare(self, tmp_path, work_dir, *extra_files, name="input.txt"):
        (tmp_path / "input.txt").write_text("data\n")
        return TestExecutor._prepare_files(Path("input.txt"), tmp_path, work_dir, list(extra_files), name)

    def test_links_and_empty_directories(self, tmp_path, work_dir):
        (tmp_path / "data" / "empty").mkdir(parents=True)
        (tmp_path / "shared").mkdir()
        (tmp_path / "shared" / "a.dat").write_text("a")
        (tmp_path / "data" / "link").symlink_to(tmp_path / "shared")
        self.prepare(tmp_path, work_dir, "data")
        assert (work_dir / "data" / "empty").is_dir()
        assert (work_dir / "data" / "link" / "a.dat").read_text() == "a"

    @pytest.mark.parametrize(
        ("target", "message"), [("missing", "is a broken link"), ("..", "contains a link to itself")]
    )
    def test_directory_that_cannot_be_copied(self, tmp_path, work_dir, target, message):
        (tmp_path / "top" / "data").mkdir(parents=True)
        (tmp_path / "top" / "data" / "link").symlink_to(target)
        with pytest.raises(UsageError, match=message):
            self.prepare(tmp_path, work_dir, "top")

    @pytest.mark.parametrize(
        ("extra_files", "message"),
        [
            (["d*/s.dat"], "would both be copied to 's.dat'"),
            (["d1/inp"], "would both be copied to 'inp'"),
            (["d1/s.dat", "d2/deep/s.dat"], "would both be copied to 's.dat'"),
            (["d2/deep/s.dat", "d1/s.dat"], "would both be copied to 's.dat'"),
            (["d1/.."], "must end with the name"),
        ],
    )
    def test_files_that_would_be_lost(self, tmp_path, work_dir, extra_files, message):
        for name in ["d1/s.dat", "d1/inp", "d2/s.dat", "d2/deep/s.dat/file"]:
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(name)
        with pytest.raises(UsageError, match=message):
            self.prepare(tmp_path, work_dir, *extra_files, name="inp")
        assert not list(work_dir.iterdir())

    def test_same_file_twice(self, tmp_path, work_dir):
        (tmp_path / "a.dat").write_text("a")
        assert set(self.prepare(tmp_path, work_dir, "*.dat", "./a.dat").sources) == {"input.txt", "a.dat"}

    def test_copies_changed_by_a_previous_input(self, tmp_path, work_dir):
        """A file replaced by a directory is copied again, and so is a directory replaced by a file or a link."""
        (tmp_path / "a").write_text("a")
        for name in ("b", "c", "elsewhere"):
            (tmp_path / name).mkdir()
        (tmp_path / "c" / "file").write_text("c")
        (work_dir / "a").mkdir()
        (work_dir / "b").write_text("")
        (work_dir / "c").symlink_to(tmp_path / "elsewhere")
        self.prepare(tmp_path, work_dir, "a", "b", "c")
        assert (work_dir / "a").read_text() == "a"
        assert (work_dir / "b").is_dir()
        assert (work_dir / "c" / "file").read_text() == "c"
        assert not list((tmp_path / "elsewhere").iterdir())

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

    @pytest.mark.parametrize("launcher", ["srun", "custom_mpi"])
    def test_flag_of_the_launcher(self, monkeypatch, launcher):
        monkeypatch.setenv("MPIEXEC", launcher)
        monkeypatch.setenv("MPIEXEC_NUMPROC_FLAG", "--tasks")
        command = TestExecutor._build_command(self.EXE, "inp", "rename", ChainMap({"Processors": 4}))
        assert command == [launcher, "--tasks", "4", self.EXE]

    def test_arguments(self, monkeypatch):
        """The arguments come before the input file, so that the last one can be the option that takes it."""
        monkeypatch.delenv("MPIEXEC", raising=False)
        scope = ChainMap({"Arguments": ["--steps", 10, "--input"]})
        assert TestExecutor._build_command(self.EXE, "input.txt", "argument", scope) == [
            *(self.EXE, "--steps", "10", "--input", "input.txt")
        ]

    def test_default_number_of_processors(self, monkeypatch):
        monkeypatch.setenv("MPIEXEC", "mpirun")
        assert TestExecutor._build_command(self.EXE, "inp", "rename", ChainMap()) == ["mpirun", "-np", "1", self.EXE]

    def test_invalid_launcher(self, monkeypatch):
        monkeypatch.setenv("MPIEXEC", "mpirun 'a")
        with pytest.raises(UsageError, match="Invalid MPIEXEC"):
            TestExecutor._build_command(self.EXE, "inp", "rename", ChainMap())


class TestRunSubprocess:
    def run(self, command, work_dir, timeout=30, environment=None):
        return TestExecutor._run_subprocess([command], Path("/dev/null"), work_dir, timeout, environment or {})

    def test_exit_code(self, program, work_dir):
        result = self.run(program("echo out; echo err >&2; exit 3"), work_dir)
        assert (result.exit_code, result.error) == (3, None)
        assert result.elapsed > 0
        assert (work_dir / "stdout").read_text() == "out\n"
        assert (work_dir / "stderr").read_text() == "err\n"

    def test_environment(self, program, work_dir, monkeypatch):
        monkeypatch.setenv("KEPT", "kept")
        monkeypatch.setenv("CHANGED", "old")
        self.run(program("echo $KEPT $CHANGED $NEW"), work_dir, environment={"CHANGED": "new", "NEW": 4})
        assert (work_dir / "stdout").read_text() == "kept new 4\n"

    def test_failed_launch(self, work_dir):
        result = self.run("/does/not/exist", work_dir)
        assert result.exit_code is None
        assert result.error.startswith("failed to run: [Errno 2]")

    def test_interrupted_while_the_process_starts(self, program, work_dir, monkeypatch):
        """The process is stopped, although the signal comes before its number is known."""
        processes = []

        def start(*args, _start=subprocess.Popen, **kwargs):
            processes.append(_start(*args, **kwargs))
            signal.raise_signal(signal.SIGINT)
            return processes[0]

        monkeypatch.setattr("subprocess.Popen", start)
        with pytest.raises(KeyboardInterrupt):
            self.run(program("exec sleep 30"), work_dir)
        assert processes[0].returncode == -signal.SIGTERM

    def test_interrupted_twice(self, program, work_dir, monkeypatch):
        """An interruption while the process is given some time to end kills it."""
        monkeypatch.chdir(work_dir)
        process = subprocess.Popen(
            [program("trap '' TERM\ntouch ready\nsleep 30 & wait\nwait")], start_new_session=True
        )
        while not Path("ready").exists():
            time.sleep(0.01)
        previous = signal.signal(signal.SIGALRM, signal.default_int_handler)
        signal.setitimer(signal.ITIMER_REAL, 0.2)
        try:
            with pytest.raises(KeyboardInterrupt):
                executor._stop_group(process)
        finally:
            signal.signal(signal.SIGALRM, previous)
        assert process.returncode == -signal.SIGKILL

    def test_processes_left_in_the_background_are_stopped(self, program, work_dir):
        script = "(while true; do echo x >> alive; sleep 0.05; done) &\nwhile [ ! -f alive ]; do sleep 0.01; done"
        assert self.run(program(script), work_dir).exit_code == 0
        time.sleep(0.1)
        size = (work_dir / "alive").stat().st_size
        time.sleep(0.3)
        assert (work_dir / "alive").stat().st_size == size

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
    ("exit_code", "expected_failure", "problem"),
    [
        (0, False, None),
        (1, False, "failed with exit code 1"),
        (0, True, "succeeded instead of failing"),
        (1, True, None),
        (2, 2, None),
        # 1 is an exit code and not a boolean
        (2, 1, "ended with exit code 2 instead of 1"),
        (0, 2, "ended with exit code 0 instead of 2"),
        (None, False, "timed out"),
        (None, True, "timed out"),
    ],
)
def test_problem(exit_code, expected_failure, problem):
    assert ExecutionResult(exit_code, error=None if exit_code is not None else "timed out").problem(
        expected_failure
    ) == (problem)
