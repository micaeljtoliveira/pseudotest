"""Comparison of a file containing a table of values with a reference file."""

from collections.abc import Iterator
from typing import NamedTuple

from pseudotest.comparator import absolute_tolerance, compare, complex_part
from pseudotest.value_extractors import split_fields


class _Row(NamedTuple):
    """Line of a table, with its 1-based number in the file."""

    line: int
    fields: list[str]


def _read_rows(lines: list[str]) -> list[_Row]:
    """Return the rows of a table, ignoring the empty lines and those starting with ``#``."""
    return [_Row(i, split_fields(line)) for i, line in enumerate(lines, 1) if line.strip() and line.strip()[0] != "#"]


def has_values(lines: list[str]) -> bool:
    """Whether a table has at least one row."""
    return bool(_read_rows(lines))


def find_table_difference(
    calculated: list[str],
    reference: list[str],
    field: int | None = None,
    tolerance: float | None = None,
    relative: float | None = None,
) -> str | None:
    """Compare two tables value by value, like :func:`~pseudotest.comparator.compare`, except that equal numbers match.

    Args:
        calculated: Lines of the file to check
        reference: Lines of the reference file
        field: The only field to compare, 1-based, or None to compare all of them
        tolerance: Absolute tolerance
        relative: Tolerance relative to each reference value

    Returns:
        The description of the differences, or None if there is none

    Examples:
        >>> find_table_difference(["# x y", "1 2.50"], ["1 2.52"])
        '1 value differs, by up to 0.02. The first one is in line 2, field 2: 2.50 instead of 2.52 (Values differ)'
    """
    rows, reference_rows = _read_rows(calculated), _read_rows(reference)
    if len(rows) != len(reference_rows):
        return f"The number of lines with values is {len(rows)} instead of {len(reference_rows)}"

    problems = []
    differences = []
    for row, reference_row in zip(rows, reference_rows, strict=True):
        if len(row.fields) != len(reference_row.fields):
            return f"Line {row.line} has {len(row.fields)} fields instead of {len(reference_row.fields)}"
        if field and field > len(row.fields):
            return f"No field {field} in line {row.line}, which has {len(row.fields)}"
        for number, value, expected in _values(row, reference_row, field):
            # Most values are the same, and comparing numbers is slow
            if value == expected:
                continue
            comparison = compare(value, expected, absolute_tolerance(tolerance, relative, expected))
            # Equal values match whatever their precision, as the columns of a table can have different ones
            if not comparison.passed and comparison.difference != 0:
                # Texts have no difference
                differences += [] if comparison.difference is None else [comparison.difference]
                problems.append(f"line {row.line}, field {number}: {value} instead of {expected} ({comparison.reason})")
    if not problems:
        return None
    count = "1 value differs" if len(problems) == 1 else f"{len(problems)} values differ"
    largest = f", by up to {max(differences):g}" if differences else ""
    return f"{count}{largest}. The first one is in {problems[0]}"


def _values(row: _Row, reference_row: _Row, field: int | None) -> Iterator[tuple[int, str, str]]:
    """Yield the number of each field to compare, with its calculated and reference values."""
    for number, (value, expected) in enumerate(zip(row.fields, reference_row.fields, strict=True), 1):
        if field in (None, number):
            yield number, complex_part(value), complex_part(expected)
