"""Command-line interface for pseudotest-record.

Writes a record of the outputs of a baseline from the reports of ``pseudotest-compare``, and checks that later reports
have the same outputs, so that a change of the results over many small steps is noticed.
"""

import argparse
import logging
from pathlib import Path

from pseudotest.baseline_record import load_record, parse_values, read_reports
from pseudotest.cli_common import add_logging_arguments, handle_errors, setup_logging
from pseudotest.config import write_file
from pseudotest.exceptions import ExitCode


def _write(args: argparse.Namespace) -> int:
    """Write the record of the reports, unless the baseline failed."""
    record, failures = read_reports(map(Path, args.reports), parse_values(args.values))
    if failures:
        print(*failures, sep="\n")
        print(f"Record not written: {len(failures)} inputs did not end as expected")
        return ExitCode.TEST_FAILURE
    write_file(Path(args.record), record.to_toml())
    logging.info(f"Record written to {args.record}")
    return ExitCode.OK


def _check(args: argparse.Namespace) -> int:
    """Compare the reports with the record, and print the differences."""
    values = parse_values(args.values)
    record = load_record(Path(args.record))
    current, failures = read_reports(map(Path, args.reports), values)
    differences = failures + record.differences(current)
    for difference in differences:
        print(difference)
    print(f"{len(record.hashes)} test files in the record, {len(differences)} differences")
    return ExitCode.TEST_FAILURE if differences else ExitCode.OK


def main(command_line_args: list[str] | None = None) -> int:
    """Entry point for the ``pseudotest-record`` command.

    Args:
        command_line_args: Command line arguments (defaults to sys.argv).

    Returns:
        Exit code for the process.
    """
    argument_parser = argparse.ArgumentParser(
        prog="pseudotest-record",
        description="Keep a record of the outputs of the baseline of pseudotest-compare, and check it",
    )
    add_logging_arguments(argument_parser)
    commands = argument_parser.add_subparsers(required=True, metavar="COMMAND")
    for name, function, text in (
        ("write", _write, "Write the record of the outputs in the reports, replacing it"),
        ("check", _check, "Check that the outputs in the reports are those of the record"),
    ):
        parser = commands.add_parser(name, help=text, description=text)
        parser.set_defaults(function=function)
        parser.add_argument("record", help="Record of the baseline, a TOML file")
        parser.add_argument("reports", nargs="+", metavar="report", help="Reports of pseudotest-compare")
        parser.add_argument(
            "-k",
            "--key",
            action="append",
            default=[],
            dest="values",
            metavar="KEY=VALUE",
            help="Value describing the baseline, e.g. 'commit=0c2b68b' (can be repeated)",
        )
    args = argument_parser.parse_args(command_line_args)

    setup_logging(args.verbose)
    return handle_errors(lambda: args.function(args), args.verbose)
