"""Masks for the parts of the output files that legitimately change between two runs, such as a date or a version.

A masks file is a YAML list of masks. Each one has a ``mask``, a regular expression whose groups are hidden, a ``file``
pattern, and optionally the only ``line`` it applies to.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from pseudotest.config import yaml
from pseudotest.exceptions import UsageError

_MASK_KEYS = {"file", "line", "mask"}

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


def _parse_mask(definition: Any, where: str) -> Mask:
    """Return the mask described by an element of a masks file.

    Raises:
        UsageError: If the definition is not valid
    """
    if not isinstance(definition, Mapping):
        raise UsageError(f"{where} must be a mapping")
    unknown_keys = [key for key in definition if key not in _MASK_KEYS]
    if unknown_keys:
        raise UsageError(f"Unknown parameter '{unknown_keys[0]}' in {where}")
    for key in ("file", "mask"):
        if not isinstance(definition.get(key), str):
            raise UsageError(f"{where} needs a '{key}', which must be a string")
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


def load_masks(file: Path) -> list[Mask]:
    """Load the masks of a masks file.

    Raises:
        UsageError: If the file is missing or is not a valid list of masks
    """
    if not file.is_file():
        raise UsageError(f"Masks file not found: {file}")
    try:
        with file.open(encoding="utf-8") as f:
            data = yaml.load(f)
    except Exception as e:
        raise UsageError(f"Failed to load masks file {file}: {e}") from e
    if not isinstance(data, list):
        raise UsageError(f"Masks file {file} must contain a list of masks")
    return [_parse_mask(definition, f"mask {i} of {file}") for i, definition in enumerate(data, 1)]


def mask_text(path: str, text: str, masks: list[Mask]) -> str:
    """Return the *text* of the file *path* with everything the *masks* hide replaced by markers."""
    file_masks = [mask for mask in masks if fnmatchcase(path, mask.file)]
    if not file_masks:
        return text
    lines = text.split("\n")
    for mask in file_masks:
        numbers = range(len(lines)) if mask.line is None else range(mask.line - 1, min(mask.line, len(lines)))
        for i in numbers:
            lines[i] = mask.apply(lines[i])
    return "\n".join(lines)
