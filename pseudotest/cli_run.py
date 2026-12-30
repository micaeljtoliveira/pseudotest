"""Command-line interface for pseudotest.

Runs test files with :class:`~pseudotest.runner.PseudoTestRunner`, for ``pseudotest-update`` too.
"""

import argparse
from pathlib import Path

from pseudotest.cli_common import add_common_arguments, add_fail_fast_argument, add_failed_argument, positive_number
from pseudotest.config import TestConfig
from pseudotest.exceptions import NoInputError
from pseudotest.executor import TestExecutor
from pseudotest.formatting import Colors, Console
from pseudotest.preparation import Selection, open_test
from pseudotest.results import InputResult, RunSummary
from pseudotest.runner import PseudoTestRunner
from pseudotest.suite import run_suite


def run_test(test_file: str, args: argparse.Namespace, colors: Colors) -> RunSummary:
    """Run a test file with the options of the command-line *args*, of ``pseudotest`` or ``pseudotest-update``."""
    runner = PseudoTestRunner(colors, quiet=args.quiet, executor=TestExecutor(timeout_factor=args.timeout_factor))
    try:
        return runner.run(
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
            excluded_labels=args.excluded_labels,
            passed_inputs=args.passed,
            fail_fast=args.fail_fast,
            matches=args.matches,
            tolerance_factor=args.tolerance_factor,
            preserve_failed=args.preserve_failed,
        )
    except NoInputError as e:
        if e.matching and args.output and not args.dry_run:
            # There is nothing to update, but the file is always written
            test_config = TestConfig()
            test_config.load(Path(test_file))
            test_config.save(Path(args.output))
        raise


def list_inputs(test_file: str, args: argparse.Namespace, colors: Colors) -> RunSummary:
    """Print the inputs of a test file that the options select, without running anything."""
    selection = Selection(args.inputs, args.labels, args.excluded_labels, args.passed)
    console = Console(colors, quiet=True)
    test_config = open_test(Path(test_file), [], console, selection)
    reason = test_config.disabled_reason()
    names = []
    if reason is None:
        test_config.validate()
        names = test_config.select_inputs(selection.patterns, passed=selection.passed_inputs)
    labels = f" [{', '.join(test_config.settings['Labels'])}]" if test_config.settings.get("Labels") else ""
    console = Console(colors)
    console.show(f"{test_file}: {test_config.name}{labels}{f' ({reason})' if reason else ''}")
    for name in names:
        disabled = test_config.disabled_reason(name)
        console.show(f"{name}{f' ({disabled})' if disabled else ''}", 1)
    return RunSummary(test_config.name, enabled=reason is None, inputs=[InputResult(name) for name in names])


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
        "--tolerance-factor",
        type=positive_number,
        default=1,
        metavar="FACTOR",
        help="Multiply all the tolerances, e.g. for a build in single precision (default: 1)",
    )
    add_failed_argument(argument_parser)
    add_fail_fast_argument(argument_parser)
    modes = argument_parser.add_mutually_exclusive_group()
    modes.add_argument("--list", action="store_true", help="Only list the selected inputs of the test files")
    modes.add_argument(
        "--check",
        action="store_true",
        help="Only check the test files and the files they use, without any executable",
    )
    argument_parser.set_defaults(update_mode=None, dry_run=False, output=None)
    args = argument_parser.parse_args(command_line_args)
    if (args.check or args.list) and (args.report or args.junit or args.durations):
        option = "--check" if args.check else "--list"
        argument_parser.error(f"{option} cannot be used with a report or --durations, as there are no results")
    if args.list:
        # Only the list itself is shown, unless there is an error
        args.quiet, args.jobs = True, 1
    return run_suite(list_inputs if args.list else run_test, args)
