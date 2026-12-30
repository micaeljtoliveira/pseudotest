"""Runs of the test files given on the command line, one after the other or at the same time.

All the commands that run tests use :func:`run_suite`, with a function that runs one of the test files. With ``--jobs``,
this function is called in a process for each test file, see :mod:`pseudotest.workers`.
"""

import argparse
import importlib
import json
import logging
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from pseudotest.build_comparator import ComparisonSummary
from pseudotest.cli_common import handle_errors, setup_logging
from pseudotest.config import TestConfig, check_writable, find_test_files, write_file
from pseudotest.exceptions import ExitCode, NoInputError
from pseudotest.formatting import Colors, Console
from pseudotest.junit import TestFileResult, suite_xml, write_junit
from pseudotest.results import RunSummary
from pseudotest.workers import run_commands

# Function running a test file with the options of the command line. It must be defined at the top level of a module.
FileRunner = Callable[[str, argparse.Namespace, Colors], RunSummary | ComparisonSummary]

# Program of the processes that run a test file each. The current directory is not searched for modules (-P), but the
# package must be the one that is running, e.g. in a source tree that is not the installed version.
_WORKER = [
    sys.executable,
    "-P",
    "-c",
    "import sys; root = sys.argv.pop(1); root in sys.path or sys.path.insert(0, root); "
    "from pseudotest.suite import run_worker; run_worker(*sys.argv[1:])",
    # As it is in sys.path, i.e. with its symbolic links
    str(Path(__file__).absolute().parents[1]),
]


def _run_file(
    run_test: FileRunner, test_file: str, args: argparse.Namespace, prefix: str, colors: Colors
) -> TestFileResult:
    """Run a test file and return its outcome. The messages of the errors start with *prefix*."""
    result = TestFileResult(test_file, ExitCode.OK)

    def run() -> int:
        try:
            summary = run_test(test_file, args, colors)
        except NoInputError:
            # Only an error if the other test files have no such input either, see _check_selection()
            Console(colors, args.quiet).info("No input selected: skipping test")
            result.skipped = True
            return ExitCode.OK
        result.inputs = len(summary.inputs)
        result.skipped = not summary.enabled
        if args.junit:
            result.suite = suite_xml(test_file, summary)
        return summary.exit_code

    def set_error(message: str) -> None:
        result.error = message

    result.exit_code = handle_errors(run, args.verbose, set_error, prefix)
    return result


def run_worker(function: str, test_file: str, options: str, colors: str, result_file: str) -> None:
    """Run one of several test files, in the process of a worker.

    Args:
        function: Module and name of the function running the test file, separated by a colon
        test_file: Test file
        options: Command-line arguments other than the test files, as JSON
        colors: Whether to use colors, as JSON
        result_file: File where the outcome is written, as JSON
    """
    module, _, name = function.partition(":")
    run_test = getattr(importlib.import_module(module), name)
    args = argparse.Namespace(**json.loads(options))
    setup_logging(args.verbose)
    result = _run_file(run_test, test_file, args, f"{test_file}: ", Colors(json.loads(colors)))
    Path(result_file).write_text(json.dumps(asdict(result)), encoding="utf-8")


def _run_in_parallel(
    run_test: FileRunner, test_files: list[str], args: argparse.Namespace, colors: Colors
) -> list[TestFileResult]:
    """Run several test files at the same time, showing and reporting them in their order."""
    results: list[TestFileResult] = []
    with tempfile.TemporaryDirectory(prefix="pseudotest_") as name:
        directory = Path(name)

        def files(index: int) -> tuple[Path, Path]:
            return directory / f"{index}.json", directory / f"{index}.yaml"

        def command(index: int, test_file: str) -> list[str]:
            result_file, report = files(index)
            # Each worker has its own report, so that they are not mixed
            options = vars(args) | {"report": str(report) if args.report else None}
            # The length of an argument is limited, and a suite can have many test files
            del options["test_files"]
            function = f"{run_test.__module__}:{run_test.__name__}"
            return [*_WORKER, function, test_file, json.dumps(options), json.dumps(colors.enabled), str(result_file)]

        def on_end(index: int, process: subprocess.CompletedProcess[str]) -> None:
            result_file, report = files(index)
            print(process.stdout, end="", flush=True)
            print(process.stderr, end="", file=sys.stderr, flush=True)
            if report.is_file():
                write_file(Path(args.report), report.read_text(encoding="utf-8"), "a")
            if result_file.is_file():
                results.append(TestFileResult(**json.loads(result_file.read_text(encoding="utf-8"))))
            else:
                message = f"internal error: its process ended with code {process.returncode}"
                logging.error(f"{test_files[index]}: {message}")
                results.append(TestFileResult(test_files[index], ExitCode.INTERNAL, error=message))

        run_commands([command(*item) for item in enumerate(test_files)], args.jobs, on_end)
    return results


def _check_selection(results: list[TestFileResult], patterns: list[str], labels: list[str]) -> None:
    """Make it an error if the *patterns* and the *labels* of the options select no input of any test file."""
    unselected = [result for result in results if result.unselected]
    # The inputs of a disabled test, which has 0, are unknown, but not its labels
    if unselected and not any(result.inputs if patterns else result.inputs is not None for result in results):
        conditions = [f"matches {' or '.join(map(repr, patterns))}"] if patterns else []
        if labels:
            conditions.append(f"is in a test file with the label {' or '.join(map(repr, labels))}")
        message = f"No input {' and '.join(conditions)}"
        logging.error(message)
        for result in unselected:
            result.error = message
            result.exit_code = ExitCode.USAGE
            result.skipped = False


def _print_summary(results: list[TestFileResult], console: Console) -> None:
    """Print the outcome of each test file."""
    failed = sum(result.exit_code != ExitCode.OK for result in results)
    write = console.show if failed else console.info
    write("\nTest files:")
    for result in results:
        if result.skipped:
            console.skipped(result.path, 1)
        else:
            console.status(result.path, result.exit_code == ExitCode.OK, 1)
    write(f"Total test files  : {len(results):-5}", 1)
    write(f"Skipped test files: {sum(result.skipped for result in results):-5}", 1)
    write(f"Failed test files : {failed:-5}", 1)


def _run_files(run_test: FileRunner, args: argparse.Namespace, check_first: bool) -> int:
    """Run all the test files, and return the exit code of the command."""
    test_files = find_test_files(args.test_files)
    for path in args.test_files if check_first and len(args.test_files) > 1 else []:
        if not Path(path).is_dir():
            TestConfig().load(Path(path))
    for file in (args.report, args.junit):
        if file:
            # The results of a long run would otherwise be lost
            check_writable(Path(file))
    colors = Colors({"always": True, "never": False}.get(args.color))
    several = len(test_files) > 1
    if args.jobs > 1 and several:
        results = _run_in_parallel(run_test, test_files, args, colors)
    else:
        results = [_run_file(run_test, path, args, f"{path}: " if several else "", colors) for path in test_files]
    _check_selection(results, args.inputs, args.labels)
    if several:
        _print_summary(results, Console(colors, args.quiet))
    if args.junit:
        write_junit(Path(args.junit), results)
    # The most serious outcome has the largest exit code
    return max(result.exit_code for result in results)


def run_suite(run_test: FileRunner, args: argparse.Namespace, check_first: bool = False) -> int:
    """Run the test files given on the command line.

    Args:
        run_test: Function running a test file
        args: Command-line arguments, as added by :func:`~pseudotest.cli_common.add_common_arguments`
        check_first: Whether to run nothing if one of the arguments is not a test file

    Returns:
        Exit code for the process
    """
    setup_logging(args.verbose)

    def run() -> int:
        exit_code = _run_files(run_test, args, check_first)
        if sys.stdout is not None:
            # A closed pipe is found here, and not when Python ends
            sys.stdout.flush()
        return exit_code

    return handle_errors(run, args.verbose)
