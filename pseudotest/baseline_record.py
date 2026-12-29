"""Record of the outputs of a baseline, for ``pseudotest-record``.

A record is a small TOML file kept with the sources. It has a hash for each test file, made from the digests of the
outputs in the reports of ``pseudotest-compare``, and values describing the baseline, e.g. its commit::

    commit = "0c2b68b"

    [hashes]
    "tests/solver.yaml" = "5891b5b5..."
"""

import hashlib
import json
import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from pseudotest.exceptions import UsageError
from pseudotest.executor import is_expected_exit

_HEADER = """\
# Record of the outputs of a baseline, written by pseudotest-record from the reports of pseudotest-compare. Each hash
# covers the names and the contents of all the files written by the inputs of a test file.
"""

# Table of the hashes, which cannot be the name of a value
_HASHES = "hashes"

_KEY = re.compile(r"[A-Za-z0-9_-]+")
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass
class BaselineRecord:
    """Outputs of a baseline.

    Attributes:
        values: Values describing the baseline, by key
        hashes: Hash of the outputs of each test file, by path
    """

    values: dict[str, str] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)

    def to_toml(self) -> str:
        """Return the text of the record, with the test files in the order of their names."""
        lines = [f"{key} = {_toml_string(value)}" for key, value in self.values.items()]
        lines += ["", f"[{_HASHES}]"] if lines else [f"[{_HASHES}]"]
        lines += [f"{_toml_string(path)} = {_toml_string(self.hashes[path])}" for path in sorted(self.hashes)]
        return _HEADER + "\n".join(lines) + "\n"

    def differences(self, other: "BaselineRecord") -> list[str]:
        """Return how the outputs and the values of *other* differ from this record, one line for each difference.

        The values that *other* does not have are ignored.
        """
        lines = []
        for key, value in other.values.items():
            if key not in self.values:
                lines.append(f"{key}: not in the record")
            elif value != self.values[key]:
                lines.append(f"{key}: {value!r} instead of {self.values[key]!r}")
        for path in sorted(self.hashes.keys() | other.hashes.keys()):
            if path not in other.hashes:
                lines.append(f"{path}: in the record, but not in the reports")
            elif path not in self.hashes:
                lines.append(f"{path}: in the reports, but not in the record")
            elif self.hashes[path] != other.hashes[path]:
                lines.append(f"{path}: different outputs")
        return lines


def parse_values(definitions: Iterable[str]) -> dict[str, str]:
    """Return the values given on the command line as ``KEY=VALUE``.

    Raises:
        UsageError: If one of them is not valid, or a key is given twice

    >>> parse_values(["commit=0c2b68b", "flags=-O2 -g=3"])
    {'commit': '0c2b68b', 'flags': '-O2 -g=3'}
    """
    values: dict[str, str] = {}
    for definition in definitions:
        key, separator, value = definition.partition("=")
        if not separator or not _KEY.fullmatch(key) or key == _HASHES:
            raise UsageError(
                f"Invalid value '{definition}': it must be KEY=VALUE, with a KEY made of letters, digits, '_' and '-', "
                f"other than '{_HASHES}'"
            )
        if key in values:
            raise UsageError(f"The value of '{key}' is given twice")
        values[key] = value
    return values


def load_record(file: Path) -> BaselineRecord:
    """Load a record.

    Raises:
        UsageError: If the file cannot be read or is not a valid record
    """
    try:
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise UsageError(f"Failed to load record {file}: {e}") from e
    hashes = data.pop(_HASHES, None)
    if not isinstance(hashes, dict) or not all(_is_digest(value) for value in hashes.values()):
        raise UsageError(f"Record {file} must have a table '{_HASHES}' with a SHA-256 for each test file")
    for key, value in data.items():
        if not isinstance(value, str):
            raise UsageError(f"The value of '{key}' in record {file} must be a string")
    return BaselineRecord(data, hashes)


def read_reports(files: Iterable[Path], values: dict[str, str]) -> tuple[BaselineRecord, list[str]]:
    """Return the record of the baseline whose outputs are in reports of ``pseudotest-compare``.

    It comes with a line for each input that did not end as expected with the baseline, whose outputs mean nothing.

    Args:
        files: Reports
        values: Values describing the baseline

    Raises:
        UsageError: If a report cannot be read, is not one of ``pseudotest-compare``, or a test file is there twice
    """
    record = BaselineRecord(values)
    failures = []
    for file in files:
        for document in _load_documents(file):
            for path, test in document.items():
                if path in record.hashes:
                    raise UsageError(f"Test file '{path}' is reported twice: reports are appended to an existing file")
                try:
                    record.hashes[path] = _hash_outputs(test["Inputs"])
                    failures += [f"{path}: {failure}" for failure in _find_failures(test["Inputs"])]
                except (AttributeError, KeyError, TypeError) as e:
                    raise UsageError(f"The report of '{path}' in {file} is not one of pseudotest-compare") from e
    if not record.hashes:
        raise UsageError("The reports have no test file")
    return record, failures


def _load_documents(file: Path) -> list[Mapping[str, Any]]:
    """Return the documents of a report."""
    try:
        # Much faster than the reader of the test files, which keeps their format
        documents = list(YAML(typ="safe").load_all(file.read_text(encoding="utf-8")))
    except Exception as e:
        raise UsageError(f"Failed to load report {file}: {e}") from e
    if not all(isinstance(document, Mapping) for document in documents):
        raise UsageError(f"{file} is not a report of pseudotest-compare")
    return documents


def _hash_outputs(inputs: Mapping[str, Any]) -> str:
    """Return the hash of the outputs of a test file: the SHA-256 of a sorted list of their inputs, paths and digests.

    Raises:
        AttributeError, KeyError, TypeError: If the *inputs* are not those of a report
    """
    lines = []
    for name, result in inputs.items():
        for path, digest in result["Outputs"].items():
            if not _is_digest(digest):
                raise TypeError(f"Not a SHA-256: {digest}")
            lines.append(f"{name}\t{path}\t{digest}\n".encode())
    return hashlib.sha256(b"".join(sorted(lines))).hexdigest()


def _find_failures(inputs: Mapping[str, Any]) -> list[str]:
    """Return a line for each input that did not end as expected with the baseline.

    Raises:
        AttributeError, KeyError, TypeError: If the *inputs* are not those of a report
    """
    failures = []
    for name, result in inputs.items():
        exit_code = result["Exit codes"]["baseline"]
        if exit_code is None:
            failures.append(f"{name} did not complete with the baseline")
        elif not is_expected_exit(exit_code, result["ExpectedFailure"]):
            failures.append(f"{name} unexpectedly ended with exit code {exit_code} with the baseline")
    return failures


def _is_digest(value: Any) -> bool:
    """Whether a value is the text of a SHA-256."""
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _toml_string(text: str) -> str:
    """Return a TOML string, whose escapes are those of JSON, except that TOML also escapes the character DEL."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")
