"""Inputs that passed according to a report, which ``--failed`` does not run again."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pseudotest.exceptions import UsageError
from pseudotest.report import load_report


def passed_inputs(report: Path, tolerance_factor: float = 1) -> dict[str, list[str]]:
    """Return the names of the inputs that passed the last time they ran, by test file.

    Args:
        report: Report of ``pseudotest`` or ``pseudotest-update``, with the results of one or several runs
        tolerance_factor: Factor of the tolerances. What passed with a larger one could fail

    Raises:
        UsageError: If the file cannot be read, or is not such a report
    """
    passed: dict[str, dict[str, bool]] = {}
    for document in load_report(report, "pseudotest"):
        for test_file, test in document.items():
            if isinstance(test, Mapping) and "reason" in test and "Inputs" not in test:
                # It was not run to the end, so that the older results do not count
                passed.pop(str(test_file), None)
                continue
            try:
                is_strict = test.get("Tolerance factor", 1) <= tolerance_factor
                results = {str(name): _has_passed(entry) and is_strict for name, entry in test["Inputs"].items()}
            except (AttributeError, KeyError, TypeError) as e:
                raise UsageError(f"The report of '{test_file}' in {report} is not one of pseudotest") from e
            passed.setdefault(str(test_file), {}).update(results)
    return {test_file: [name for name, value in results.items() if value] for test_file, results in passed.items()}


def _has_passed(entry: Mapping[str, Any]) -> bool:
    """Whether an input was run, and its execution and all its matches passed. A known failure did not.

    Raises:
        KeyError: If the entry is not that of an input that was run or skipped by ``pseudotest``
    """
    if entry.get("Enabled") is False:
        return False
    return entry["Execution"] == "pass" and _matches_passed(entry.get("Matches") or {})


def _matches_passed(entries: Mapping[str, Any]) -> bool:
    """Whether all the matches of a mapping, which can be groups, passed."""
    # The status of a match is a text, and a group can contain a match called 'status'
    return all(
        entry["status"] == "pass" if isinstance(entry.get("status"), str) else _matches_passed(entry)
        for entry in entries.values()
    )
