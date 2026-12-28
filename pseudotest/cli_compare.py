"""Command-line interface for pseudotest-compare.

Runs the inputs of a test with two builds, and checks that they write the same files, e.g. to show that a refactoring
does not change any result.
"""

import argparse

from pseudotest.build_comparator import BuildComparator
from pseudotest.cli_run import add_common_arguments, handle_errors, setup_logging


def main(command_line_args: list[str] | None = None) -> int:
    """Entry point for the ``pseudotest-compare`` command.

    Args:
        command_line_args: Command line arguments (defaults to sys.argv).

    Returns:
        Exit code for the process.
    """
    argument_parser = argparse.ArgumentParser(
        prog="pseudotest-compare",
        description="Run a test with two builds and check that their output files are identical",
    )
    add_common_arguments(
        argument_parser, timeout_flags=("-t", "--timeout"), report_flags=("-r", "--report"), directory=False
    )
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
    args = argument_parser.parse_args(command_line_args)

    setup_logging(args.verbose)
    comparator = BuildComparator()
    return handle_errors(
        lambda: (
            comparator.run(
                args.test_file,
                args.baseline,
                args.candidate,
                masks_file=args.masks,
                preserve_workdir=args.preserve,
                timeout=args.timeout,
                report_file=args.report,
                inputs=args.inputs,
                streams=args.streams,
            ).exit_code
        ),
        args.verbose,
    )
