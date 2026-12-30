"""Runs of the test files given on the command line, one after the other or at the same time.

All the commands that run tests use :func:`run_suite`, with a function that runs one of the test files. With ``--jobs``,
this function is called in a process for each test file, see :mod:`pseudotest.workers`.
"""

import argparse
import importlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import asdict
from operator import itemgetter
from pathlib import Path

from pseudotest.build_comparator import ComparisonSummary
from pseudotest.cli_common import handle_errors, setup_logging
from pseudotest.config import TestConfig, check_writable, find_test_files, write_file
from pseudotest.exceptions import ExitCode, NoInputError, UsageError
from pseudotest.failures import passed_inputs
from pseudotest.formatting import Colors, Console
from pseudotest.junit import TestFileResult, suite_xml, write_junit
from pseudotest.report import append_report
from pseudotest.results import STOPPED, RunSummary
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
        except NoInputError as e:
            # Only an error if the other test files have no such input either, see _check_selection()
            result.skip_reason = str(e) if e.matching else "No input selected"
            Console(colors, args.quiet).info(f"{result.skip_reason}: skipping test")
            result.inputs = e.matching or None
            result.skipped = True
            return ExitCode.OK
        result.inputs = len(summary.inputs)
        result.skipped = not summary.enabled
        # Those that did not run took no time
        result.durations = {item.name: item.elapsed for item in summary.inputs if item.elapsed}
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
        options: File with the command-line arguments other than the test files, as JSON
        colors: Whether to use colors, as JSON
        result_file: File where the outcome is written, as JSON
    """
    module, _, name = function.partition(":")
    run_test = getattr(importlib.import_module(module), name)
    args = argparse.Namespace(**json.loads(Path(options).read_text(encoding="utf-8")))
    setup_logging(args.verbose)
    result = _run_file(run_test, test_file, args, f"{test_file}: ", Colors(json.loads(colors)))
    Path(result_file).write_text(json.dumps(asdict(result)), encoding="utf-8")


def _run_in_parallel(
    run_test: FileRunner, results: list[TestFileResult], args: argparse.Namespace, colors: Colors
) -> None:
    """Run several test files at the same time, showing and reporting them in their order."""
    test_files = [result.path for result in results]
    with tempfile.TemporaryDirectory(prefix="pseudotest_") as name:
        directory = Path(name)

        def files(index: int) -> tuple[Path, Path]:
            return directory / f"{index}.json", directory / f"{index}.yaml"

        def command(index: int, test_file: str) -> list[str]:
            result_file, report = files(index)
            # Each worker has its own report, so that they are not mixed
            options = vars(_file_options(args, test_file)) | {"report": str(report) if args.report else None}
            del options["test_files"]
            # The length of an argument is limited, and many inputs can already have passed
            options_file = directory / f"{index}-options.json"
            options_file.write_text(json.dumps(options), encoding="utf-8")
            function = f"{run_test.__module__}:{run_test.__name__}"
            return [*_WORKER, function, test_file, str(options_file), json.dumps(colors.enabled), str(result_file)]

        def on_end(index: int, process: subprocess.CompletedProcess[str]) -> None:
            result_file, report = files(index)
            print(process.stdout, end="", flush=True)
            print(process.stderr, end="", file=sys.stderr, flush=True)
            if report.is_file():
                write_file(Path(args.report), report.read_text(encoding="utf-8"), "a")
            if result_file.is_file():
                results[index] = _load_result(result_file)
            else:
                message = f"internal error: its process ended with code {process.returncode}"
                logging.error(f"{test_files[index]}: {message}")
                results[index] = TestFileResult(test_files[index], ExitCode.INTERNAL, error=message)

        def is_last(index: int) -> bool:
            result_file, _ = files(index)
            return args.fail_fast and not (result_file.is_file() and _load_result(result_file).exit_code == ExitCode.OK)

        commands = [command(*item) for item in enumerate(test_files)]
        # The YAML reader is not made for several threads
        lock = threading.Lock()

        def size(index: int) -> int:
            with lock:
                return _processors(test_files[index], _file_options(args, test_files[index]))

        if args.max_processors:
            run_commands(commands, args.jobs, on_end, is_last, size, args.max_processors)
        else:
            run_commands(commands, args.jobs, on_end, is_last)


def _processors(test_file: str, args: argparse.Namespace) -> int:
    """Return the largest number of processors used by the selected inputs of a test file, which run in turn."""
    if not os.environ.get("MPIEXEC"):
        return 1
    test_config = TestConfig()
    try:
        test_config.load(Path(test_file))
        test_config.check_labels(args.labels, args.excluded_labels)
        if not test_config.enabled:
            return 1
        test_config.validate()
        names = test_config.select_inputs(args.inputs, passed=args.passed)
    except UsageError:
        # Its process reports the error, or that nothing is selected
        return 1
    return max(
        (test_config.input_scope(name).get("Processors", 1) for name in names if not test_config.disabled_reason(name)),
        default=1,
    )


def _run_in_turn(run_test: FileRunner, results: list[TestFileResult], args: argparse.Namespace, colors: Colors) -> None:
    """Run the test files one after the other."""
    for index, path in enumerate([result.path for result in results]):
        prefix = f"{path}: " if len(results) > 1 else ""
        results[index] = _run_file(run_test, path, _file_options(args, path), prefix, colors)
        if args.fail_fast and results[index].exit_code != ExitCode.OK:
            return


def _report_unfinished(results: list[TestFileResult], report: str) -> None:
    """Add the test files without results to the report, so that --failed does not use older results for them."""
    for result in results:
        if result.stopped or result.error is not None:
            reason = result.error or "Not run to the end"
            append_report(report, {result.path.removeprefix("./"): {"reason": reason}})


def _load_result(file: Path) -> TestFileResult:
    """Return the outcome written by a worker."""
    return TestFileResult(**json.loads(file.read_text(encoding="utf-8")))


def _file_options(args: argparse.Namespace, test_file: str) -> argparse.Namespace:
    """Return the options of a test file, which only have its own inputs that already passed."""
    # As in the reports
    passed = args.passed.get(test_file.removeprefix("./"), [])
    return argparse.Namespace(**(vars(args) | {"passed": passed}))


def _check_selection(results: list[TestFileResult], args: argparse.Namespace) -> None:
    """Make it an error if the options select no input of any test file."""
    if args.fail_fast and any(result.stopped or result.error is not None for result in results):
        # The other test files could have such an input
        return
    unselected = [result for result in results if result.unselected]
    # The inputs of a disabled test, which has 0, are unknown, but not its labels
    if unselected and not any(
        result.inputs if args.inputs or args.matches else result.inputs is not None for result in results
    ):
        options = {
            "matches": args.inputs,
            "has a match called": args.matches,
            "is in a test file with the label": args.labels,
            "is in a test file without the label": args.excluded_labels,
        }
        conditions = [f"{text} {' or '.join(map(repr, values))}" for text, values in options.items() if values]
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


def _print_durations(results: list[TestFileResult], number: int, console: Console) -> None:
    """Print the *number* inputs that took the longest time."""
    durations = [
        (elapsed, f"{result.path}: {name}") for result in results for name, elapsed in result.durations.items()
    ]
    if durations:
        console.show("\nSlowest inputs:")
    for elapsed, name in sorted(durations, key=itemgetter(0), reverse=True)[:number]:
        console.show(f"{elapsed:10.3f}s  {name}", 1)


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
    args.passed = passed_inputs(Path(args.failed), args.tolerance_factor) if args.failed else {}
    colors = Colors({"always": True, "never": False}.get(args.color))
    several = len(test_files) > 1
    # Those that are not run, after a failure with --fail-fast or an interruption, stay as they are here
    results = [TestFileResult(path, ExitCode.OK, skipped=True, skip_reason=STOPPED) for path in test_files]
    try:
        (_run_in_parallel if args.jobs > 1 and several else _run_in_turn)(run_test, results, args, colors)
    finally:
        if args.report and args.reports_unfinished:
            _report_unfinished(results, args.report)
    _check_selection(results, args)
    console = Console(colors, args.quiet)
    if several:
        _print_summary(results, console)
    if args.durations:
        _print_durations(results, args.durations, console)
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
