"""Test orchestration for pseudotest.

The ``PseudoTestRunner`` class coordinates the overall test workflow: loading configuration, iterating over inputs,
delegating execution to :class:`~pseudotest.executor.TestExecutor`, and delegating match evaluation to
:mod:`pseudotest.matchers`.
"""

import logging
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

from pseudotest.config import TestConfig, text_changes, write_file
from pseudotest.config_updater import MatchUpdater, UpdateMode
from pseudotest.executor import FailedDirectory, TestExecutor, read_streams, working_directory
from pseudotest.formatting import Colors, Console
from pseudotest.left_files import LeftFiles
from pseudotest.match_tree import MatchGroup, MatchLeaf, check_reference_files, parse_matches
from pseudotest.matchers import match
from pseudotest.plugins import load_plugins
from pseudotest.preparation import Selection, open_test, select_inputs
from pseudotest.report import ReportWriter
from pseudotest.results import STOPPED, InputResult, MatchResult, RunSummary

# Number of characters kept from each output of a failed execution, which can be very long
_LONGEST_OUTPUT = 100_000


def _end(text: str | None) -> str | None:
    """Return the end of an output, with a first line telling that there was more."""
    if text is None or len(text) <= _LONGEST_OUTPUT:
        return text
    return f"... (only the end)\n{text[-_LONGEST_OUTPUT:]}"


class PseudoTestRunner:
    """Thin orchestrator for running YAML-based regression tests.

    Args:
        colors: Terminal colour helper (default: auto-detect TTY).
        quiet: Whether to only print the failures.
        executor: Test execution engine (default: subprocess-based). Internal.
    """

    def __init__(
        self,
        colors: Colors | None = None,
        *,
        quiet: bool = False,
        executor: TestExecutor | None = None,
    ):
        self.console = Console(colors, quiet)
        self.executor = executor or TestExecutor()
        # Outcome of the current run, also filled by run_matches() when called on its own
        self.summary = RunSummary("")
        self.updater: MatchUpdater | None = None
        # Whether the matches of the current input are updated
        self._updating = True
        # Whether there is a report
        self._reporting = True
        # Matches of each input
        self._matches: dict[str, list[MatchGroup | MatchLeaf]] = {}
        self._tolerance_factor: float = 1
        # Why the current input is known to fail
        self._known_failure: str | None = None

    def run_matches(
        self,
        nodes: list[MatchGroup | MatchLeaf],
        work_dir: Path,
        left_files: LeftFiles | None = None,
        indent_level: int = 3,
        test_dir: Path = Path(),
        groups: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Evaluate every match of a tree, and add the results to the summary.

        Args:
            nodes: Matches and groups of matches, as returned by :func:`~pseudotest.match_tree.parse_matches`
            work_dir: Working directory where output files are located
            left_files: Files that were in the working directory before the input ran
            indent_level: Nesting level for output display
            test_dir: Directory of the test file, containing the reference files
            groups: Names of the groups containing the matches

        Returns:
            Nested dict of match results suitable for YAML serialisation.
        """
        report: dict[str, Any] = {}
        for node in nodes:
            nested_level = indent_level
            if isinstance(node, MatchGroup) or len(node.elements) > 1:
                self.console.heading(node.name, indent_level)
                nested_level += 1
            if isinstance(node, MatchGroup):
                first = self.summary.total_matches
                report[node.name] = self.run_matches(
                    node.children, work_dir, left_files, nested_level, test_dir, (*groups, node.name)
                )
                results = self.summary.match_results[first:]
            else:
                results = [
                    match(name, params, work_dir, left_files, test_dir, self._tolerance_factor)
                    for name, params in node.elements
                ]
                for result in results:
                    result.groups = (*groups, node.name) if node.nested else groups
                    result.known_failure = result.params.get("known_failure", self._known_failure)
                    self.console.match_result(result, nested_level)
                self.summary.match_results += results
                if self.updater and self._updating:
                    self.updater.apply(node.definition, results, (*groups, node.name))
                    self.updater.apply_tables(results, (*groups, node.name), work_dir, test_dir, left_files)
                if self._reporting:
                    entries = {result.name: ReportWriter.build_match_entry(result) for result in results}
                    report.update({node.name: entries} if node.nested else entries)
            self._show_fixed(node.name, node.definition.get("known_failure"), results, nested_level)
        return report

    def _show_fixed(
        self, name: str, reasons: str | list[str] | None, results: Sequence[InputResult | MatchResult], level: int
    ) -> None:
        """Print a message if what is known to fail, for one of the *reasons*, does not fail any more."""
        for reason in dict.fromkeys(reasons if isinstance(reasons, list) else [reasons]):
            known = [result for result in results if result.known_failure == reason]
            if reason and known and all(result.status == "pass" for result in known):
                self.console.show(f"'{name}' passes, although it is a known failure: {reason}", level)

    @staticmethod
    def _parse_matches(test_config: TestConfig, input_filename: str) -> list[MatchGroup | MatchLeaf]:
        """Return the matches of an input, after checking them."""
        definitions = test_config.input_scope(input_filename).get("Matches") or {}
        return parse_matches(definitions, f"Inputs > {input_filename} > Matches")

    def _missing_input(self, names: Sequence[str]) -> str | None:
        """Return why an input that needs those called *names* cannot run, if one of them failed or did not run."""
        for result in self.summary.inputs:
            if result.name in names and (result.skip_reason or not result.passed_execution):
                return f"Input '{result.name}', which it needs, {'was skipped' if result.skip_reason else 'failed'}"
        return None

    def _skip_input(self, result: InputResult) -> dict[str, Any]:
        """Add an input that does not run to the summary, and return its report entry."""
        self.summary.inputs.append(result)
        self.console.heading(f"{result.name}:", 1)
        self.console.info(f"{result.skip_reason}: skipping input", 2)
        return ReportWriter.build_skipped_entry(result)

    def _run_input(
        self,
        test_config: TestConfig,
        input_filename: str,
        executable_directory: Path | None,
        work_dir: Path,
        timeout: float,
    ) -> dict[str, Any]:
        """Execute one input in *work_dir*, evaluate its matches, and return its report entry."""
        input_scope = test_config.input_scope(input_filename)
        disabled = test_config.disabled_reason(input_filename)
        needed = self._missing_input(input_scope.get("DependsOn", []))
        result = InputResult(input_filename, enabled=disabled is None, skip_reason=disabled or needed)
        if result.skip_reason:
            return self._skip_input(result)
        self._known_failure = result.known_failure = input_scope.get("KnownFailure")
        self.summary.inputs.append(result)
        self.console.heading(f"{input_filename}:", 1)

        expected_failure = input_scope.get("ExpectedFailure", False)

        # Delegate execution to the executor (DIP)
        execution = self.executor.execute(
            input_scope, input_filename, test_config.directory, executable_directory, work_dir, timeout
        )
        result.elapsed = execution.elapsed
        result.execution_error = execution.problem(expected_failure)
        result.passed_execution = result.execution_error is None
        if result.execution_error:
            self._show_failure(result, execution.exit_code, work_dir)

        self.console.info(f"Elapsed time: {execution.elapsed:.3f}s", 2)
        status_name = "Failed execution" if expected_failure else "Execution"
        if result.passed_execution or result.failed_execution:
            self.console.status(status_name, result.passed_execution, 2)
        else:
            self.console.known_failure(status_name, 2)
            self.console.info(f"Known failure: {result.known_failure}", 2)
        self.summary.failed_executions += result.failed_execution

        input_report = ReportWriter.build_input_entry(input_scope, expected_failure, result)

        if result.passed_execution:
            self.console.heading("Matches:", 2)
            first = self.summary.total_matches
            # An update can have changed the matches, which the inputs can share
            is_modified = self.updater is not None and self.updater.modified
            nodes = self._parse_matches(test_config, input_filename) if is_modified else self._matches[input_filename]
            input_report["Matches"] = self.run_matches(
                nodes, work_dir, execution.left_files, test_dir=test_config.directory
            )
            result.match_results = self.summary.match_results[first:]
            shared_reason = (input_scope.get("Matches") or {}).get("known_failure")
            self._show_fixed("Matches", shared_reason, result.match_results, 2)
            self._show_fixed(input_filename, result.known_failure, [result, *result.match_results], 2)

        return input_report

    def _show_failure(self, result: InputResult, exit_code: int | None, work_dir: Path) -> None:
        """Print why an execution did not pass, and keep its output."""
        streams = read_streams(work_dir)
        result.stdout, result.stderr = (_end(streams.get(name)) for name in ("stdout", "stderr"))
        if self.console.quiet and not result.failed_execution:
            return
        self.console.execution_error(result.name, result.execution_error or "")
        # The output of an execution that succeeded instead of failing does not explain anything
        if exit_code != 0:
            self.console.execution_output(result.name, streams)

    def run(
        self,
        test_file_path: str,
        executable_directory: str | None,
        preserve_workdir: bool,
        timeout: float,
        report_file: str | None = None,
        update_mode: UpdateMode | str | None = None,
        update_output: str | None = None,
        inputs: Sequence[str] = (),
        check_only: bool = False,
        labels: Sequence[str] = (),
        dry_run: bool = False,
        excluded_labels: Sequence[str] = (),
        passed_inputs: Collection[str] = (),
        fail_fast: bool = False,
        matches: Sequence[str] = (),
        tolerance_factor: float = 1,
        preserve_failed: str | None = None,
    ) -> RunSummary:
        """Main entry point for running tests.

        Args:
            test_file_path: Path to YAML test configuration file
            executable_directory: Directory containing executable binaries, or None for the current directory and then
                those of ``PATH``
            preserve_workdir: Whether to preserve temporary working directory
            timeout: Execution timeout in seconds
            report_file: Optional path to write a YAML execution report
            update_mode: Optional update mode, or its value (``"tolerance"``, ``"reference"`` or ``"reference_all"``)
            update_output: Optional alternative path for updated config file
            inputs: Names of the inputs to run, or patterns such as ``"water_*"`` (default: all of them)
            labels: Labels of which the test must have one to run (default: any test runs)
            check_only: Whether to only check the test file and the files it uses, except the executables
            dry_run: Whether to show the changes of *update_mode* instead of writing them
            excluded_labels: Labels that the test must not have to run
            passed_inputs: Names of inputs that already passed, and only run if another one needs them
            fail_fast: Whether to skip the inputs that come after a failure
            matches: Names of the matches and groups that *update_mode* changes, or patterns (default: all of them)
            tolerance_factor: Factor multiplying all the tolerances
            preserve_failed: Optional directory where the working directory is moved if the test fails

        Returns:
            The summary of the run, whose ``exit_code`` is the exit code of the command running the test

        Raises:
            UsageError: If something is wrong in the test file or in the files it uses, or if no input is selected,
                e.g. as the test has none of the *labels*, or no match that is one of the *matches*
            CliError: If the report or the updated test file cannot be written
        """
        self.updater = MatchUpdater(update_mode, matches) if update_mode else None
        self._reporting = report_file is not None
        self._matches = {}
        self._tolerance_factor = tolerance_factor

        selection = Selection(inputs, labels, excluded_labels, passed_inputs)
        test_config_file = Path(test_file_path)
        updated_file = (update_output or test_config_file) if update_mode and not dry_run else None
        test_config = open_test(test_config_file, (report_file, updated_file), self.console, selection)
        self.summary = RunSummary(
            test_config.name, enabled=test_config.enabled, skip_reason=test_config.disabled_reason()
        )

        failed_directory = FailedDirectory(Path(preserve_failed), test_config_file) if preserve_failed else None
        directory = None if executable_directory is None else Path(executable_directory)
        report_inputs: dict[str, Any] = {}
        if self.summary.enabled:
            test_config.validate()
            with load_plugins(test_config.settings.get("Plugins", []), test_config.directory):
                selected = self._check(test_config, selection, [] if check_only else [directory])
                if check_only:
                    self.summary.inputs = [InputResult(name) for name in selected]
                    self.console.info("The test file is valid")
                    return self.summary
                with working_directory(preserve_workdir, self.console) as work_dir:
                    self.console.info("Inputs:")
                    # All the inputs run in the same working directory
                    # The inputs that only run as others need them were not asked for
                    updated = test_config.select_inputs(inputs, needed=False, passed=passed_inputs)
                    for name in selected:
                        if fail_fast and not self.summary.passed:
                            report_inputs[name] = self._skip_input(InputResult(name, skip_reason=STOPPED))
                            continue
                        self._updating = name in updated
                        report_inputs[name] = self._run_input(test_config, name, directory, work_dir, timeout)
                    if failed_directory and not self.summary.passed:
                        failed_directory.keep(work_dir, self.console)
            self._print_summary()
        else:
            self.console.info(f"{self.summary.skip_reason}: skipping test")

        # The test file comes first: it must be updated even if the report cannot be written
        if self.updater:
            self._write_updates(self.updater, test_config, test_config_file, update_output, dry_run)
        if report_file:
            ReportWriter.write(
                report_file, test_file_path, test_config.settings, report_inputs, self.summary.enabled, tolerance_factor
            )

        return self.summary

    def _write_updates(
        self, updater: MatchUpdater, test_config: TestConfig, test_file: Path, output: str | None, dry_run: bool
    ) -> None:
        """Write the updated test file and reference files, or only show how they change."""
        path = Path(output) if output else test_file
        if dry_run:
            changes = [test_config.changes(path)] if updater.modified else []
            if not output:
                changes += [text_changes(file, *texts) for file, texts in updater.tables.items()]
            for text in filter(None, changes):
                # A change of line endings must be visible
                text = text.replace("\r", "\\r").encode("utf-8", "surrogateescape").decode("utf-8", "replace")
                self.console.show(text)
            if not any(changes):
                self.console.show("Nothing to update")
            return
        if updater.modified or output:
            test_config.save(path)
            self.summary.updated_file = path
            self.console.show(f"Updated {updater.mode.description} in {path}")
        for file, (_, new) in updater.tables.items():
            if output:
                logging.warning(f"Not updating the reference file {file}, as the test file is written to {output}")
                continue
            write_file(file, new)
            self.console.show(f"Updated reference file {file}")

    def _check(
        self, test_config: TestConfig, selection: Selection, executable_directories: list[Path | None]
    ) -> list[str]:
        """Check the matches of the test and the files it uses, and return the inputs to run."""
        # The matches that several inputs share are only parsed once
        trees: dict[int, list[MatchGroup | MatchLeaf]] = {}
        for name in test_config.data["Inputs"]:
            key = id(test_config.input_scope(name).get("Matches"))
            if key not in trees:
                trees[key] = self._parse_matches(test_config, name)
            self._matches[name] = trees[key]
        # Those that every input replaces must be valid too
        shared_matches = parse_matches(test_config.data.get("Matches") or {}, "Matches")
        if self.updater:
            self.updater.register([*trees.values(), shared_matches])
        selected = select_inputs(test_config, selection, self.executor, executable_directories)
        for name in selected:
            # The files of a disabled input can be missing
            if not test_config.disabled_reason(name):
                check_reference_files(self._matches[name], test_config.directory)
        if self.updater:
            names = test_config.select_inputs(selection.patterns, needed=False, passed=selection.passed_inputs)
            self.updater.check_patterns([self._matches[name] for name in names])
        return selected

    def _print_summary(self) -> None:
        """Print the numbers of failed executions, of matches, and of failed matches."""
        write = self.console.info if self.summary.passed else self.console.show
        write("Test Summary:")
        write(f"Failed executions : {self.summary.failed_executions:-5}", 1)
        write(f"Total matches     : {self.summary.total_matches:-5}", 1)
        write(f"Failed matches    : {self.summary.failed_matches:-5}", 1)
        if self.summary.known_failures:
            write(f"Known failures    : {self.summary.known_failures:-5}", 1)
        if self.summary.passed and not self.summary.match_results:
            self.console.show("Warning: no match was evaluated, only the executions were checked")
