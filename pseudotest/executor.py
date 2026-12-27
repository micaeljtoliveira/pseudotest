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
import subprocess
import tempfile
import time
from collections import ChainMap
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pseudotest.comparator import is_boolean
from pseudotest.exceptions import UsageError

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

# Time given to a process to stop by itself after a timeout, in seconds. MPI launchers use it to stop their processes.
_GRACE_PERIOD = 5


@dataclass
class ExecutionResult:
    """How the execution of an input ended.

    Attributes:
        exit_code: Exit code of the executable, or ``None`` when it timed out or could not be started
        elapsed: Elapsed time in seconds
        error: Why there is no exit code
    """

    exit_code: int | None
    elapsed: float = 0.0
    error: str | None = None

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
        input_name: Name of the copy of the input file
        sources: Original of each copied file, by the path of the copy in the working directory
    """

    input_name: str
    sources: dict[str, Path] = field(default_factory=dict)


@contextmanager
def working_directory(preserve: bool) -> Iterator[Path]:
    """Create a temporary working directory, and remove it at the end unless it must be preserved."""
    path = Path(tempfile.mkdtemp(prefix="pseudotest_"))
    print(f"Using workdir: {path}")
    try:
        yield path
    finally:
        if preserve:
            logging.debug(f"Preserved working directory: {path}")
        else:
            shutil.rmtree(path, ignore_errors=True)
            logging.debug(f"Removed working directory: {path}")


class TestExecutor:
    """Execute a single test input in a temporary directory.

    Args:
        keep_input: Whether to leave the copy of the input in the working directory, for the caller to remove.
    """

    # Not a test class, although its name matches pytest's discovery pattern
    __test__ = False

    def __init__(self, keep_input: bool = False):
        self.keep_input = keep_input
        # Files copied for the last input
        self.files = PreparedFiles("")

    # --------------------------------------------------------------------- #
    # Public API
    # --------------------------------------------------------------------- #

    def execute(
        self,
        input_config: ChainMap[str, Any],
        input_file: Path,
        test_dir: Path,
        exec_path: Path,
        temp_dir: Path,
        timeout: int,
    ) -> ExecutionResult:
        """Run a single test input.

        Args:
            input_config: Configuration scope for this specific input
            input_file: Input file to process
            test_dir: Directory containing test files
            exec_path: Directory containing executables
            temp_dir: Temporary working directory for execution
            timeout: Execution timeout in seconds, unless the input has its own
        """

        resolved_executable = self._resolve_executable(input_config, exec_path)
        input_method = input_config.get("InputMethod", "argument")

        self.files = self._prepare_files(
            input_file,
            test_dir,
            temp_dir,
            input_config.get("ExtraFiles", []),
            input_config["RenameTo"] if input_method == "rename" else input_file.name,
        )
        command = self._build_command(resolved_executable, self.files.input_name, input_method, input_config)
        stdin_file = temp_dir / self.files.input_name if input_method == "stdin" else Path(os.devnull)

        try:
            return self._run_subprocess(
                command, stdin_file, temp_dir, input_config.get("Timeout", timeout), input_config.get("Environment", {})
            )
        finally:
            # The input file is not an output, and the next inputs must not see it
            if not self.keep_input:
                (temp_dir / self.files.input_name).unlink(missing_ok=True)

    def check_files(self, input_config: ChainMap[str, Any], input_file: Path, test_dir: Path, exec_path: Path) -> None:
        """Check that an input can be run, unless it is disabled, see :meth:`execute` for the arguments.

        Raises:
            UsageError: If the executable, the input file or an extra file is missing
        """
        if not input_config.get("Enabled", True):
            return
        self._resolve_executable(input_config, exec_path)
        if not (test_dir / input_file).is_file():
            raise UsageError(f"Input file not found: {test_dir / input_file}")
        for extra_file in input_config.get("ExtraFiles", []):
            _find_extra_files(test_dir, extra_file)

    # --------------------------------------------------------------------- #
    # Private helpers
    # --------------------------------------------------------------------- #

    @staticmethod
    def _resolve_executable(
        input_config: ChainMap[str, Any],
        exec_path: Path,
    ) -> Path:
        """Validate and resolve the executable path."""

        executable_name = input_config.get("Executable")
        if not executable_name:
            raise UsageError("No 'Executable' defined for this input")
        executable_path = Path(exec_path) / executable_name

        if not executable_path.is_file():
            raise UsageError(f"Executable '{executable_name}' not available at {executable_path}")
        if not (executable_path.stat().st_mode & 0o111):
            raise UsageError(f"Executable '{executable_name}' is not executable")

        return Path.cwd() / executable_path

    @staticmethod
    def _prepare_files(
        input_file: Path, test_dir: Path, temp_dir: Path, extra_files: list[str], input_name: str
    ) -> PreparedFiles:
        """Copy input and extra files into the temporary directory.

        Files are copied flat, so an input in a subdirectory of the test
        directory is used by its file name. Directories are copied with
        their contents.
        """
        files = PreparedFiles(input_name)
        files.sources[input_name] = test_dir / input_file
        for extra_file in extra_files:
            for source in _find_extra_files(test_dir, extra_file):
                contents = [file for file in source.rglob("*") if file.is_file()] if source.is_dir() else [source]
                files.sources |= {file.relative_to(source.parent).as_posix(): file for file in contents}

        for name, source in files.sources.items():
            copy = temp_dir / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            # A copy left by a previous input can be read-only
            copy.unlink(missing_ok=True)
            shutil.copy2(source, copy)
            logging.debug(f"Copied file: {source} -> {name}")
        return files

    @staticmethod
    def _build_command(
        resolved_executable: Path, input_name: str, input_method: str, input_config: ChainMap[str, Any]
    ) -> list[str | Path]:
        """Build the command of the subprocess.

        When the ``MPIEXEC`` environment variable is set, the command is
        prefixed with the MPI launcher and the appropriate processor-count
        flag for that launcher (e.g. ``-np`` for *mpiexec*/*mpirun*,
        ``-n`` for *srun*/*aprun*).  The mapping lives in
        :data:`_MPI_NP_FLAG`; unrecognised launchers default to ``-np``.
        ``MPIEXEC`` can include options of the launcher, e.g.
        ``mpirun --oversubscribe``, and is split like a shell command.
        """
        command: list[str | Path] = [resolved_executable, *map(str, input_config.get("Arguments", []))]
        if input_method == "argument":
            command.append(input_name)

        try:
            launcher = shlex.split(os.environ.get("MPIEXEC", ""))
        except ValueError as e:
            raise UsageError(f"Invalid MPIEXEC environment variable: {e}") from e
        if launcher:
            np_flag = _MPI_NP_FLAG.get(Path(launcher[0]).name, _DEFAULT_NP_FLAG)
            command = [*launcher, np_flag, str(input_config.get("Processors", 1)), *command]
        return command

    @staticmethod
    def _run_subprocess(
        command: list[str | Path], stdin_file: Path, temp_dir: Path, timeout: float, environment: Mapping[str, Any]
    ) -> ExecutionResult:
        """Run the command, with its outputs in the files ``stdout`` and ``stderr`` of the working directory."""
        variables = {name: str(value) for name, value in environment.items()}
        logging.info(f"Executing: {shlex.join(map(str, command))} < {stdin_file}")
        result = ExecutionResult(None)
        start_time = time.perf_counter()

        try:
            with (
                stdin_file.open("rb") as stdin,
                (temp_dir / "stdout").open("wb") as stdout,
                (temp_dir / "stderr").open("wb") as stderr,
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
                result.exit_code = process.wait(timeout)
                logging.debug(f"Exit code: {result.exit_code}")
            except subprocess.TimeoutExpired:
                result.error = f"timed out after {timeout} s"
            finally:
                # Also when the run is interrupted from the keyboard
                if process.returncode is None:
                    _stop_group(process)
        except OSError as e:
            result.error = f"failed to run: {e}"

        result.elapsed = time.perf_counter() - start_time
        return result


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


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    """Stop *process* and the processes it started, which are in its group."""
    for signal_number in (signal.SIGTERM, signal.SIGKILL):
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal_number)
        with suppress(subprocess.TimeoutExpired):
            process.wait(_GRACE_PERIOD)
