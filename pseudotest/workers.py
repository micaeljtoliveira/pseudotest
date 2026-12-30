"""Commands run at the same time, for the test files run in parallel, see :mod:`pseudotest.suite`.

Each test file has its own process, as the state of the YAML reader, of the logging and of the signals is not shared
safely between threads, and an executable that ends the process only stops its own test file.
"""

import subprocess
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor


class _Processes:
    """The processes of the workers, which can all be stopped."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: list[subprocess.Popen[str]] = []
        self._stopped = False

    def run(self, command: Sequence[str]) -> subprocess.CompletedProcess[str] | None:
        """Run a command and return its outcome and what it writes, or None if the processes have been stopped."""
        with self._lock:
            if self._stopped:
                return None
            # In its own session, so that Ctrl-C reaches the command itself only, which then stops the workers
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="backslashreplace",
                start_new_session=True,
            )
            self._running.append(process)
        output, errors = process.communicate()
        return subprocess.CompletedProcess(command, process.returncode, output, errors)

    def start_no_other(self) -> None:
        """Let the processes that are running end, and do not start any other."""
        with self._lock:
            self._stopped = True

    def stop(self) -> None:
        """Ask the processes that are still running to end, and do not start any other."""
        with self._lock:
            self._stopped = True
            for process in self._running:
                # Does nothing if the process has ended
                process.terminate()


def run_commands(
    commands: Sequence[Sequence[str]],
    jobs: int,
    on_end: Callable[[int, subprocess.CompletedProcess[str]], None],
    is_last: Callable[[int], bool] = lambda index: False,
) -> None:
    """Run *commands*, at most *jobs* of them at the same time.

    If the wait is interrupted, e.g. by a signal, the commands that are running are asked to end, and waited for.

    Args:
        commands: Commands to run
        jobs: Number of commands run at the same time
        on_end: Called with the index and the outcome of each command, in their order, as soon as possible
        is_last: Called with the index of each command that ends, in any order and by several threads: if it is true, no
            other command is started, and *on_end* is not called for those left
    """
    processes = _Processes()

    def run(index: int) -> subprocess.CompletedProcess[str] | None:
        outcome = processes.run(commands[index])
        if outcome is not None and is_last(index):
            processes.start_no_other()
        return outcome

    with ThreadPoolExecutor(jobs) as pool:
        try:
            for index, outcome in enumerate(pool.map(run, range(len(commands)))):
                if outcome is not None:
                    on_end(index, outcome)
        finally:
            processes.stop()
