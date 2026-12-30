"""Comparison of a file containing a table of values with a reference file."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import zip_longest
from math import isfinite, isnan
from typing import Any, NamedTuple

from pseudotest.comparator import absolute_tolerance, compare, complex_part, parse_number, quick_compare
from pseudotest.value_extractors import split_fields


class TableFormat(NamedTuple):
    """Lines of a file that are not rows of its table, besides the empty ones.

    Attributes:
        comment: Characters starting a comment line
        skip_lines: Number of lines at the start of the file
    """

    comment: str = "#"
    skip_lines: int = 0

    @classmethod
    def of(cls, params: Mapping[str, Any]) -> "TableFormat":
        """Return the format given by the parameters of a match."""
        return cls(params.get("comment", "#"), params.get("skip_lines", 0))


NO_HEADER = TableFormat()


class Row(NamedTuple):
    """Line of a table, with its 1-based number in the file."""

    line: int
    fields: list[str]


def read_rows(lines: list[str], table_format: TableFormat = NO_HEADER) -> list[Row]:
    """Return the rows of a table."""
    comment, start = table_format
    return [
        Row(i, split_fields(line))
        for i, line in enumerate(lines[start:], start + 1)
        if line.strip() and line.strip()[0] not in comment
    ]


def has_values(lines: list[str], table_format: TableFormat = NO_HEADER) -> bool:
    """Whether a table has at least one row."""
    return bool(read_rows(lines, table_format))


def find_lost_number(calculated: list[str], reference: list[str], table_format: TableFormat) -> str | None:
    """Return the first value that should be a number, if any.

    It is a text or a nan in the place of a number of the reference table, or, in a line or a field that this table does
    not have, a nan or a Fortran overflow, such as ``***``.
    """
    rows, reference_rows = (read_rows(lines, table_format) for lines in (calculated, reference))
    known = {value for row in reference_rows for value in row.fields}
    for row, reference_row in zip_longest(rows, reference_rows[: len(rows)]):
        expected_values = reference_row.fields[: len(row.fields)] if reference_row else []
        for value, expected in zip_longest(row.fields, expected_values):
            if value == expected:
                continue
            is_lost = _is_broken(value) and value not in known if expected is None else _is_finite(expected)
            if is_lost and not _is_finite(value):
                return str(value)
    return None


def _is_broken(text: str) -> bool:
    number = parse_number(complex_part(text))
    return isnan(number) if number is not None else "*" in text and not text.strip("()+-*")


def _is_finite(text: str) -> bool:
    number = parse_number(complex_part(text))
    return number is not None and isfinite(number)


def find_table_difference(
    calculated: list[str],
    reference: list[str],
    field: int | None = None,
    tolerance: float | None = None,
    relative: float | None = None,
    field_tolerances: Mapping[int, float] | None = None,
    table_format: TableFormat = NO_HEADER,
) -> str | None:
    """Compare two tables value by value, like :func:`~pseudotest.comparator.compare`, except that equal numbers match.

    Args:
        calculated: Lines of the file to check
        reference: Lines of the reference file
        field: The only field to compare, 1-based or from the last one when negative, or None to compare all of them
        tolerance: Absolute tolerance
        relative: Tolerance relative to each reference value
        field_tolerances: Absolute tolerances of some fields, numbered like *field*, instead of the two others
        table_format: Which lines of the two files are not compared

    Returns:
        The description of the differences, or None if there is none

    Examples:
        >>> find_table_difference(["# x y", "1 2.50"], ["1 2.52"])
        '1 value differs, by up to 0.02. The first one is in line 2, field 2: 2.50 instead of 2.52 (Values differ)'
    """
    rows, reference_rows = read_rows(calculated, table_format), read_rows(reference, table_format)
    if len(rows) != len(reference_rows):
        return f"The number of lines with values is {len(rows)} instead of {len(reference_rows)}"

    tolerances = field_tolerances or {}
    size = max((len(row.fields) for row in reference_rows), default=0)
    if missing := next((number for number in tolerances if abs(number) > size), None):
        return f"No line has the field {missing} of 'field_tol'"

    problems = _Problems()
    for row, reference_row in zip(rows, reference_rows, strict=True):
        if len(row.fields) != len(reference_row.fields):
            return f"Line {row.line} has {len(row.fields)} fields instead of {len(reference_row.fields)}"
        if field and abs(field) > len(row.fields):
            return f"No field {field} in line {row.line}, which has {len(row.fields)}"
        for number, value, expected in _values(row, reference_row, field):
            # Most values are the same, and comparing numbers is slow
            if value != expected:
                key = next((key for key in (number, number - 1 - len(row.fields)) if key in tolerances), None)
                own = (tolerance, relative) if key is None else (tolerances[key], None)
                problems.check(row.line, number, value, expected, *own)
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
