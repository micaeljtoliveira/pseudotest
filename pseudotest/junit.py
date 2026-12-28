"""JUnit XML report, which most continuous integration systems can display."""

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pseudotest.config import write_file
from pseudotest.exceptions import ExitCode
from pseudotest.results import InputResult, RunSummary

# Characters that XML does not allow, even escaped
_INVALID = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


@dataclass
class TestFileResult:
    """Outcome of the run of one of the test files given to the command.

    Attributes:
        path: Test file, as given on the command line
        exit_code: Exit code of its run
        summary: Summary of the run, or None if it was stopped by an error or no input was selected
        error: Message of this error
    """

    # Not a test class, although its name matches pytest's discovery pattern
    __test__ = False

    path: str
    exit_code: int
    summary: RunSummary | None = None
    error: str | None = None


def write_junit(file: Path, results: Iterable[TestFileResult]) -> int:
    """Write the report of several test files, replacing the file.

    Each test file is a test suite, in which each execution and each match is a test case.

    Returns:
        The exit code ``OK``

    Raises:
        CliError: If the file cannot be written
    """
    root = ET.Element("testsuites")
    for result in results:
        root.append(_suite(result))
    ET.indent(root)
    write_file(file, f'<?xml version="1.0" encoding="utf-8"?>\n{ET.tostring(root, encoding="unicode")}\n')
    return ExitCode.OK


def _suite(result: TestFileResult) -> ET.Element:
    """Return the test suite of a test file."""
    suite = ET.Element("testsuite", name=_clean(result.path))
    summary = result.summary
    if result.error is not None:
        _add_case(suite, result.path, "pseudotest", "error", result.error)
    elif summary is None:
        _add_case(suite, result.path, "pseudotest", "skipped", "No input selected")
    elif not summary.enabled:
        _add_case(suite, result.path, summary.name, "skipped", "Test disabled")
    else:
        for input_result in summary.inputs:
            _add_input(suite, f"{result.path}.{input_result.name}", input_result)

    suite.set("tests", str(len(suite)))
    for attribute, tag in [("failures", "failure"), ("errors", "error"), ("skipped", "skipped")]:
        suite.set(attribute, str(len(suite.findall(f"testcase/{tag}"))))
    suite.set("time", f"{sum(i.elapsed for i in summary.inputs) if summary else 0:.3f}")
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
