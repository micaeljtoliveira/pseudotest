"""Command-line interface for pseudotest.

Runs test files with :class:`~pseudotest.runner.PseudoTestRunner`, for ``pseudotest-update`` too.
"""

import argparse

from pseudotest.cli_common import add_common_arguments
from pseudotest.executor import TestExecutor
from pseudotest.formatting import Colors
from pseudotest.results import RunSummary
from pseudotest.runner import PseudoTestRunner
from pseudotest.suite import run_suite


def run_test(test_file: str, args: argparse.Namespace, colors: Colors) -> RunSummary:
    """Run a test file with the options of the command-line *args*, of ``pseudotest`` or ``pseudotest-update``."""
    return PseudoTestRunner(colors, quiet=args.quiet, executor=TestExecutor(timeout_factor=args.timeout_factor)).run(
        test_file,
        args.directory,
        preserve_workdir=args.preserve,
        timeout=args.timeout,
        report_file=args.report,
        update_mode=args.update_mode,
        update_output=args.output,
        inputs=args.inputs,
        check_only=args.check,
        labels=args.labels,
        dry_run=args.dry_run,
    )


def main(command_line_args: list[str] | None = None) -> int:
    """Main entry point for command line execution.

    Args:
        command_line_args: Command line arguments (defaults to sys.argv)

    Returns:
        Exit code for the process
    """
    argument_parser = argparse.ArgumentParser(
        prog="pseudotest",
        description="Regression testing utility for scientific software. "
        "A test_file can also be a directory, of which the test files are run.",
    )
    add_common_arguments(argument_parser, timeout_flags=("-t", "--timeout"), report_flags=("-r", "--report"))
    argument_parser.add_argument(
        "--check",
        action="store_true",
        help="Only check the test files and the files they use, without any executable",
    )
    argument_parser.set_defaults(update_mode=None, dry_run=False, output=None)
    args = argument_parser.parse_args(command_line_args)
    if args.check and (args.report or args.junit):
        argument_parser.error("--check cannot be used with a report, as there are no results")
    return run_suite(run_test, args)
