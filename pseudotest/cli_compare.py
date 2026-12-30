"""Command-line interface for pseudotest-compare.

Runs the inputs of tests with two builds, and checks that they write the same files, e.g. to show that a refactoring
does not change any result.
"""

import argparse

from pseudotest.build_comparator import BuildComparator, ComparisonSummary
from pseudotest.cli_common import add_common_arguments, add_fail_fast_argument
from pseudotest.formatting import Colors
from pseudotest.suite import run_suite


def compare_builds(test_file: str, args: argparse.Namespace, colors: Colors) -> ComparisonSummary:
    """Compare the builds on a test file, with the options of the command-line *args*."""
    return BuildComparator(colors, args.timeout_factor, args.quiet).run(
        test_file,
        args.baseline,
        args.candidate,
        masks_file=args.masks,
        preserve_workdir=args.preserve,
        timeout=args.timeout,
        report_file=args.report,
        inputs=args.inputs,
        streams=args.streams,
        labels=args.labels,
        excluded_labels=args.excluded_labels,
        fail_fast=args.fail_fast,
        preserve_failed=args.preserve_failed,
    )


def main(command_line_args: list[str] | None = None) -> int:
    """Entry point for the ``pseudotest-compare`` command.

    Args:
        command_line_args: Command line arguments (defaults to sys.argv).

    Returns:
        Exit code for the process.
    """
    argument_parser = argparse.ArgumentParser(
        prog="pseudotest-compare",
        description="Run tests with two builds and check that their output files are identical. "
        "A test_file can also be a directory, of which the test files are run.",
    )
    add_common_arguments(
        argument_parser,
        timeout_flags=("-t", "--timeout"),
        report_flags=("-r", "--report"),
        directory=False,
    )
    add_fail_fast_argument(argument_parser)
    argument_parser.add_argument(
        "-b", "--baseline", required=True, metavar="DIR", help="Directory containing the executables of the baseline"
    )
    argument_parser.add_argument(
        "-c", "--candidate", required=True, metavar="DIR", help="Directory containing the executables of the candidate"
    )
    argument_parser.add_argument(
        "-m", "--masks", default=None, metavar="FILE", help="YAML file describing the text to ignore in the files"
    )
    argument_parser.add_argument(
        "-s", "--streams", action="store_true", help="Compare the standard output and error of the executables too"
    )
    return run_suite(compare_builds, argument_parser.parse_args(command_line_args))
