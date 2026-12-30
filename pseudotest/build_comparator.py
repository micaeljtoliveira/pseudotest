"""Comparison of the output files of two builds, for ``pseudotest-compare``.

The ``BuildComparator`` class runs the inputs of a test with two builds, the baseline and the candidate, and compares
every file they write byte for byte, except for the text hidden by :mod:`pseudotest.masks`. The matches of the test
are not evaluated.
"""

import hashlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import islice, zip_longest
from os.path import commonprefix
from pathlib import Path
from typing import Any

from pseudotest.config import TestConfig
from pseudotest.exceptions import ExitCode, UsageError
from pseudotest.executor import (
    STREAMS,
    FailedDirectory,
    TestExecutor,
    is_expected_exit,
    make_readable,
    make_writable,
    working_directory,
)
from pseudotest.formatting import Colors, Console
from pseudotest.left_files import LeftFiles
from pseudotest.masks import Rule, hide_numbers, is_ignored, load_masks, mask_text, tolerances
from pseudotest.preparation import Selection, open_test, select_inputs
from pseudotest.report import append_report
from pseudotest.results import STOPPED

SIDES = ("baseline", "candidate")

# Longest line displayed; the report has the whole line
_DISPLAY_WIDTH = 160

# Largest product of the numbers of lines, between the first and the last difference, whose moved lines are looked for
_LARGEST_DIFF = 10**8

# Number of bytes of the binary files compared at once
_CHUNK = 65536


@dataclass(frozen=True)
class FileDifference:
    """How an output file differs between the two builds.

    Attributes:
        file: Path of the file, relative to the working directory
        kind: ``"text"``, ``"binary"``, ``"only in baseline"`` or ``"only in candidate"``
        position: 1-based number of the first line, or byte for a binary file, that differs
        count: Number of lines that were changed, added or removed, or of bytes that differ
        baseline: The first line that differs as written by the baseline, ``None`` if there is no such line
        candidate: The same for the candidate
    """

    file: str
    kind: str
    position: int | None = None
    count: int | None = None
    baseline: str | None = None
    candidate: str | None = None

    def details(self) -> list[str]:
        """Return the lines describing the difference in the output."""
        file = _printable(self.file)
        if self.kind == "binary":
            return [f"{file}: binary files differ from byte {self.position} ({self.count} bytes differ)"]
        if self.kind != "text":
            return [f"{file}: {self.kind}"]
        return [
            f"{file}:{self.position}: first of {self.count} different lines",
            f"  baseline  : {_display_line(self.baseline)}",
            f"  candidate : {_display_line(self.candidate)}",
        ]

    def report_entry(self) -> dict[str, Any]:
        """Return the entry of the difference in the report."""
        entry: dict[str, Any] = {"kind": self.kind}
        if self.kind == "binary":
            entry.update({"byte": self.position, "count": self.count})
        elif self.kind == "text":
            lines = [None if line is None else _printable(line) for line in (self.baseline, self.candidate)]
            entry.update({"line": self.position, "count": self.count, "baseline": lines[0], "candidate": lines[1]})
        return entry


def _display_line(line: str | None) -> str:
    """Return *line* on one line of printable characters, shortened if it is too long."""
    if line is None:
        return "(no such line)"
    text = ascii(line)
    return text if len(text) <= _DISPLAY_WIDTH else f"{text[:_DISPLAY_WIDTH]}..."


@dataclass
class InputComparison:
    """Outcome of one input run with the two builds.

    Attributes:
        name: Name of the input
        expected_failure: Whether the executable is expected to fail, or its expected exit code
        exit_codes: Exit code with each build, ``None`` when it timed out or could not run
        differences: Differences between the output files
        outputs: SHA-256 of each file written with the baseline by this input, computed after masking
        elapsed: Elapsed time of the two executions, in seconds
    """

    name: str
    expected_failure: bool | int
    exit_codes: dict[str, int | None]
    differences: list[FileDifference] = field(default_factory=list)
    outputs: dict[str, str] = field(default_factory=dict)
    elapsed: float = 0.0

    @property
    def same_execution(self) -> bool:
        """Whether both builds ran to completion, with the same exit code."""
        baseline, candidate = (self.exit_codes[side] for side in SIDES)
        return baseline is not None and baseline == candidate

    @property
    def passed(self) -> bool:
        """Whether the two builds cannot be told apart."""
        return self.same_execution and not self.differences

    @property
    def unexpected(self) -> bool:
        """Whether both builds ended in the same way, but not as the test expects."""
        exit_code = self.exit_codes["baseline"]
        return self.same_execution and exit_code is not None and not is_expected_exit(exit_code, self.expected_failure)

    def details(self) -> list[str]:
        """Return the lines explaining why the builds can be told apart, if they can."""
        details = []
        if not self.same_execution:
            codes = ", ".join(f"{side} {_execution_text(self.exit_codes[side])}" for side in SIDES)
            details.append(f"Execution: {codes}")
        for difference in self.differences:
            details += difference.details()
        return details


@dataclass
class ComparisonSummary:
    """Outcome of the comparison of a test."""

    name: str
    enabled: bool = True
    inputs: list[InputComparison] = field(default_factory=list)
    skip_reason: str | None = None

    @property
    def nothing_ran(self) -> bool:
        """Whether no input that should succeed did, in which case identical outputs do not show anything."""
        to_succeed = [result for result in self.inputs if not result.expected_failure]
        return bool(to_succeed) and all(result.exit_codes["baseline"] != 0 for result in to_succeed)

    @property
    def nothing_compared(self) -> bool:
        """Whether an input that should succeed was run, but no input wrote any file."""
        to_succeed = any(not result.expected_failure for result in self.inputs)
        return to_succeed and not any(result.outputs or result.differences for result in self.inputs)

    @property
    def problem(self) -> str | None:
        """Why the comparison shows nothing, if so."""
        if self.nothing_ran:
            return "No input ran successfully with the baseline: the comparison fails, as it shows nothing"
        if self.nothing_compared:
            return "No input wrote anything that is compared: the comparison fails, as it shows nothing"
        return None

    @property
    def passed(self) -> bool:
        """Whether the two builds give the same outputs."""
        return self.problem is None and all(result.passed for result in self.inputs)

    @property
    def exit_code(self) -> int:
        """Exit code of the command."""
        return ExitCode.OK if self.passed else ExitCode.TEST_FAILURE


def compare_contents(path: str, baseline: bytes, candidate: bytes, masks: list[Rule]) -> FileDifference | None:
    """Compare the contents of a file written by the two builds.

    Files with a null byte are binary: masks do not apply to them. The lines of the others are separated by ``\\n``
    only, so that any other change, such as a trailing space or a missing last newline, is a difference.

    Returns:
        The difference, or ``None`` if the contents are the same after masking.
    """
    if baseline == candidate:
        return None
    if b"\0" in baseline or b"\0" in candidate:
        return _compare_binaries(path, baseline, candidate)

    texts = [_decode(content) for content in (baseline, candidate)]
    masked = [mask_text(path, text, masks).split("\n") for text in texts]
    if accepted := tolerances(path, masks):
        # The lines that are close enough are not different ones
        masked[1] = [
            a if a is not None and (a == b or any(rule.accepts(a, b) for rule in accepted)) else b
            for a, b in zip_longest(masked[0][: len(masked[1])], masked[1])
        ]
    if masked[0] == masked[1]:
        return None
    first = next(i for i, (a, b) in enumerate(zip_longest(*masked)) if a != b)
    lines = [next(islice(text.split("\n"), first, None), None) for text in texts]
    return FileDifference(path, "text", first + 1, _count_differences(*masked), lines[0], lines[1])


def _count_differences(baseline: list[str], candidate: list[str]) -> int:
    """Return the number of lines that were changed, added or removed.

    An added line does not make all those that follow it different. When too many lines differ, looking for those that
    moved takes too long, so they are compared by position.
    """
    # Few lines differ in most files
    start = len(commonprefix([baseline, candidate]))
    baseline, candidate = baseline[start:], candidate[start:]
    end = len(commonprefix([baseline[::-1], candidate[::-1]]))
    baseline, candidate = baseline[: len(baseline) - end], candidate[: len(candidate) - end]

    by_position = sum(a != b for a, b in zip_longest(baseline, candidate))
    if len(baseline) * len(candidate) > _LARGEST_DIFF:
        return by_position
    return min(_count_aligned_differences(baseline, candidate), by_position)


def _count_aligned_differences(baseline: list[str], candidate: list[str]) -> int:
    """Return the number of lines that differ, once the longest common subsequence of lines is aligned.

    It is found with the bit-parallel algorithm of Hyyrö (2004), as the time taken by ``difflib`` has no useful bound
    when lines are repeated.
    """
    masks: dict[str, int] = {}
    for j, line in enumerate(candidate):
        masks[line] = masks.get(line, 0) | 1 << j
    # In row i, a zero in bit j means that line j makes the subsequence common with the first i lines longer
    ones = (1 << len(candidate)) - 1
    rows = [ones]
    for line in baseline:
        common = rows[-1] & masks.get(line, 0)
        rows.append((rows[-1] + common | rows[-1] - common) & ones)

    # Go back from the ends. A changed line is a removed one replaced by an added one.
    count = removed = added = 0
    i, j = len(baseline), len(candidate)
    while i and j:
        if rows[i] >> (j - 1) & 1:
            j, added = j - 1, added + 1
        elif not rows[i - 1] >> (j - 1) & 1:
            i, removed = i - 1, removed + 1
        else:
            i, j = i - 1, j - 1
            count, removed, added = count + max(removed, added), 0, 0
    return count + max(removed + i, added + j)


def _compare_binaries(path: str, baseline: bytes, candidate: bytes) -> FileDifference:
    """Return the difference between two contents that are not the same, byte by byte."""
    first = count = 0
    # Chunks that are the same are skipped at once, as going through the bytes one by one is slow
    for offset in range(0, max(len(baseline), len(candidate)), _CHUNK):
        chunks = [content[offset : offset + _CHUNK] for content in (baseline, candidate)]
        if chunks[0] != chunks[1]:
            for position, (a, b) in enumerate(zip_longest(*chunks), offset + 1):
                if a != b:
                    first = first or position
                    count += 1
    return FileDifference(path, "binary", first, count)


def _decode(content: bytes) -> str:
    """Decode a text file as UTF-8, like the masks file, keeping any invalid byte so that no difference is lost."""
    return content.decode("utf-8", "surrogateescape")


def _printable(text: str) -> str:
    """Return *text*, a line or a path, with the bytes that are not valid UTF-8 escaped, as they cannot be written."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def _masked_digest(path: str, content: bytes, masks: list[Rule]) -> str:
    """Return the SHA-256 of a file, computed after masking unless it is binary."""
    if b"\0" not in content:
        text = mask_text(path, _decode(content), masks)
        if tolerances(path, masks):
            # The digest of another run could not be the same with other numbers
            text = "\n".join(map(hide_numbers, text.split("\n")))
        content = text.encode("utf-8", "surrogateescape")
    return hashlib.sha256(content).hexdigest()


def _output_files(work_dir: Path) -> set[str]:
    """Return the relative paths of the output files of *work_dir*, including symbolic links."""
    files = (file for file in work_dir.rglob("*") if file.is_symlink() or file.is_file())
    return {file.relative_to(work_dir).as_posix() for file in files}


def _read_output(file: Path) -> bytes | None:
    """Return the content of an output file, or ``None`` if it does not exist.

    A symbolic link is described by its target. Links into the working directory are broken once it has been renamed,
    and the files they point to are compared anyway.
    """
    if file.is_symlink():
        return b"symbolic link to " + os.fsencode(file.readlink())
    return file.read_bytes() if file.is_file() else None


class BuildComparator:
    """Run the inputs of a test with two builds and compare their output files.

    Args:
        colors: Terminal colour helper (default: auto-detect TTY).
        timeout_factor: Factor multiplying all the timeouts
        quiet: Whether to only print the failures
    """

    def __init__(self, colors: Colors | None = None, timeout_factor: float = 1, quiet: bool = False):
        self.console = Console(colors, quiet)
        self.executor = TestExecutor(keep_input=True, timeout_factor=timeout_factor)
        self.masks: list[Rule] = []
        self.streams = False
        # Digests of the files left by the previous input with each build, by path
        self._previous: dict[str, tuple[str | None, ...]] = {}
        # Digests of the extra files, by their originals
        self._source_digests: dict[Path, str] = {}

    def run(
        self,
        test_file_path: str,
        baseline_directory: str,
        candidate_directory: str,
        masks_file: str | None = None,
        preserve_workdir: bool = False,
        timeout: float = 600,
        report_file: str | None = None,
        inputs: Sequence[str] = (),
        streams: bool = False,
        labels: Sequence[str] = (),
        excluded_labels: Sequence[str] = (),
        fail_fast: bool = False,
        preserve_failed: str | None = None,
    ) -> ComparisonSummary:
        """Compare the two builds on every input of a test.

        Args:
            test_file_path: Path to YAML test configuration file
            baseline_directory: Directory containing the executables of the baseline
            candidate_directory: Directory containing the executables of the candidate
            masks_file: Optional path of the masks file
            preserve_workdir: Whether to preserve the temporary working directories
            timeout: Timeout of each execution in seconds
            report_file: Optional path to write a YAML report
            inputs: Names of the inputs to run, or patterns such as ``"water_*"`` (default: all of them)
            streams: Whether to compare the standard output and error too
            labels: Labels of which the test must have one to run (default: any test runs)
            excluded_labels: Labels that the test must not have to run
            fail_fast: Whether to skip the inputs that come after a failure
            preserve_failed: Optional directory where the working directories are moved if the comparison fails

        Returns:
            The summary of the comparison, whose ``exit_code`` is the exit code of the command
        """
        selection = Selection(inputs, labels, excluded_labels)
        test_config = open_test(Path(test_file_path), [report_file], self.console, selection)
        self.masks = load_masks(Path(masks_file)) if masks_file else []
        self.streams = streams
        self._previous = {}
        self._source_digests = {}
        failed_directory = FailedDirectory(Path(preserve_failed), Path(test_file_path)) if preserve_failed else None
        summary = ComparisonSummary(
            test_config.name, enabled=test_config.enabled, skip_reason=test_config.disabled_reason()
        )

        if summary.enabled:
            test_config.validate()
            _check_executables(test_config)
            builds = {"baseline": Path(baseline_directory), "candidate": Path(candidate_directory)}
            if builds["baseline"].resolve() == builds["candidate"].resolve():
                raise UsageError(f"The baseline and the candidate are the same directory: {baseline_directory}")
            names = select_inputs(test_config, selection, self.executor, builds.values())
            with working_directory(preserve_workdir, self.console) as root:
                self._run_inputs(test_config, names, builds, root, timeout, summary, fail_fast)
                if failed_directory and not summary.passed:
                    failed_directory.keep(root, self.console)
            self._print_summary(summary)
        else:
            self.console.info(f"{summary.skip_reason}: skipping test")

        if report_file:
            _write_report(report_file, test_file_path, summary)
        return summary

    def _run_inputs(
        self,
        test_config: TestConfig,
        names: list[str],
        builds: dict[str, Path],
        root: Path,
        timeout: float,
        summary: ComparisonSummary,
        fail_fast: bool,
    ) -> None:
        """Run and compare the inputs called *names* in the directory *root*, adding the outcomes to *summary*."""
        self.console.info("Inputs:")
        for side in SIDES:
            (root / side).mkdir()
        # Inputs whose files can be missing, with the reason
        skipped: dict[str, str] = {}
        for input_name in names:
            scope = test_config.input_scope(input_name)
            needed = next((name for name in scope.get("DependsOn", []) if name in skipped), None)
            reason = test_config.disabled_reason(input_name)
            if fail_fast and any(not result.passed for result in summary.inputs):
                reason = STOPPED
            elif needed and not reason:
                reason = f"Input '{needed}', which it needs, {skipped[needed]}"
            if reason:
                self.console.info(f"{input_name}: {reason}: skipping input", 1)
                skipped[input_name] = "was skipped"
                continue
            result = InputComparison(input_name, scope.get("ExpectedFailure", False), {})
            left_files: dict[str, LeftFiles | None] = {}
            for side in SIDES:
                # Both builds run in the same place, as some programs write the path of their working directory
                work_dir = (root / side).rename(root / "run")
                execution = self.executor.execute(
                    scope, input_name, test_config.directory, builds[side], work_dir, timeout
                )
                left_files[side] = execution.left_files
                result.exit_codes[side] = execution.exit_code
                result.elapsed += execution.elapsed
                if execution.error:
                    self.console.show(f"{input_name}: {side} {execution.error}", 1)
                work_dir.rename(root / side)
            self._compare_outputs(root, result, left_files)
            self._display(result)
            summary.inputs.append(result)
            # Only depends on the baseline, so that its outputs can be compared with those of another run
            exit_code = result.exit_codes["baseline"]
            if exit_code is None or not is_expected_exit(exit_code, result.expected_failure):
                skipped[input_name] = "failed with the baseline"

    def _unchanged_digests(
        self, root: Path, path: str, left_files: Mapping[str, LeftFiles | None]
    ) -> tuple[str | None, ...] | None:
        """Return the digests of a file that no build wrote, without reading it, or None if it must be compared.

        The extra files can be large, and are usually only read by the programs.
        """
        previous, source = self._previous.get(path), self.executor.files.sources.get(path)
        untouched = [files is not None and files.is_untouched(root / side, path) for side, files in left_files.items()]
        if path in STREAMS or not all(untouched):
            return None
        if source is None:
            return previous
        if source not in self._source_digests:
            with source.open("rb") as f:
                self._source_digests[source] = hashlib.file_digest(f, "sha256").hexdigest()
        return (self._source_digests[source],) * len(SIDES)

    def _compare_outputs(self, root: Path, result: InputComparison, left_files: Mapping[str, LeftFiles | None]) -> None:
        """Compare the files of the working directories, and add their differences to *result*.

        The inputs of a test share a working directory, so a file that both builds left as it was after the previous
        input is skipped: its differences were reported for the input that made them. The copies of the input and of
        the extra files are only outputs if the program changed them.
        """
        make_readable(root)
        files = self.executor.files
        current: dict[str, tuple[str | None, ...]] = {}
        for path in sorted(_output_files(root / "baseline") | _output_files(root / "candidate")):
            if is_ignored(path, self.masks):
                continue
            if unchanged := self._unchanged_digests(root, path, left_files):
                current[path] = unchanged
                continue
            if digests := self._compare_file(root, path, result):
                current[path] = digests
        # The next inputs must not see the copy of this one
        for side in SIDES:
            make_writable(root / side)
            if files.input_name:
                (root / side / files.input_name).unlink(missing_ok=True)
        current.pop(files.input_name or "", None)
        self._previous = current

    def _compare_file(self, root: Path, path: str, result: InputComparison) -> tuple[str | None, ...] | None:
        """Compare a file, and return its digest with each build, or None if it is a stream that is not compared."""
        contents = [_read_output(root / side / path) for side in SIDES]
        # They often hold times, so they are only compared when asked, and always exist, even if nothing is written
        if path in STREAMS and (not self.streams or contents == [b"", b""]):
            return None
        digests = tuple(None if c is None else hashlib.sha256(c).hexdigest() for c in contents)
        source = self.executor.files.sources.get(path)
        original = source.read_bytes() if source else None
        # Every input writes its own streams, even if they are the same as those of the previous one
        previous = self._previous.get(path) if path not in STREAMS else None
        # Whether each build changed the file, which is not an output otherwise. An extra file is copied for each input
        changed = [
            content != original if original is not None else previous is None or digest != previous[i]
            for i, (content, digest) in enumerate(zip(contents, digests, strict=True))
        ]
        baseline, candidate = contents
        # Whatever the candidate does, as the outputs of a baseline can be compared with those of another run
        if baseline is not None and changed[0]:
            result.outputs[path] = _masked_digest(path, baseline, self.masks)
        if not any(changed):
            return digests
        if baseline is None or candidate is None:
            kind = "only in candidate" if baseline is None else "only in baseline"
            result.differences.append(FileDifference(path, kind))
        elif difference := compare_contents(path, baseline, candidate, self.masks):
            result.differences.append(difference)
        return digests

    def _display(self, result: InputComparison) -> None:
        """Print the outcome of an input and, when the builds differ, why."""
        self.console.status(result.name, result.passed, 1, always=result.unexpected)
        if details := result.details():
            self.console.details(details, 1)
        if result.unexpected:
            outcome = (
                f"failed (exit code {result.exit_codes['baseline']})" if result.exit_codes["baseline"] else "succeeded"
            )
            self.console.show(f"Warning: unexpectedly {outcome} with both builds", 2)

    def _print_summary(self, summary: ComparisonSummary) -> None:
        """Print the numbers of inputs, of those that differ, and of those that did not end as expected."""
        write = self.console.info if summary.passed else self.console.show
        write("Comparison Summary:")
        write(f"Total inputs       : {len(summary.inputs):-5}", 1)
        write(f"Different inputs   : {sum(not result.passed for result in summary.inputs):-5}", 1)
        write(f"Unexpected outcomes: {sum(result.unexpected for result in summary.inputs):-5}", 1)
        if summary.problem:
            self.console.show(summary.problem)


def _check_executables(test_config: TestConfig) -> None:
    """Check that the executables are looked up in the directories of the builds.

    Raises:
        UsageError: If an executable has an absolute path, which would be the same program with both builds
    """
    for input_name in test_config.data["Inputs"]:
        executable = test_config.input_scope(input_name).get("Executable")
        if executable and Path(executable).is_absolute():
            raise UsageError(f"Executable '{executable}' has an absolute path: both builds would run the same program")


def _execution_text(exit_code: int | None) -> str:
    """Describe how an execution ended."""
    return "did not complete" if exit_code is None else f"exit code {exit_code}"


def _write_report(report_file: str, test_file_path: str, summary: ComparisonSummary) -> None:
    """Append the YAML report of the comparison to *report_file*."""
    inputs = {
        result.name: {
            "ExpectedFailure": result.expected_failure,
            "Exit codes": dict(result.exit_codes),
            "status": "pass" if result.passed else "fail",
            "Differences": {
                _printable(difference.file): difference.report_entry() for difference in result.differences
            },
            "Outputs": {_printable(path): digest for path, digest in result.outputs.items()},
        }
        for result in summary.inputs
    }
    report = {
        test_file_path.removeprefix("./"): {
            "Name": summary.name,
            "Enabled": summary.enabled,
            "status": "pass" if summary.passed else "fail",
            "Inputs": inputs,
        }
    }
    append_report(report_file, report)
