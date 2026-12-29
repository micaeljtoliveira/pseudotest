"""Comparison of a file containing a table of values with a reference file."""

from collections.abc import Iterator
from dataclasses import dataclass
from math import isnan
from typing import NamedTuple

from pseudotest.comparator import absolute_tolerance, compare, complex_part, quick_compare
from pseudotest.value_extractors import split_fields


class Row(NamedTuple):
    """Line of a table, with its 1-based number in the file."""

    line: int
    fields: list[str]


def read_rows(lines: list[str]) -> list[Row]:
    """Return the rows of a table, ignoring the empty lines and those starting with ``#``."""
    return [Row(i, split_fields(line)) for i, line in enumerate(lines, 1) if line.strip() and line.strip()[0] != "#"]


def has_values(lines: list[str]) -> bool:
    """Whether a table has at least one row."""
    return bool(read_rows(lines))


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
        field: The only field to compare, 1-based or from the last one when negative, or None to compare all of them
        tolerance: Absolute tolerance
        relative: Tolerance relative to each reference value

    Returns:
        The description of the differences, or None if there is none

    Examples:
        >>> find_table_difference(["# x y", "1 2.50"], ["1 2.52"])
        '1 value differs, by up to 0.02. The first one is in line 2, field 2: 2.50 instead of 2.52 (Values differ)'
    """
    rows, reference_rows = read_rows(calculated), read_rows(reference)
    if len(rows) != len(reference_rows):
        return f"The number of lines with values is {len(rows)} instead of {len(reference_rows)}"

    problems = _Problems()
    for row, reference_row in zip(rows, reference_rows, strict=True):
        if len(row.fields) != len(reference_row.fields):
            return f"Line {row.line} has {len(row.fields)} fields instead of {len(reference_row.fields)}"
        if field and abs(field) > len(row.fields):
            return f"No field {field} in line {row.line}, which has {len(row.fields)}"
        for number, value, expected in _values(row, reference_row, field):
            # Most values are the same, and comparing numbers is slow
            if value != expected:
                problems.check(row.line, number, value, expected, tolerance, relative)
    return problems.description() if problems.count else None


@dataclass
class _Problems:
    """Values of a table that differ from the reference.

    Attributes:
        count: Number of values
        first: Description of the first one
        largest: Largest difference between numbers, if any
        farthest: The two numbers with this difference
    """

    count: int = 0
    first: str = ""
    largest: float | None = None
    farthest: tuple[str, str] = ("", "")

    def check(
        self, line: int, field: int, value: str, expected: str, tolerance: float | None, relative: float | None
    ) -> None:
        """Compare a value with the *expected* one, and count it if it differs."""
        comparison = quick_compare(value, expected, tolerance, relative)
        # The first value that differs is described with the reason
        if comparison is None or not (comparison.passed or self.count):
            comparison = compare(value, expected, absolute_tolerance(tolerance, relative, expected))
        # Equal values match whatever their precision, as the columns of a table can have different ones
        if comparison.passed or comparison.difference == 0:
            return
        if not self.count:
            self.first = f"line {line}, field {field}: {value} instead of {expected} ({comparison.reason})"
        self.count += 1
        # Texts have no difference, and no number is larger than a nan
        difference = comparison.difference
        if difference is not None and (self.largest is None or isnan(difference) or difference > self.largest):
            self.largest, self.farthest = difference, (value, expected)

    def description(self) -> str:
        """Return the number of values that differ, and by how much, with the first one."""
        count = "1 value differs" if self.count == 1 else f"{self.count} values differ"
        largest = ""
        if self.largest is not None:
            # The quick comparison has rounding errors
            largest = f", by up to {compare(*self.farthest).difference:g}"
        return f"{count}{largest}. The first one is in {self.first}"


def _values(row: Row, reference_row: Row, field: int | None) -> Iterator[tuple[int, str, str]]:
    """Yield the number of each field to compare, with its calculated and reference values."""
    for number, (value, expected) in enumerate(zip(row.fields, reference_row.fields, strict=True), 1):
        if field in (None, number, number - 1 - len(row.fields)):
            yield number, complex_part(value), complex_part(expected)
