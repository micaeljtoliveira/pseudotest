"""YAML report generation for pseudotest.

The :class:`ReportWriter` class is responsible for building structured
report entries from match results and writing the final YAML report to
disk.  Extracting this into its own module follows the Single
Responsibility Principle — the runner orchestrates tests while the
report writer owns serialisation.
"""

import io
import logging
from collections import ChainMap
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from pseudotest.config import write_file, yaml
from pseudotest.config_updater import cast_like
from pseudotest.exceptions import UsageError
from pseudotest.matchers import internal_keys, reserved_keys
from pseudotest.results import InputResult, MatchResult


class ReportWriter:
    """Builds and writes YAML execution reports.

    Collects per-input results during a test run and serialises the
    complete report to a YAML file when :meth:`write` is called.
    """

    @staticmethod
    def build_match_entry(result: MatchResult) -> dict[str, Any]:
        """Build a report entry for a single leaf match.

        Includes the original match parameters, in their order with the
        inherited ones first, with the reference value replaced by the
        calculated value, cast to the same type as the reference, and the
        reference value under ``reference``. Then come the status of the
        match and, when it failed, the reason.
        """
        entry: dict[str, Any] = {}
        reported_keys = reserved_keys() - internal_keys()
        for key in result.params:
            if key in reported_keys:
                if key == result.reference_key:
                    entry[key] = cast_like(result.calculated, result.reference)
                    entry["reference"] = result.reference
                else:
                    entry[key] = result.params[key]
        entry["status"] = result.status
        if result.reason:
            entry["reason"] = result.reason
        return entry

    @staticmethod
    def build_input_entry(
        input_scope: ChainMap[str, Any],
        expected_failure: bool | int,
        result: InputResult,
    ) -> dict[str, Any]:
        """Build the per-input report dict (before matches are appended)."""
        entry = {
            "InputMethod": input_scope.get("InputMethod", "argument"),
            "Processors": input_scope.get("Processors", 1),
            "ExpectedFailure": expected_failure,
            "Execution": result.status,
            "Elapsed time": round(result.elapsed, 3),
        }
        if result.known_failure:
            entry["KnownFailure"] = result.known_failure
        if result.execution_error:
            entry["reason"] = result.execution_error
        return entry

    @staticmethod
    def build_skipped_entry(result: InputResult) -> dict[str, Any]:
        """Build the report dict of an input that was not run."""
        entry = {"Enabled": False} if not result.enabled else {"Execution": "skip"}
        return entry | {"reason": result.skip_reason}

    @staticmethod
    def write(
        report_file: str,
        test_file_path: str,
        test_config_data: Mapping[str, Any],
        report_inputs: dict[str, Any],
        enabled: bool | None = None,
        tolerance_factor: float = 1,
    ) -> None:
        """Serialise the full report to *report_file*.

        Args:
            report_file: Destination path for the YAML report.
            test_file_path: Original test file path as passed on the CLI.
            test_config_data: Parsed top-level test configuration dict.
            report_inputs: Per-input result dicts keyed by input filename.
            enabled: Whether the test is enabled (default: as in its configuration).
            tolerance_factor: Factor that multiplied the tolerances, which is only written if it is not 1.
        """
        test_file_key = test_file_path.removeprefix("./")
        report = {
            test_file_key: {
                "Name": test_config_data["Name"],
                "Enabled": test_config_data.get("Enabled", True) if enabled is None else enabled,
                "Executable": test_config_data.get("Executable", ""),
                **({} if tolerance_factor == 1 else {"Tolerance factor": tolerance_factor}),
                "Inputs": report_inputs,
            }
        }
        append_report(report_file, report)


def load_report(file: Path, command: str) -> list[Mapping[str, Any]]:
    """Return the documents of a report.

    Args:
        file: Report
        command: Command that wrote it, for the error messages

    Raises:
        UsageError: If the file cannot be read, or does not have mappings
    """
    try:
        # Much faster than the reader of the test files, which keeps their format
        documents = list(YAML(typ="safe").load_all(file.read_text(encoding="utf-8")))
    except Exception as e:
        raise UsageError(f"Failed to load report {file}: {e}") from e
    if not all(isinstance(document, Mapping) for document in documents):
        raise UsageError(f"{file} is not a report of {command}")
    return documents


def append_report(report_file: str, report: dict[str, Any]) -> None:
    """Append the *report* of a run to a file, as its own YAML document.

    Raises:
        CliError: If the file cannot be written
    """
    out = io.StringIO()
    yaml.dump(report, out)
    write_file(Path(report_file), f"---\n{out.getvalue()}", "a")
    logging.info(f"Report written to {report_file}")
