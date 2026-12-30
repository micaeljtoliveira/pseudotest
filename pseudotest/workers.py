"""Commands run at the same time, for the test files run in parallel, see :mod:`pseudotest.suite`.

Each test file has its own process, as the state of the YAML reader, of the logging and of the signals is not shared
safely between threads, and an executable that ends the process only stops its own test file.
"""

import math
import subprocess
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor


class _Processes:
    """The processes of the workers, which can all be stopped.

    Args:
        limit: Largest sum of the sizes of the processes that run at the same time, except for one that is alone
    """

    def __init__(self, limit: float = math.inf) -> None:
        self._limit = limit
        # Notified when a process starts or ends, and when no other one must start
        self._changed = threading.Condition()
        self._running: dict[int, int] = {}
        self._processes: list[subprocess.Popen[str]] = []
        self._stopped = False

    def run(self, index: int, command: Sequence[str], size: int = 1) -> subprocess.CompletedProcess[str] | None:
        """Run a command and return its outcome and what it writes, or None if the processes have been stopped.

        Args:
            index: Index of the command, which starts after the previous ones, as a large one could otherwise wait for
                all the others
            command: Command to run
            size: Size of its process
        """
        with self._changed:
            self._changed.wait_for(lambda: self._stopped or self._can_start(index, size))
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
            self._processes.append(process)
            self._running[index] = size
            self._changed.notify_all()
        output, errors = process.communicate()
        return subprocess.CompletedProcess(command, process.returncode, output, errors)

    def _can_start(self, index: int, size: int) -> bool:
        return len(self._processes) == index and (
            not self._running or sum(self._running.values()) + size <= self._limit
        )

    def end(self, index: int) -> None:
        """Let other processes take the place of one that has ended."""
        with self._changed:
            self._running.pop(index, None)
            self._changed.notify_all()

    def start_no_other(self) -> None:
        """Let the processes that are running end, and do not start any other."""
        with self._changed:
            self._stopped = True
            self._changed.notify_all()

    def stop(self) -> None:
        """Ask the processes that are still running to end, and do not start any other."""
        self.start_no_other()
        for process in self._processes:
            # Does nothing if the process has ended
            process.terminate()


def run_commands(
    commands: Sequence[Sequence[str]],
    jobs: int,
    on_end: Callable[[int, subprocess.CompletedProcess[str]], None],
    is_last: Callable[[int], bool] = lambda index: False,
    size: Callable[[int], int] = lambda index: 1,
    limit: float = math.inf,
) -> None:
    """Run *commands*, at most *jobs* of them at the same time.

    If the wait is interrupted, e.g. by a signal, the commands that are running are asked to end, and waited for.

    Args:
        commands: Commands to run
        jobs: Number of commands run at the same time
        on_end: Called with the index and the outcome of each command, in their order, as soon as possible
        is_last: Called with the index of each command that ends, in any order and by several threads: if it is true, no
            other command is started, and *on_end* is not called for those left
        size: Called with the index of each command, by several threads, before its turn. Returns its size, e.g. its
            number of processors
        limit: Largest sum of the sizes of the commands running at the same time. A larger command runs alone
    """
    processes = _Processes(limit)

    def run(index: int) -> subprocess.CompletedProcess[str] | None:
        try:
            outcome = processes.run(index, commands[index], size(index))
            if outcome is not None and is_last(index):
                processes.start_no_other()
        finally:
            processes.end(index)
        return outcome

    with ThreadPoolExecutor(jobs) as pool:
        try:
            for index, outcome in enumerate(pool.map(run, range(len(commands)))):
                if outcome is not None:
                    on_end(index, outcome)
        finally:
            processes.stop()
