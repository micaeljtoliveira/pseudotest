"""Test execution via subprocess for pseudotest.

Manages the process of running a single test input: resolving the executable, preparing files, launching the subprocess,
and capturing output.

Accepts an ``OutputFormatter`` via constructor so that presentation can be swapped or mocked independently.
"""

import logging
import os
import shlex
import shutil
import subprocess
import time
from collections import ChainMap
from pathlib import Path
from typing import Any, TextIO

from pseudotest.exceptions import UsageError
from pseudotest.formatting import OutputFormatter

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

_INPUT_METHODS = ("argument", "stdin", "rename")


class TestExecutor:
    """Execute a single test input in a temporary directory.

    Args:
        output_formatter: Formatter used to display stdout/stderr on failure.
        keep_input: Whether to leave the copy of the input in the working directory, for the caller to remove.
    """

    # Not a test class, although its name matches pytest's discovery pattern
    __test__ = False

    def __init__(self, output_formatter: OutputFormatter | None = None, keep_input: bool = False):
        self.output_formatter = output_formatter or OutputFormatter()
        # Exit code of the last execution, None when it timed out or could not run
        self.exit_code: int | None = None
        self.keep_input = keep_input
        # Name of the copy of the last input in the working directory
        self.input_copy = ""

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
        expected_failure: bool,
        timeout: int,
    ) -> tuple[bool, float]:
        """Run a single test input and return ``(success, elapsed_seconds)``.

        Args:
            input_config: Configuration scope for this specific input
            input_file: Input file to process
            test_dir: Directory containing test files
            exec_path: Directory containing executables
            temp_dir: Temporary working directory for execution
            expected_failure: Whether this test is expected to fail
            timeout: Execution timeout in seconds

        Returns:
            Tuple of (success_status, execution_time_seconds)
        """

        resolved_executable = self._resolve_executable(input_config, exec_path)

        extra_files = input_config.get("ExtraFiles", [])
        input_method = input_config.get("InputMethod", "argument")
        rename_target = input_config.get("RenameTo")

        # Validate before any file is copied
        if input_method not in _INPUT_METHODS:
            raise UsageError(f"Unknown input method: {input_method}")
        if input_method == "rename" and not rename_target:
            raise UsageError(f"Input '{input_file}' uses InputMethod 'rename' but has no 'RenameTo'")

        working_input_name = self._prepare_files(
            input_file,
            test_dir,
            temp_dir,
            extra_files,
            input_method,
            rename_target,
        )

        self.input_copy = working_input_name

        command_args, stdin_file = self._build_command(
            resolved_executable,
            working_input_name,
            input_method,
            temp_dir,
            input_config,
        )

        return self._run_subprocess(
            command_args,
            stdin_file,
            temp_dir,
            working_input_name,
            input_file,
            expected_failure,
            timeout,
        )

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

        resolved = executable_path if executable_path.is_absolute() else Path.cwd() / executable_path
        return resolved

    @staticmethod
    def _prepare_files(
        input_file: Path,
        test_dir: Path,
        temp_dir: Path,
        extra_files: list[str],
        input_method: str,
        rename_target: str | None,
    ) -> str:
        """Copy input and extra files into the temporary directory.

        Files are copied flat, so an input in a subdirectory of the test
        directory is used by its file name.

        Returns the working name of the input file inside *temp_dir*.
        """

        source_input_path = test_dir / input_file
        if not source_input_path.exists():
            raise UsageError(f"Input file not found: {source_input_path}")

        working_input_name = rename_target if input_method == "rename" and rename_target else input_file.name
        shutil.copy2(source_input_path, temp_dir / working_input_name)
        logging.debug(f"Copied input file: {input_file} -> {working_input_name}")

        for extra_file in extra_files:
            source_extra_path = test_dir / extra_file
            if source_extra_path.exists():
                shutil.copy2(source_extra_path, temp_dir)
                logging.debug(f"Copied extra file: {extra_file}")
            else:
                raise UsageError(f"Extra file not found: {source_extra_path}")

        return working_input_name

    @staticmethod
    def _build_command(
        resolved_executable: Path,
        working_input_name: str,
        input_method: str,
        temp_dir: Path,
        input_config: ChainMap[str, Any] | None = None,
    ) -> tuple[list[str | Path], TextIO | None]:
        """Build the subprocess command and optional stdin file handle.

        When the ``MPIEXEC`` environment variable is set, the command is
        prefixed with the MPI launcher and the appropriate processor-count
        flag for that launcher (e.g. ``-np`` for *mpiexec*/*mpirun*,
        ``-n`` for *srun*/*aprun*).  The mapping lives in
        :data:`_MPI_NP_FLAG`; unrecognised launchers default to ``-np``.
        ``MPIEXEC`` can include options of the launcher, e.g.
        ``mpirun --oversubscribe``, and is split like a shell command.
        """

        if input_method == "argument":
            command_args: list[str | Path] = [resolved_executable, working_input_name]
            stdin_file = None
            logging.info(f"Executing: {resolved_executable} {working_input_name}")
        elif input_method == "stdin":
            command_args = [resolved_executable]
            stdin_file = (temp_dir / working_input_name).open("r")
            logging.info(f"Executing: {resolved_executable} < {working_input_name}")
        elif input_method == "rename":
            command_args = [resolved_executable]
            stdin_file = None
            logging.info(f"Executing: {resolved_executable} (with {working_input_name} in working directory)")
        else:
            raise UsageError(f"Unknown input method: {input_method}")

        # Prepend MPI launcher when MPIEXEC is defined
        mpiexec = os.environ.get("MPIEXEC")
        if mpiexec:
            processors = 1
            if input_config is not None:
                processors = input_config.get("Processors", 1)
            launcher = shlex.split(mpiexec)
            np_flag = _MPI_NP_FLAG.get(Path(launcher[0]).name, _DEFAULT_NP_FLAG)
            command_args = [*launcher, np_flag, str(processors), *command_args]
            logging.info(f"MPI execution: {mpiexec} {np_flag} {processors}")

        return command_args, stdin_file

    def _run_subprocess(
        self,
        command_args: list[str | Path],
        stdin_file: TextIO | None,
        temp_dir: Path,
        working_input_name: str,
        input_file: Path,
        expected_failure: bool,
        timeout: int,
    ) -> tuple[bool, float]:
        """Launch the subprocess and return ``(success, elapsed)``."""

        execution_success = False
        self.exit_code = None
        start_time = time.perf_counter()

        try:
            with (temp_dir / "stdout").open("w") as stdout_fh, (temp_dir / "stderr").open("w") as stderr_fh:
                process_result = subprocess.run(
                    command_args,
                    cwd=temp_dir,
                    stdout=stdout_fh,
                    stderr=stderr_fh,
                    stdin=stdin_file,
                    text=True,
                    timeout=timeout,
                )
            self.exit_code = process_result.returncode
            execution_success = self.exit_code == 0

            if not execution_success:
                logging.debug(f"Executable failed with exit code {process_result.returncode}")
                if not expected_failure:
                    self.output_formatter.print_execution_output(temp_dir, str(input_file))

            stderr_content = (temp_dir / "stderr").read_text(errors="replace")
            if stderr_content and execution_success:
                logging.debug(f"STDERR: {stderr_content}")

        except subprocess.TimeoutExpired:
            execution_success = False
            self.output_formatter.print_execution_error(str(input_file), f"timed out after {timeout} s")
            if not expected_failure:
                self.output_formatter.print_execution_output(temp_dir, str(input_file))
        except Exception as e:
            execution_success = False
            self.output_formatter.print_execution_error(str(input_file), f"failed to run: {e}")
            if not expected_failure:
                self.output_formatter.print_execution_output(temp_dir, str(input_file))
        finally:
            if stdin_file:
                stdin_file.close()
            # The input file is not an output, and the next inputs must not see it
            if not self.keep_input:
                (temp_dir / working_input_name).unlink(missing_ok=True)

        execution_time = time.perf_counter() - start_time
        return execution_success, execution_time
