"""Test execution via subprocess for pseudotest.

Manages the process of running a single test input: resolving the executable, preparing files, launching the subprocess,
and capturing output.
"""

import glob
import logging
import os
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections import ChainMap
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pseudotest.comparator import is_boolean
from pseudotest.exceptions import CliError, UsageError
from pseudotest.formatting import Console
from pseudotest.left_files import LeftFiles

# Map MPI launcher basenames to the flag used for specifying processor count.
# Launchers not listed here fall back to ``-np``.
_MPI_NP_FLAG: dict[str, str] = {
    # OpenMPI, MPICH, Intel MPI, MVAPICH2
    "mpiexec": "-np",
    "mpirun": "-np",
    "mpiexec.hydra": "-np",
    "orterun": "-np",
    # SLURM
    "srun": "-n",
    # Cray
    "aprun": "-n",
}

_DEFAULT_NP_FLAG = "-np"

# Environment variable with the flag of any other launcher, as it is called by CMake
_NP_FLAG_VARIABLE = "MPIEXEC_NUMPROC_FLAG"

# Files of the working directory with the standard output and error of the executable
STREAMS = ("stdout", "stderr")

# Time given to a process to stop by itself after a timeout, in seconds. MPI launchers use it to stop their processes.
_GRACE_PERIOD = 5


@dataclass
class ExecutionResult:
    """How the execution of an input ended.

    Attributes:
        exit_code: Exit code of the executable, or ``None`` when it timed out or could not be started
        elapsed: Elapsed time in seconds
        error: Why there is no exit code
        left_files: Files that were in the working directory before the execution, except the input
    """

    exit_code: int | None
    elapsed: float = 0.0
    error: str | None = None
    left_files: LeftFiles | None = None

    def problem(self, expected_failure: bool | int) -> str | None:
        """Return why the execution is not the expected one, or None if it is.

        Args:
            expected_failure: Whether the executable must fail, or the exit code that it must have
        """
        if self.exit_code is None:
            return self.error
        if is_expected_exit(self.exit_code, expected_failure):
            return None
        if is_boolean(expected_failure):
            return "succeeded instead of failing" if expected_failure else f"failed with exit code {self.exit_code}"
        return f"ended with exit code {self.exit_code} instead of {expected_failure}"


def is_expected_exit(exit_code: int, expected_failure: bool | int) -> bool:
    """Whether an exit code is the one given by the value of 'ExpectedFailure', a boolean or an exit code."""
    if is_boolean(expected_failure):
        return (exit_code != 0) == expected_failure
    return exit_code == expected_failure


@dataclass
class PreparedFiles:
    """Files copied into the working directory for an input.

    Attributes:
        input_name: Name of the copy of the input file, or None if there is none
        sources: Original of each copied file, by the path of the copy in the working directory
        directories: The same for the directories, each one after that containing it
    """

    input_name: str | None
    sources: dict[str, Path] = field(default_factory=dict)
    directories: dict[str, Path] = field(default_factory=dict)

    def add(self, name: str, source: Path, parents: tuple[Path, ...] = ()) -> None:
        """Add a file, or a directory with its contents.

        Args:
            name: Path of the copy in the working directory
            source: File or directory to copy
            parents: Directories containing *source* that are copied too, without symbolic links

        Raises:
            UsageError: If *source* cannot be copied, or if another file has the same *name*
        """
        if source.is_dir():
            path = source.resolve()
            if path in parents:
                raise UsageError(f"Extra directory contains a link to itself: {source}")
            self._check_name(name, source, self.sources)
            self.directories.setdefault(name, source)
            for child in sorted(source.iterdir()):
                self.add(f"{name}/{child.name}", child, (*parents, path))
        elif source.is_file():
            self._check_name(name, source, self.sources | self.directories)
            if not os.access(source, os.R_OK):
                raise UsageError(f"Cannot read {source}: Permission denied")
            self.sources[name] = source
        else:
            raise UsageError(f"Extra file is a broken link or not a regular file: {source}")

    @staticmethod
    def _check_name(name: str, source: Path, others: Mapping[str, Path]) -> None:
        """Check that no other file is copied to *name*, as one of them would silently replace the other."""
        if name in STREAMS:
            raise UsageError(f"'{source}' cannot be copied to '{name}', where the output of the executable is written")
        if name in others and others[name].resolve() != source.resolve():
            raise UsageError(f"'{others[name]}' and '{source}' would both be copied to '{name}'")


@contextmanager
def working_directory(
    preserve: bool,
    console: Console,
    failed_directory: "FailedDirectory | None" = None,
    has_failed: Callable[[], bool] = lambda: False,
) -> Iterator[Path]:
    """Create a temporary working directory, and remove it at the end unless it must be preserved.

    Args:
        preserve: Whether to preserve it
        console: Output of the command
        failed_directory: Where to move it if the test fails, or stops with an error
        has_failed: Called at the end, returns whether the test has failed
    """
    path = Path(tempfile.mkdtemp(prefix="pseudotest_"))
    is_error = False
    try:
        (console.show if preserve else console.info)(f"Using workdir: {path}")
        yield path
    except Exception:
        is_error = True
        raise
    finally:
        if failed_directory and (is_error or has_failed()):
            failed_directory.keep(path, console)
        elif preserve:
            logging.debug(f"Preserved working directory: {path}")
        else:
            remove_directory(path)


def make_writable(directory: Path) -> None:
    """Give its owner all the permissions on a directory of outputs, as the program can remove them."""
    with suppress(OSError):
        directory.chmod(directory.stat().st_mode | stat.S_IRWXU)


def make_readable(directory: Path) -> None:
    """Give its owner the permission to read the contents of a directory of outputs, as the program can remove it."""
    for parent, directories, files in os.walk(directory):
        # The walk enters the directories after this loop has made them accessible
        for path in (Path(parent, name) for name in (*directories, *files)):
            permissions = stat.S_IRUSR | stat.S_IXUSR if path.name in directories else stat.S_IRUSR
            if not path.is_symlink() and not os.access(path, permissions >> 6):
                with suppress(OSError):
                    path.chmod(path.stat().st_mode | permissions)


def read_streams(work_dir: Path) -> dict[str, str | None]:
    """Return the standard output and error of the last execution.

    One that the program removed is None, and one that cannot be read is left out.
    """
    streams: dict[str, str | None] = {}
    for name in STREAMS:
        try:
            streams[name] = (work_dir / name).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            streams[name] = None
        except OSError as e:
            logging.debug(f"Failed to read {name}: {e}")
    return streams


def _make_all_writable(path: Path) -> None:
    """Give its owner all the permissions on a directory of outputs and on its subdirectories."""
    make_writable(path)
    # The walk enters the directories after this loop has made them accessible
    for parent, names, _ in os.walk(path):
        for directory in (Path(parent, name) for name in names):
            if not directory.is_symlink():
                make_writable(directory)


class FailedDirectory:
    """Place where the working directory of a test file is kept if it fails.

    Args:
        root: Directory given on the command line
        test_file: Test file, whose path is that of the place in *root*

    Raises:
        CliError: If the working directory could not be moved there
    """

    def __init__(self, root: Path, test_file: Path):
        path = test_file.absolute()
        if test_file.is_absolute() and not path.is_relative_to(Path.cwd()):
            path = Path("__root__", path.relative_to(path.anchor))
        elif test_file.is_absolute():
            path = path.relative_to(Path.cwd())
        else:
            path = test_file
        # A place cannot be outside the directory, and that of a test file is not one of another
        self.path = root.joinpath(*("__" if part == ".." else part for part in path.parts))
        existing = next(parent for parent in (self.path, *self.path.absolute().parents) if os.path.lexists(parent))
        if existing.is_symlink() and existing == self.path or not existing.is_dir():
            raise CliError(f"Cannot write {self.path}: {existing} is not a directory")
        if not os.access(existing, os.W_OK):
            raise CliError(f"Cannot write {self.path}: Permission denied")
        # The output of a run, or of the comparison of two
        is_ours = (self.path / "stdout").exists() or (self.path / "baseline").exists()
        if self.path.exists() and any(self.path.iterdir()) and not is_ours:
            raise CliError(f"Cannot replace {self.path}, which is not a working directory: remove it first")

    def keep(self, work_dir: Path, console: Console) -> None:
        """Move the working directory, replacing that of an earlier run, or leave it where it is if this fails."""
        # They can be moved to another file system, i.e. copied and removed
        make_readable(work_dir)
        _make_all_writable(work_dir)
        path = work_dir
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # The old directory is only removed once the new one is complete
            with tempfile.TemporaryDirectory(
                prefix=".pseudotest_", dir=self.path.parent, ignore_cleanup_errors=True
            ) as name:
                moved = Path(shutil.move(work_dir, Path(name, "files")))
                if self.path.exists():
                    remove_directory(self.path)
                path = moved.rename(self.path)
        except OSError as e:
            logging.warning(f"Cannot move the working directory to {self.path}: {e}")
        console.show(f"Working directory of the failure: {path}")


def remove_directory(path: Path) -> None:
    """Remove a directory of outputs, even if the program made some of its subdirectories read-only."""
    _make_all_writable(path)
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        logging.warning(f"Cannot remove the directory {path}")
    else:
        logging.debug(f"Removed directory: {path}")


class TestExecutor:
    """Execute a single test input in a temporary directory.

    Args:
        keep_input: Whether to leave the copy of the input in the working directory, for the caller to remove
        timeout_factor: Factor multiplying all the timeouts
    """

    # Not a test class, although its name matches pytest's discovery pattern
    __test__ = False

    def __init__(self, keep_input: bool = False, timeout_factor: float = 1):
        self.keep_input = keep_input
        self.timeout_factor = timeout_factor
        # Files copied for the last input
        self.files = PreparedFiles(None)

    # --------------------------------------------------------------------- #
    # Public API
    # --------------------------------------------------------------------- #

    def execute(
        self,
        input_config: ChainMap[str, Any],
        input_name: str,
        test_dir: Path,
        exec_path: Path | None,
        temp_dir: Path,
        timeout: float,
    ) -> ExecutionResult:
        """Run a single test input.

        Args:
            input_config: Configuration scope for this specific input
            input_name: Name of the input, which is its input file unless it has a 'File'
            test_dir: Directory containing test files
            exec_path: Directory containing executables, or None for the current directory and then those of ``PATH``
            temp_dir: Temporary working directory for execution
            timeout: Execution timeout in seconds, unless the input has its own. The factor applies to both
        """

        resolved_executable = self._resolve_executable(input_config, input_name, exec_path)
        input_method = input_config.get("InputMethod", "argument")

        self.files = self._prepare_files(
            _input_file(input_config, input_name),
            test_dir,
            temp_dir,
            input_config.get("ExtraFiles", []),
            _copy_name(input_config, input_name),
        )
        command = self._build_command(resolved_executable, self.files.input_name, input_method, input_config)
        input_copy = temp_dir / self.files.input_name if self.files.input_name else None
        stdin_file = input_copy if input_copy and input_method == "stdin" else Path(os.devnull)
        # After the copies, so that an extra file is only an output if the program changes it
        left_files = LeftFiles(temp_dir, ignored=input_copy)

        try:
            timeout = input_config.get("Timeout", timeout) * self.timeout_factor
            result = self._run_subprocess(command, stdin_file, temp_dir, timeout, input_config.get("Environment", {}))
        finally:
            # The input file is not an output, and the next inputs must not see it
            if input_copy and not self.keep_input:
                make_writable(temp_dir)
                input_copy.unlink(missing_ok=True)
        result.left_files = left_files
        return result

    def check_files(
        self,
        input_config: ChainMap[str, Any],
        input_name: str,
        test_dir: Path,
        exec_paths: Iterable[Path | None],
    ) -> None:
        """Check that an input can be run from each of *exec_paths*.

        See :meth:`execute` for the other arguments.

        Raises:
            UsageError: If the executable, the input file or an extra file is missing or cannot be read, or two files
                have the same name
        """
        _executable_name(input_config, input_name)
        input_file = _input_file(input_config, input_name)
        try:
            for exec_path in exec_paths:
                self._resolve_executable(input_config, input_name, exec_path)
            if input_file and not (test_dir / input_file).is_file():
                raise UsageError(f"Input file not found: {test_dir / input_file}")
            _find_files(input_file, test_dir, input_config.get("ExtraFiles", []), _copy_name(input_config, input_name))
        except OSError as e:
            # E.g. in a directory without permissions, or with a name that is too long
            raise UsageError(f"Cannot read {e.filename}: {e.strerror}") from e

    # --------------------------------------------------------------------- #
    # Private helpers
    # --------------------------------------------------------------------- #

    @staticmethod
    def _resolve_executable(
        input_config: ChainMap[str, Any],
        input_name: str,
        exec_path: Path | None,
    ) -> Path:
        """Validate and resolve the executable path.

        The directories of ``PATH`` are only searched without *exec_path*, as an installed program must not be tested
        instead of a missing build.
        """

        executable_name = _executable_name(input_config, input_name)
        executable_path = Path(exec_path or "") / executable_name

        if not executable_path.is_file():
            # A name with a directory is not looked up in PATH, as in a shell
            in_path = exec_path is None and os.sep not in executable_name
            if in_path and (found := shutil.which(executable_name)):
                return Path.cwd() / found
            where = f"at {executable_path}" + (" nor in PATH" if in_path else "")
            raise UsageError(f"Executable '{executable_name}' not available {where}")
        if not (executable_path.stat().st_mode & 0o111):
            raise UsageError(f"Executable '{executable_name}' is not executable")

        return Path.cwd() / executable_path

    @staticmethod
    def _prepare_files(
        input_file: Path | None, test_dir: Path, temp_dir: Path, extra_files: list[str], copy_name: str | None
    ) -> PreparedFiles:
        """Copy input and extra files into the temporary directory.

        Files are copied flat, so an input in a subdirectory of the test
        directory is used by its file name. Directories are copied with
        their contents.
        """
        files = _find_files(input_file, test_dir, extra_files, copy_name)
        make_writable(temp_dir)
        for name in files.directories:
            directory = temp_dir / name
            # A previous input can have replaced the directory by a file, or by a link to another one
            if directory.is_symlink() or not directory.is_dir():
                directory.unlink(missing_ok=True)
                directory.mkdir()
            make_writable(directory)
        for name, source in files.sources.items():
            copy = temp_dir / name
            # A copy left by a previous input can be read-only, or have been replaced by a directory
            if copy.is_dir() and not copy.is_symlink():
                remove_directory(copy)
            copy.unlink(missing_ok=True)
            shutil.copy2(source, copy)
            logging.debug(f"Copied file: {source} -> {name}")
        return files

    @staticmethod
    def _build_command(
        resolved_executable: Path, input_name: str | None, input_method: str, input_config: ChainMap[str, Any]
    ) -> list[str | Path]:
        """Build the command of the subprocess.

        When the ``MPIEXEC`` environment variable is set, the command is
        prefixed with the MPI launcher and the appropriate processor-count
        flag for that launcher (e.g. ``-np`` for *mpiexec*/*mpirun*,
        ``-n`` for *srun*/*aprun*).  The mapping lives in
        :data:`_MPI_NP_FLAG`; unrecognised launchers default to ``-np``.
        ``MPIEXEC`` can include options of the launcher, e.g.
        ``mpirun --oversubscribe``, and is split like a shell command.
        The ``MPIEXEC_NUMPROC_FLAG`` variable replaces the flag.
        """
        command: list[str | Path] = [resolved_executable, *map(_written_text, input_config.get("Arguments", []))]
        if input_name and input_method == "argument":
            command.append(input_name)

        try:
            launcher = shlex.split(os.environ.get("MPIEXEC", ""))
        except ValueError as e:
            raise UsageError(f"Invalid MPIEXEC environment variable: {e}") from e
        if launcher:
            np_flag = os.environ.get(_NP_FLAG_VARIABLE) or _MPI_NP_FLAG.get(Path(launcher[0]).name, _DEFAULT_NP_FLAG)
            command = [*launcher, np_flag, str(input_config.get("Processors", 1)), *command]
        return command

    @staticmethod
    def _run_subprocess(
        command: list[str | Path], stdin_file: Path, temp_dir: Path, timeout: float, environment: Mapping[str, Any]
    ) -> ExecutionResult:
        """Run the command, with its outputs in the files ``stdout`` and ``stderr`` of the working directory."""
        variables = {name: _written_text(value) for name, value in environment.items()}
        logging.info(f"Executing: {shlex.join(map(str, command))} < {stdin_file}")
        result = ExecutionResult(None)
        start_time = time.perf_counter()

        try:
            with (
                stdin_file.open("rb") as stdin,
                (temp_dir / "stdout").open("wb") as stdout,
                (temp_dir / "stderr").open("wb") as stderr,
                _signals_postponed() as handle_signals,
            ):
                # The process leads its own group, so that the processes it starts can be stopped with it
                process = subprocess.Popen(
                    command,
                    cwd=temp_dir,
                    env=os.environ | variables,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    start_new_session=True,
                )
                try:
                    handle_signals()
                    result.exit_code = process.wait(timeout)
                    logging.debug(f"Exit code: {result.exit_code}")
                except subprocess.TimeoutExpired:
                    result.error = f"timed out after {timeout:.10g} s"
                finally:
                    # Also when the run is interrupted from the keyboard
                    _stop_group(process)
        except OSError as e:
            result.error = f"failed to run: {e}"

        result.elapsed = time.perf_counter() - start_time
        return result


def _executable_name(input_config: Mapping[str, Any], input_name: str) -> str:
    """Return the name of the executable of an input."""
    name: str | None = input_config.get("Executable")
    if not name:
        raise UsageError(f"No 'Executable' defined for input '{input_name}'")
    return name


def _written_text(value: Any) -> str:
    """Return a string or an integer as written in the test file, e.g. ``007`` or ``0x10``."""
    return getattr(value, "text", str(value))


def _input_file(input_config: Mapping[str, Any], input_name: str) -> Path | None:
    """Return the input file, relative to the test directory, or None if the program does not have one."""
    return None if input_config.get("InputMethod") == "none" else Path(input_config.get("File", input_name))


def _copy_name(input_config: Mapping[str, Any], input_name: str) -> str | None:
    """Return the name of the copy of the input file, if there is one."""
    if input_config.get("InputMethod") == "rename":
        return str(input_config["RenameTo"])
    file = _input_file(input_config, input_name)
    return file.name if file else None


def _find_files(
    input_file: Path | None, test_dir: Path, extra_files: list[str], copy_name: str | None
) -> PreparedFiles:
    """Return the files to copy for an input, see :meth:`PreparedFiles.add` for the errors."""
    files = PreparedFiles(copy_name)
    if input_file and copy_name:
        files.add(copy_name, test_dir / input_file)
    for extra_file in extra_files:
        for source in _find_extra_files(test_dir, extra_file):
            if source.name in ("", ".."):
                raise UsageError(f"Extra file '{extra_file}' must end with the name of a file or directory")
            files.add(source.name, source)
    return files


def _find_extra_files(test_dir: Path, name: str) -> list[Path]:
    """Return the files and directories of the test directory with the given name, or matching it if it is a pattern."""
    if (test_dir / name).exists():
        return [test_dir / name]
    if not glob.has_magic(name):
        raise UsageError(f"Extra file not found: {test_dir / name}")
    # Contrary to Path.glob, it accepts an absolute path and ignores hidden files
    matches = sorted(glob.glob(name, root_dir=test_dir))  # noqa: PTH207
    found = [test_dir / path for path in matches]
    if not found:
        raise UsageError(f"No extra file matches the pattern: {test_dir / name}")
    return found


@contextmanager
def _signals_postponed() -> Iterator[Callable[[], None]]:
    """Postpone the signals until the yielded function is called, or until the end.

    A signal handled while a process starts would leave it running, as its number is not known yet.
    """
    received: list[int] = []
    handlers = {}
    if threading.current_thread() is threading.main_thread():
        numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        # The other ones end the command at once, or are ignored, also by the process
        handlers = {number: signal.getsignal(number) for number in numbers if callable(signal.getsignal(number))}

    def handle_signals() -> None:
        while handlers:
            signal.signal(*handlers.popitem())
        while received:
            signal.raise_signal(received.pop())

    for number in handlers:
        signal.signal(number, lambda number, _: received.append(number))
    try:
        yield handle_signals
    finally:
        handle_signals()


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    """Stop *process*, unless it has ended, and the processes that it started, which are in its group."""
    try:
        if process.returncode is None:
            _signal_group(process, signal.SIGTERM)
    finally:
        # Also when the wait is interrupted, and for the processes left in the background
        _signal_group(process, signal.SIGKILL)


def _signal_group(process: subprocess.Popen[bytes], signal_number: signal.Signals) -> None:
    """Send a signal to the group of *process*, and give it some time to end."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal_number)
    with suppress(subprocess.TimeoutExpired):
        process.wait(_GRACE_PERIOD)
