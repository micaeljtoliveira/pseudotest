"""Command-line interface for pseudotest-compare.

Runs the inputs of tests with two builds, and checks that they write the same files, e.g. to show that a refactoring
does not change any result.
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from pseudotest.build_comparator import BuildComparator
from pseudotest.cli_common import add_common_arguments, handle_errors, setup_logging
from pseudotest.cli_run import print_suite_summary
from pseudotest.config import check_writable, find_test_files, write_file
from pseudotest.exceptions import ExitCode, NoInputError
from pseudotest.formatting import Colors
from pseudotest.workers import run_commands

# Program of the processes that compare a test file each. The current directory is not searched for modules (-P).
_WORKER = [
    sys.executable,
    "-P",
    "-c",
    "import sys; from pseudotest.cli_compare import run_worker; run_worker(*sys.argv[1:])",
]


@dataclass
class _Outcome:
    """Outcome of the comparison of a test file.

    Attributes:
        path: Test file, as given on the command line or found in a directory
        exit_code: Exit code of its comparison
        inputs: Number of inputs that were compared, or None if an error stopped it or no input was selected
    """

    path: str
    exit_code: int
    inputs: int | None = None

    @property
    def unselected(self) -> bool:
        """Whether the ``--input`` option selects no input of the test file."""
        return self.inputs is None and self.exit_code == ExitCode.OK


def _compare_file(test_file: str, args: argparse.Namespace, prefix: str, colors: Colors) -> _Outcome:
    """Compare the builds on a test file, with the options of the command-line *args*.

    The messages of the errors start with *prefix*.
    """
    outcome = _Outcome(test_file, ExitCode.OK)

    def run() -> int:
        try:
            summary = BuildComparator(colors).run(
                test_file,
                args.baseline,
                args.candidate,
                masks_file=args.masks,
                preserve_workdir=args.preserve,
                timeout=args.timeout,
                report_file=args.report,
                inputs=args.inputs,
                streams=args.streams,
            )
        except NoInputError:
            # Only an error if the other test files have no such input either, see _check_selection()
            print("No input selected: skipping test")
            return ExitCode.OK
        outcome.inputs = len(summary.inputs)
        return summary.exit_code

    outcome.exit_code = handle_errors(run, args.verbose, prefix=prefix)
    return outcome


def run_worker(test_file: str, options: str, colors: str, outcome_file: str) -> None:
    """Compare the builds on one of several test files, in the process of a worker.

    Args:
        test_file: Test file
        options: Command-line arguments other than the test files, as JSON
        colors: Whether to use colors, as JSON
        outcome_file: File where the outcome is written, as JSON
    """
    args = argparse.Namespace(**json.loads(options))
    setup_logging(args.verbose)
    outcome = _compare_file(test_file, args, f"{test_file}: ", Colors(json.loads(colors)))
    Path(outcome_file).write_text(json.dumps(asdict(outcome)), encoding="utf-8")


def _compare_in_parallel(test_files: list[str], args: argparse.Namespace, colors: Colors) -> list[_Outcome]:
    """Compare the builds on several test files at the same time, showing and reporting them in their order."""
    outcomes: list[_Outcome] = []
    with tempfile.TemporaryDirectory(prefix="pseudotest_") as name:
        directory = Path(name)

        def files(index: int) -> tuple[Path, Path]:
            return directory / f"{index}.json", directory / f"{index}.yaml"

        def command(index: int, test_file: str) -> list[str]:
            outcome_file, report = files(index)
            # Each worker has its own report, so that they are not mixed
            options = vars(args) | {"report": str(report) if args.report else None}
            # The length of an argument is limited, and a suite can have many test files
            del options["test_files"]
            return [*_WORKER, test_file, json.dumps(options), json.dumps(colors.enabled), str(outcome_file)]

        def on_end(index: int, process: subprocess.CompletedProcess[str]) -> None:
            outcome_file, report = files(index)
            print(process.stdout, end="", flush=True)
            print(process.stderr, end="", file=sys.stderr, flush=True)
            if report.is_file():
                write_file(Path(args.report), report.read_text(encoding="utf-8"), "a")
            if outcome_file.is_file():
                outcomes.append(_Outcome(**json.loads(outcome_file.read_text(encoding="utf-8"))))
            else:
                logging.error(f"{test_files[index]}: internal error: its process ended with code {process.returncode}")
                outcomes.append(_Outcome(test_files[index], ExitCode.INTERNAL))

        run_commands([command(*item) for item in enumerate(test_files)], args.jobs, on_end)
    return outcomes


def _check_selection(outcomes: list[_Outcome], patterns: list[str]) -> None:
    """Make it an error if the *patterns* of the ``--input`` option select no input of any test file."""
    unselected = [outcome for outcome in outcomes if outcome.unselected]
    if unselected and not any(outcome.inputs for outcome in outcomes):
        logging.error(f"No input matches {' or '.join(map(repr, patterns))}")
        for outcome in unselected:
            outcome.exit_code = ExitCode.USAGE


def _compare_files(args: argparse.Namespace) -> int:
    """Compare the builds on all the test files, and return the exit code of the command."""
    test_files = find_test_files(args.test_files)
    if args.report:
        # The results of a long run would otherwise be lost
        check_writable(Path(args.report))
    colors = Colors()
    several = len(test_files) > 1
    if args.jobs > 1 and several:
        outcomes = _compare_in_parallel(test_files, args, colors)
    else:
        outcomes = [_compare_file(path, args, f"{path}: " if several else "", colors) for path in test_files]
    _check_selection(outcomes, args.inputs)
    if several:
        print_suite_summary([(outcome.path, outcome.exit_code) for outcome in outcomes], colors)
    # The most serious outcome has the largest exit code
    return max(outcome.exit_code for outcome in outcomes)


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
        "A test_file can also be a directory, of which every YAML file is run.",
    )
    add_common_arguments(
        argument_parser,
        timeout_flags=("-t", "--timeout"),
        report_flags=("-r", "--report"),
        directory=False,
        several_files=True,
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
    argument_parser.add_argument(
        "-j",
        "--jobs",
        type=_jobs,
        default=1,
        metavar="N",
        help="Number of test files run at the same time, or 0 for one per available processor (default: 1)",
    )
    args = argument_parser.parse_args(command_line_args)

    setup_logging(args.verbose)
    return handle_errors(lambda: _compare_files(args), args.verbose)
