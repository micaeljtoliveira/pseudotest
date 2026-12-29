"""JUnit XML report, which most continuous integration systems can display."""

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pseudotest.build_comparator import ComparisonSummary
from pseudotest.config import write_file
from pseudotest.results import InputResult, RunSummary

# Characters that XML does not allow, even escaped
_INVALID = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")

# Number of characters kept from each output of a failed execution
_LONGEST_OUTPUT = 100_000


@dataclass
class TestFileResult:
    """Outcome of the run of one of the test files given to a command.

    Attributes:
        path: Test file, as given on the command line or found in a directory
        exit_code: Exit code of its run
        inputs: Number of inputs of the run, or None if it was stopped by an error or no input was selected
        error: Message of this error
        suite: Its test suite in the JUnit report, if there is one, see :func:`suite_xml`
    """

    # Not a test class, although its name matches pytest's discovery pattern
    __test__ = False

    path: str
    exit_code: int
    inputs: int | None = None
    error: str | None = None
    suite: str | None = None

    @property
    def unselected(self) -> bool:
        """Whether the ``--input`` option selects no input of the test file."""
        return self.inputs is None and self.error is None


def write_junit(file: Path, results: Iterable[TestFileResult]) -> None:
    """Write the report of several test files, replacing the file.

    Each test file is a test suite, in which each execution and each match is a test case, or each input for a
    comparison of two builds.

    Raises:
        CliError: If the file cannot be written
    """
    root = ET.Element("testsuites")
    for result in results:
        if result.suite:
            root.append(ET.fromstring(result.suite))
            continue
        suite = ET.Element("testsuite", name=_clean(result.path))
        outcome, message = ("error", result.error) if result.error is not None else ("skipped", "No input selected")
        _add_case(suite, result.path, "pseudotest", outcome, message)
        root.append(_with_counts(suite))
    ET.indent(root)
    write_file(file, f'<?xml version="1.0" encoding="utf-8"?>\n{ET.tostring(root, encoding="unicode")}\n')


def suite_xml(path: str, summary: RunSummary | ComparisonSummary) -> str:
    """Return the test suite of a test file that was run."""
    suite = ET.Element("testsuite", name=_clean(path))
    if not summary.enabled:
        _add_case(suite, path, summary.name, "skipped", "Test disabled")
    elif isinstance(summary, ComparisonSummary):
        for comparison in summary.inputs:
            details = comparison.details()
            outcome, message = ("failure", details[0]) if details else (None, None)
            case = _add_case(suite, f"{path}.{comparison.name}", "Comparison", outcome, message)
            if details:
                case[0].text = _clean("\n".join(details))
            case.set("time", f"{comparison.elapsed:.3f}")
        if summary.problem:
            _add_case(suite, path, summary.name, "failure", summary.problem)
    else:
        for result in summary.inputs:
            _add_input(suite, f"{path}.{result.name}", result)
    return ET.tostring(_with_counts(suite, sum(result.elapsed for result in summary.inputs)), encoding="unicode")


def _with_counts(suite: ET.Element, elapsed: float = 0.0) -> ET.Element:
    """Return a test suite with the time and the numbers of its test cases."""
    suite.set("tests", str(len(suite)))
    for attribute, tag in [("failures", "failure"), ("errors", "error"), ("skipped", "skipped")]:
        suite.set(attribute, str(len(suite.findall(f"testcase/{tag}"))))
    suite.set("time", f"{elapsed:.3f}")
    return suite


def _add_input(suite: ET.Element, class_name: str, result: InputResult) -> None:
    """Add the test cases of an input: its execution and its matches."""
    if not result.enabled:
        _add_case(suite, class_name, "Execution", "skipped", "Input disabled")
        return
    case = _add_case(
        suite, class_name, "Execution", None if result.passed_execution else "failure", result.execution_error
    )
    case.set("time", f"{result.elapsed:.3f}")
    for tag, text in [("system-out", result.stdout), ("system-err", result.stderr)]:
        if text:
            omitted = "... (only the end)\n" if len(text) > _LONGEST_OUTPUT else ""
            ET.SubElement(case, tag).text = _clean(omitted + text[-_LONGEST_OUTPUT:])
    for match in result.match_results:
        message = match.reason
        if match.calculated is not None:
            message = f"{match.reason}: {match.calculated} instead of {match.reference}"
        _add_case(
            suite, class_name, " > ".join([*match.groups, match.name]), None if match.passed else "failure", message
        )


def _add_case(suite: ET.Element, class_name: str, name: str, outcome: str | None, message: str | None) -> ET.Element:
    """Add a test case, which passed if there is no *outcome*."""
    case = ET.SubElement(suite, "testcase", classname=_clean(class_name), name=_clean(name))
    if outcome:
        ET.SubElement(case, outcome, message=_clean(message or ""))
    return case


def _clean(text: str) -> str:
    """Return *text* without the characters that XML does not allow."""
    return _INVALID.sub("\ufffd", str(text))
