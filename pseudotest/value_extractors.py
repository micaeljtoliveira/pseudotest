"""Value extraction helpers for line, field, and column parsing.

Contains pure functions that extract text fragments from file content. No I/O, no display, and no comparison logic
should be included here.
"""

import re
from collections.abc import Callable
from itertools import islice

# Fields are separated by whitespace or commas
_SEPARATOR = re.compile(r"\s*,\s*|\s+")

# A number, or the start of one. The dash of 'run-12' is not a sign.
_NUMBER_IN_TEXT = re.compile(r"((?<![\w.])[+-])?(?<![\d.])(\d+\.?\d*|\.\d+)([eEdD][+-]?\d+)?")


def get_target_line(lines: list[str], line_num: int) -> str | None:
    """Return the line at the index *line_num*, or None if it does not exist.

    The index is that of a Python list, 0-based from the start or negative from the end. The 1-based ``line`` match
    parameter is converted to this index by the matchers.

    >>> get_target_line(["first", "second", "third"], -1)
    'third'
    """
    return lines[line_num] if -len(lines) <= line_num < len(lines) else None


def find_occurrence(lines: list[str], contains: Callable[[str], object], occurrence: int = 1) -> int | None:
    """Return the index of a line accepted by *contains*, or None if there is no such line.

    Args:
        lines: File content as list of lines
        contains: Function telling whether a line is one of those searched for
        occurrence: Which of these lines to return, 1-based, or from the last one when negative

    Examples:
        >>> lines = ["step 1", "done", "step 2", "step 3"]
        >>> find_occurrence(lines, lambda line: "step" in line, 2)
        2
        >>> find_occurrence(lines, lambda line: "step" in line, -1)
        3
        >>> find_occurrence(lines, lambda line: "step" in line, 4) is None
        True
    """
    indices = range(len(lines)) if occurrence > 0 else reversed(range(len(lines)))
    return next(islice((i for i in indices if contains(lines[i])), abs(occurrence) - 1, None), None)


def split_fields(line: str) -> list[str]:
    """Return the fields of a line, which are separated by whitespace or commas.

    >>> split_fields(" 1.0 2.0, 3.0")
    ['1.0', '2.0', '3.0']
    """
    return _SEPARATOR.split(line.strip())


def extract_field_from_line(line: str, field_num: int) -> str | None:
    """Extract a specific field from a line, splitting on whitespace or commas.

    Splits the line on whitespace sequences or commas (with optional surrounding
    whitespace) and returns the field at the specified position.  Similar to:
    ``awk '{print $N}'`` where *N* is the field number, but also treating commas
    as field separators.  Two consecutive commas produce an empty field between
    them.

    Args:
        line: Line content to extract field from
        field_num: 1-indexed field position after splitting, or from the last one when negative

    Returns:
        Content of the specified field as string (may be empty for consecutive
        commas), or None if field number is out of bounds

    Examples:
        >>> extract_field_from_line("first second third", 2)
        'second'
        >>> extract_field_from_line("first,second,third", 2)
        'second'
        >>> extract_field_from_line("a,,b", 2)
        ''
        >>> extract_field_from_line("first second third", -1)
        'third'
        >>> extract_field_from_line("first second third", 5) is None
        True
    """
    fields = split_fields(line)
    index = field_num - 1 if field_num > 0 else field_num
    return fields[index] if -len(fields) <= index < len(fields) else None


def extract_column_from_line(line: str, column_pos: int) -> str | None:
    """Extract first token starting from a specific column position in a line.

    Similar to the shell command: ``cut -c<column>- | awk '{print $1}'``
    Extracts a substring from the specified column position to the end of the
    line, then returns the first token from that substring.  Tokens are
    delimited by whitespace or commas (with optional surrounding whitespace).

    Args:
        line: Line content to extract token from
        column_pos: 1-indexed character position to start extraction

    Returns:
        First token from the specified position,
        empty string if no tokens found after column position,
        or None if column position is out of bounds

    Examples:
        >>> extract_column_from_line("  hello world test", 3)
        'hello'
        >>> extract_column_from_line("  hello world test", 8)
        'world'
        >>> extract_column_from_line("  hello,world test", 3)
        'hello'
        >>> extract_column_from_line("short", 10) is None
        True
        >>> extract_column_from_line("   ", 1)
        ''
    """
    if column_pos > len(line.rstrip("\n")):
        return None
    return _SEPARATOR.split(line[column_pos - 1 :].lstrip())[0]


def number_cut_by_column(line: str, column_pos: int) -> str | None:
    """Return the number that starts before *column_pos* and goes on after it, or None if there is none.

    A number written with one more digit, or with a sign, than expected starts before the column: reading it from there
    would give another number.

    Examples:
        >>> number_cut_by_column("gap -1.0342 eV", 6)
        '-1.0342'
        >>> number_cut_by_column("V11.0342", 3)
        '11.0342'
        >>> number_cut_by_column("gap=1.0342 eV", 5) is None
        True
    """
    for token in _NUMBER_IN_TEXT.finditer(line):
        if token.start() < column_pos - 1 < token.end():
            return token.group()
    return None
