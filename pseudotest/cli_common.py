"""What the command-line interfaces share: their options, the logging, and the exit codes of the errors."""

import argparse
import io
import logging
import math
import os
import signal
import sys
import threading
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from pseudotest._version import __version__
from pseudotest.exceptions import CliError, ExitCode, Interrupted


def setup_logging(verbosity_level: int) -> None:
    """Configure logging based on verbosity level, and the output of the characters that the terminal does not have.

    Args:
        verbosity_level: 0=WARNING, 1=INFO, 2+=DEBUG
    """
    if verbosity_level == 0:
        level = logging.WARNING
    elif verbosity_level == 1:
        level = logging.INFO
    else:
        level = logging.DEBUG

    logging.basicConfig(
        level=level,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")


def _report_error(message: str, verbosity_level: int) -> None:
    """Log *message* and, at the highest verbosity level, the traceback of the exception being handled."""
    logging.error(message)
    if verbosity_level >= 2:
        traceback.print_exc()


@contextmanager
def _stopped_by_signals() -> Iterator[None]:
    """Make the requests to end the command, e.g. of a cancelled job, stop the executable that is running too.

    By default, they end the command at once, and its executable, which is not in its process group, goes on.
    """

    def stop(number: int, _frame: object) -> None:
        # The exit code that a shell gives to a command ended by a signal
        raise Interrupted(128 + number)

    in_main_thread = threading.current_thread() is threading.main_thread()
    # A signal can be ignored on purpose, e.g. by nohup
    signals = [s for s in (signal.SIGTERM, signal.SIGHUP) if in_main_thread and signal.getsignal(s) == signal.SIG_DFL]
    for number in signals:
        signal.signal(number, stop)
    try:
        yield
    finally:
        for number in signals:
            signal.signal(number, signal.SIG_DFL)


def handle_errors(
    run: Callable[[], int],
    verbosity_level: int,
    on_error: Callable[[str], None] = lambda message: None,
    prefix: str = "",
) -> int:
    """Call *run* and turn the exceptions it raises into exit codes.

    User errors (:class:`CliError`) are reported in one line with their own exit code; any other exception is an
    internal error. The traceback is shown with ``-vv``.

    Args:
        run: Callable running the tests and returning the exit code
        verbosity_level: 0=WARNING, 1=INFO, 2+=DEBUG
        on_error: Called with the message of the error, if any
        prefix: Start of the logged messages, e.g. the test file

    Returns:
        Exit code for the process
    """
    try:
        with _stopped_by_signals():
            return run()
    except CliError as e:
        on_error(str(e))
        _report_error(f"{prefix}{e}", verbosity_level)
        return e.exit_code
    except Interrupted:
        raise
    except KeyboardInterrupt:
        # The next test files are not run either
        logging.error("Interrupted")
        raise Interrupted(128 + signal.SIGINT) from None
    except BrokenPipeError:
        # Nobody reads the output any more, e.g. that of 'head', so Python must not write the rest of it when it ends
        with open(os.devnull, "w") as null:  # noqa: PTH123
            os.dup2(null.fileno(), sys.stdout.fileno())
        raise Interrupted(128 + signal.SIGPIPE) from None
    except (Exception, SystemExit) as e:
        # Nothing should exit by itself, e.g. a match handler, as the command could then succeed
        message = f"internal error: {'unexpected exit with code ' if isinstance(e, SystemExit) else ''}{e}"
        on_error(message)
        hint = "" if verbosity_level >= 2 else " (use -vv for the traceback)"
        _report_error(f"{prefix}{message}{hint}", verbosity_level)
        return ExitCode.INTERNAL


def positive_number(text: str) -> float:
    """Return a positive number given on the command line, as an integer if possible."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not value > 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive number")
    return int(value) if value.is_integer() else value


def _positive_integer(text: str) -> int:
    """Return a positive integer given on the command line."""
    if not text.isdecimal() or int(text) == 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive integer")
    return int(text)


def _jobs(text: str) -> int:
    """Return the number of jobs given on the command line, 0 being one per processor."""
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive integer or 0")
    return int(text) or _available_processors()


def _available_processors() -> int:
    """Return the number of processors that the command can use, which a batch system can restrict."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1  # e.g. on macOS


def add_logging_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the options of all the commands to *parser*: the version and the verbosity."""
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase verbosity (-v for INFO, -vv for DEBUG)",
    )


def add_failed_argument(parser: argparse.ArgumentParser) -> None:
    """Add the option running the failures of a report again to *parser*."""
    parser.add_argument(
        "--failed",
        default=None,
        metavar="REPORT",
        help="Do not run the inputs that passed the last time that they are in the YAML report REPORT",
    )
    # In the reports that this option can read
    parser.set_defaults(reports_unfinished=True)


def add_fail_fast_argument(parser: argparse.ArgumentParser) -> None:
    """Add the option stopping at the first failure to *parser*."""
    parser.add_argument(
        "-x", "--fail-fast", action="store_true", help="Do not run anything else after the first failure"
    )


def add_common_arguments(
    parser: argparse.ArgumentParser,
    *,
    timeout_flags: tuple[str, ...],
    report_flags: tuple[str, ...],
    directory: bool = True,
) -> None:
    """Add the arguments shared by the commands that run tests to *parser*, see :mod:`pseudotest.suite`.

    The flags of the timeout and of the report differ between the commands, as ``-t`` and ``-r`` select the update mode
    of ``pseudotest-update``.

    Args:
        parser: Parser of the command
        timeout_flags: Flags of the timeout option
        report_flags: Flags of the report option
        directory: Whether to add the option giving the directory of the executables
    """
    add_logging_arguments(parser)
    # Those that only some commands have
    parser.set_defaults(failed=None, fail_fast=False, matches=[], tolerance_factor=1, reports_unfinished=False)
    parser.add_argument("test_files", nargs="+", metavar="test_file", help="YAML files describing the tests to run")
    parser.add_argument(
        "-i",
        "--input",
        action="append",
        default=[],
        dest="inputs",
        metavar="PATTERN",
        help="Only run the inputs whose name matches PATTERN, e.g. 'water_*', and those they need (can be repeated)",
    )
    parser.add_argument(
        "--label",
        action="append",
        default=[],
        dest="labels",
        metavar="LABEL",
        help="Only run the test files that have LABEL in their 'Labels' (can be repeated, for any of the labels)",
    )
    parser.add_argument(
        "--exclude-label",
        action="append",
        default=[],
        dest="excluded_labels",
        metavar="LABEL",
        help="Do not run the test files that have LABEL in their 'Labels' (can be repeated, for any of the labels)",
    )
    if directory:
        parser.add_argument(
            "-D",
            "--directory",
            default=None,
            help="Directory containing the executables (default: the current one, and then those of PATH)",
        )
    parser.add_argument("-p", "--preserve", action="store_true", help="Preserve working directory after test")
    parser.add_argument(
        "--preserve-failed",
        default=None,
        metavar="DIR",
        help="Move the working directories of the test files that fail to DIR, under the paths of the test files",
    )
    parser.add_argument(
        *timeout_flags,
        dest="timeout",
        type=positive_number,
        default=600,
        help="Execution timeout of each input without its own 'Timeout', in seconds (default: 600, i.e., 10 minutes)",
    )
    parser.add_argument(
        "--timeout-factor",
        type=positive_number,
        default=1,
        metavar="FACTOR",
        help="Multiply all the timeouts, including the 'Timeout' of the inputs, e.g. for a slow machine (default: 1)",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=_jobs,
        default=1,
        metavar="N",
        help="Number of test files run at the same time, or 0 for one per available processor (default: 1)",
    )
    parser.add_argument(
        "--max-processors",
        type=_positive_integer,
        default=None,
        metavar="N",
        help="With --jobs and MPIEXEC, only start a test file if its 'Processors' and those of the others fit in N",
    )
    parser.add_argument(
        *report_flags, dest="report", default=None, metavar="FILE", help="Append a YAML execution report to FILE"
    )
    parser.add_argument(
        "--durations", type=_positive_integer, default=0, metavar="N", help="List the N slowest inputs at the end"
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="Only show the failures, and the summary if there are some"
    )
    parser.add_argument(
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Use colors: 'auto' if the output is a terminal, unless NO_COLOR or FORCE_COLOR is set (default: auto)",
    )
    parser.add_argument(
        "--junit", default=None, metavar="FILE", help="Write a JUnit XML report of all the test files to FILE"
    )
