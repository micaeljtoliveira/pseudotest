"""Masks for the parts of the output files that legitimately change between two runs, such as a date or a version.

A masks file is a YAML list. Each element has a ``file`` pattern and either a ``mask``, a regular expression whose
groups are hidden, optionally only in one ``line``, or ``ignore: true``, or the tolerances ``tol`` and ``rtol`` of the
numbers.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from pseudotest.comparator import absolute_tolerance, number_difference
from pseudotest.config import load_yaml
from pseudotest.exceptions import UsageError
from pseudotest.schema import COUNT

_MASK_KEYS = {"file", "line", "mask", "ignore", "tol", "rtol"}

# A number that is not a part of a word or of another number, with the exponents of Fortran
_NUMBER = re.compile(
    r"(?<![\w.])[+-]?(?:(?:\d+\.\d*|\.\d+)[+-]\d{3}|(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?)(?![\w.])"
)

# Replaces the masked text. Text files do not contain it, so that a masked line only equals another masked line.
_MASKED = "\0"


@dataclass(frozen=True)
class Mask:
    """Text to ignore in the lines of some files.

    Attributes:
        file: Pattern of the paths of the files, relative to the working directory
        regex: Expression searched in each line, whose groups are masked in every match
        line: 1-based number of the only line masked, or ``None`` for every line
    """

    file: str
    regex: re.Pattern[str]
    line: int | None = None

    def apply(self, line: str) -> str:
        """Return *line* with the text matched by the groups replaced by markers, for every match in the line.

        Groups that touch or overlap share a marker, so that it does not show which of them were empty.

        >>> Mask("*", re.compile(r"on (\\S+)")).apply("run on 2026-01-01 by me, on 4 cores")
        'run on \\x00 by me, on \\x00 cores'
        """
        groups = range(1, self.regex.groups + 1)
        # Groups that took no part in the match have a negative span
        spans = [
            found.span(group) for found in self.regex.finditer(line) for group in groups if found.start(group) >= 0
        ]
        masked = ""
        position = -1
        for start, end in sorted(spans):
            if start > position:
                masked += line[max(position, 0) : start] + _MASKED
            position = max(position, end)
        return masked + line[max(position, 0) :]


@dataclass(frozen=True)
class Ignored:
    """Files that are not compared.

    Attributes:
        file: Pattern of their paths, relative to the working directory
    """

    file: str


@dataclass(frozen=True)
class NumberTolerance:
    """Tolerances of the numbers of some files.

    Attributes:
        file: Pattern of the paths of the files, relative to the working directory
        absolute: Largest difference
        relative: Largest difference relative to the number of the baseline
    """

    file: str
    absolute: float | None = None
    relative: float | None = None

    def accepts(self, line: str, other: str) -> bool:
        """Whether two lines only differ by their spacing and by numbers that are close enough.

        >>> NumberTolerance("*", 0.1).accepts("E =  9.95 eV", "E = 10.00 eV")
        True
        >>> NumberTolerance("*", 0.1).accepts("E =  9.95 eV", "E = 10.00 Ry")
        False
        """
        # Between two texts, there is a number in both lines
        if _texts(line) != _texts(other):
            return False
        pairs = zip(_NUMBER.findall(line), _NUMBER.findall(other), strict=True)
        return all(a == b or number_difference(b, a) <= self._largest_difference(a) for a, b in pairs)

    def _largest_difference(self, number: str) -> Decimal:
        # In decimal arithmetic, as the difference
        return Decimal(repr(float(absolute_tolerance(self.absolute, self.relative, number) or 0)))


Rule = Mask | Ignored | NumberTolerance


def _texts(line: str) -> list[str]:
    """Return the texts between the numbers of a line, with a space instead of each blank."""
    return [" ".join(text.split()) for text in _NUMBER.split(line)]


def hide_numbers(line: str) -> str:
    """Return a line with a marker, which is not that of a masked text, instead of each number and the blanks around it.

    >>> hide_numbers("  E1 = -1.5D+00  2")
    'E1 =\\x00#\\x00#'
    """
    return f"{_MASKED}#".join(_texts(line))


def _parse_rule(definition: Any, where: str) -> Rule:
    """Return the rule described by an element of a masks file.

    Raises:
        UsageError: If the definition is not valid
    """
    if not isinstance(definition, Mapping):
        raise UsageError(f"{where} must be a mapping")
    unknown_keys = [key for key in definition if key not in _MASK_KEYS]
    if unknown_keys:
        raise UsageError(f"Unknown parameter '{unknown_keys[0]}' in {where}")
    if not isinstance(definition.get("file"), str):
        raise UsageError(f"{where} needs a 'file', which must be a string")
    if "ignore" in definition or "tol" in definition or "rtol" in definition:
        return _parse_other_rule(definition, where)
    if not isinstance(definition.get("mask"), str):
        raise UsageError(f"{where} needs a 'mask', which must be a string, 'ignore: true', 'tol' or 'rtol'")
    line = definition.get("line")
    if line is not None and (not isinstance(line, int) or isinstance(line, bool) or line < 1):
        raise UsageError(f"The 'line' of {where} must be a positive integer")
    try:
        regex = re.compile(definition["mask"])
    except (re.error, OverflowError, RecursionError) as e:
        raise UsageError(f"The 'mask' of {where} is not a valid regular expression: {e}") from e
    if regex.groups == 0:
        raise UsageError(f"The 'mask' of {where} has no group: only the text matched by groups is masked")
    return Mask(definition["file"], regex, line)


def _parse_other_rule(definition: Mapping[str, Any], where: str) -> Ignored | NumberTolerance:
    """Return the rule described by an element that has no mask."""
    if "ignore" in definition:
        if definition["ignore"] is not True:
            raise UsageError(f"The 'ignore' of {where} must be true")
        used = {"file", "ignore"}
    else:
        used = {"file", "tol", "rtol"}
    for key, value in definition.items():
        if key not in used:
            raise UsageError(f"'{key}' of {where} cannot be used with '{'ignore' if 'ignore' in used else 'tol'}'")
        if key in ("tol", "rtol") and not COUNT.accepts(value):
            raise UsageError(f"The '{key}' of {where} must be {COUNT.description}")
    if "ignore" in used:
        return Ignored(definition["file"])
    return NumberTolerance(definition["file"], definition.get("tol"), definition.get("rtol"))


def load_masks(file: Path) -> list[Rule]:
    """Load the rules of a masks file.

    Raises:
        UsageError: If the file is missing or is not a valid list of masks
    """
    _, data = load_yaml(file, "masks file")
    if not isinstance(data, list):
        raise UsageError(f"Masks file {file} must contain a list of masks")
    return [_parse_rule(definition, f"mask {i} of {file}") for i, definition in enumerate(data, 1)]


def is_ignored(path: str, rules: list[Rule]) -> bool:
    """Whether the file *path* is not compared."""
    return any(isinstance(rule, Ignored) and fnmatchcase(path, rule.file) for rule in rules)


def tolerances(path: str, rules: list[Rule]) -> list[NumberTolerance]:
    """Return the tolerances of the numbers of the file *path*, of which any can be used."""
    return [rule for rule in rules if isinstance(rule, NumberTolerance) and fnmatchcase(path, rule.file)]


def mask_text(path: str, text: str, masks: list[Rule]) -> str:
    """Return the *text* of the file *path* with everything the *masks* hide replaced by markers."""
    file_masks = [mask for mask in masks if isinstance(mask, Mask) and fnmatchcase(path, mask.file)]
    if not file_masks:
        return text
    lines = text.split("\n")
    for mask in file_masks:
        numbers = range(len(lines)) if mask.line is None else range(mask.line - 1, min(mask.line, len(lines)))
        for i in numbers:
            lines[i] = mask.apply(lines[i])
    return "\n".join(lines)
