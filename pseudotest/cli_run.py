"""Command-line interface for pseudotest.

Runs test files with :class:`~pseudotest.runner.PseudoTestRunner`, for ``pseudotest-update`` too, and gives the outcome
of all of them.
"""

import argparse
import logging
from pathlib import Path

from pseudotest.cli_common import add_common_arguments, handle_errors, setup_logging
from pseudotest.config import check_writable
from pseudotest.config_updater import UpdateMode
from pseudotest.exceptions import ExitCode, NoInputError
from pseudotest.formatting import Colors, display_match_status, indent
from pseudotest.junit import TestFileResult, write_junit
from pseudotest.runner import PseudoTestRunner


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
