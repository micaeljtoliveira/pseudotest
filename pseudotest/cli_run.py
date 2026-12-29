"""Command-line interface for pseudotest.

CLI argument parsing, logging configuration, and the ``main()`` entry point live here.  The actual test execution logic
is delegated to the runner module, and error handling is centralized around custom exceptions defined in the exceptions
module. This separation of concerns keeps the CLI code focused on user interaction and orchestration, while the core
logic remains testable and maintainable. The CLI supports extensibility through custom match handlers that can be
registered in the matchers module.
"""

import argparse
import io
import logging
import math
import signal
import sys
import threading
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from pseudotest._version import __version__
from pseudotest.config import check_writable
from pseudotest.config_updater import UpdateMode
from pseudotest.exceptions import CliError, ExitCode, Interrupted, NoInputError
from pseudotest.formatting import Colors, display_match_status, indent
from pseudotest.junit import TestFileResult, write_junit
from pseudotest.runner import PseudoTestRunner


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
    except (Exception, SystemExit) as e:
        # Nothing should exit by itself, e.g. a match handler, as the command could then succeed
        message = f"internal error: {'unexpected exit with code ' if isinstance(e, SystemExit) else ''}{e}"
        on_error(message)
        hint = "" if verbosity_level >= 2 else " (use -vv for the traceback)"
        _report_error(f"{prefix}{message}{hint}", verbosity_level)
        return ExitCode.INTERNAL


def _positive_number(text: str) -> float:
    """Return a positive number given on the command line, as an integer if possible."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not value > 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive number")
    return int(value) if value.is_integer() else value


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


def add_common_arguments(
    parser: argparse.ArgumentParser,
    *,
    timeout_flags: tuple[str, ...],
    report_flags: tuple[str, ...],
    directory: bool = True,
    several_files: bool = False,
) -> None:
    """Add the arguments shared by the commands to *parser*.

    The flags of the timeout and of the report differ between the commands, as ``-t`` and ``-r`` select the update mode
    of ``pseudotest-update``.

    Args:
        parser: Parser of the command
        timeout_flags: Flags of the timeout option
        report_flags: Flags of the report option
        directory: Whether to add the option giving the directory of the executables
        several_files: Whether the command accepts several test files, as a list
    """
    add_logging_arguments(parser)
    if several_files:
        parser.add_argument("test_files", nargs="+", metavar="test_file", help="YAML files describing the tests to run")
    else:
        parser.add_argument("test_file", help="YAML file describing the test to run")
    parser.add_argument(
        "-i",
        "--input",
        action="append",
        default=[],
        dest="inputs",
        metavar="PATTERN",
        help="Only run the inputs whose name matches PATTERN, e.g. 'water_*' (can be repeated)",
    )
    if directory:
        parser.add_argument("-D", "--directory", default=".", help="Directory containing the executables")
    parser.add_argument("-p", "--preserve", action="store_true", help="Preserve working directory after test")
    parser.add_argument(
        *timeout_flags,
        dest="timeout",
        type=_positive_number,
        default=600,
        help="Execution timeout of each input without its own 'Timeout', in seconds (default: 600, i.e., 10 minutes)",
    )
    parser.add_argument(
        *report_flags, dest="report", default=None, metavar="FILE", help="Append a YAML execution report to FILE"
    )


def run_test(
    test_file: str,
    args: argparse.Namespace,
    update_mode: UpdateMode | None = None,
    update_output: str | None = None,
    prefix: str = "",
) -> TestFileResult:
    """Run a test file with the options of the parsed command-line *args*.

    Args:
        test_file: Test file to run
        args: Command-line arguments, as added by :func:`add_common_arguments`
        update_mode: Update mode of ``pseudotest-update``
        update_output: Path where ``pseudotest-update`` writes the updated test file
        prefix: Start of the messages of the errors

    Returns:
        The outcome of the run, with the error that stopped it, if any. It has neither a summary nor an error if the
        ``--input`` option selects no input.
    """
    result = TestFileResult(test_file, ExitCode.OK)

    def run() -> int:
        try:
            result.summary = PseudoTestRunner().run(
                test_file,
                args.directory,
                preserve_workdir=args.preserve,
                timeout=args.timeout,
                report_file=args.report,
                update_mode=update_mode,
                update_output=update_output,
                inputs=args.inputs,
            )
        except NoInputError:
            # Only an error if the other test files have no such input either, see run_tests()
            print("No input selected: skipping test")
            return ExitCode.OK
        return result.summary.exit_code

    def set_error(message: str) -> None:
        result.error = message

    result.exit_code = handle_errors(run, args.verbose, set_error, prefix)
    return result


def run_tests(
    test_files: list[str],
    args: argparse.Namespace,
    update_mode: UpdateMode | None = None,
    update_output: str | None = None,
) -> list[TestFileResult]:
    """Run test files, see :func:`run_test`, and check that the patterns of the ``--input`` option select an input."""
    setup_logging(args.verbose)
    results = [
        run_test(test_file, args, update_mode, update_output, f"{test_file}: " if len(test_files) > 1 else "")
        for test_file in test_files
    ]
    unselected = [result for result in results if result.summary is None and result.error is None]
    if unselected and not any(result.summary and result.summary.inputs for result in results):
        message = f"No input matches {' or '.join(map(repr, args.inputs))}"
        logging.error(message)
        for result in unselected:
            result.error = message
            result.exit_code = ExitCode.USAGE
    return results


def print_suite_summary(results: list[tuple[str, int]], colors: Colors) -> None:
    """Print the outcome of each test file, given by its path and its exit code."""
    print("\nTest files:")
    for path, exit_code in results:
        display_match_status(path, exit_code == ExitCode.OK, indent_level=1, colors=colors)
    print(f"{indent(1)}Total test files  : {len(results):-5}")
    print(f"{indent(1)}Failed test files : {sum(exit_code != ExitCode.OK for _, exit_code in results):-5}")


def _check_report(file: Path) -> int:
    """Return the exit code of a run whose report can be written."""
    check_writable(file)
    return ExitCode.OK


def main(command_line_args: list[str] | None = None) -> int:
    """Main entry point for command line execution.

    Args:
        command_line_args: Command line arguments (defaults to sys.argv)

    Returns:
        Exit code for the process
    """
    argument_parser = argparse.ArgumentParser(
        prog="pseudotest",
        description="Regression testing utility for scientific software",
    )
    add_common_arguments(
        argument_parser, timeout_flags=("-t", "--timeout"), report_flags=("-r", "--report"), several_files=True
    )
    argument_parser.add_argument(
        "--junit", default=None, metavar="FILE", help="Write a JUnit XML report of all the test files to FILE"
    )
    args = argument_parser.parse_args(command_line_args)

    if args.junit:
        setup_logging(args.verbose)
        # The results of a long run would otherwise be lost
        if exit_code := handle_errors(lambda: _check_report(Path(args.junit)), args.verbose):
            return exit_code
    results = run_tests(args.test_files, args)
    if len(results) > 1:
        print_suite_summary([(result.path, result.exit_code) for result in results], Colors())
    # The most serious outcome has the largest exit code
    exit_code = max(result.exit_code for result in results)
    if args.junit:
        exit_code = max(exit_code, handle_errors(lambda: write_junit(Path(args.junit), results), args.verbose))
    return exit_code
