"""In-place YAML configuration updates for pseudotest.

Provides three update modes:

- **tolerance**: Compute and set a tolerance that covers the observed
  difference, leaving reference values unchanged.
- **reference**: Replace reference values with the calculated values
  for *failing* matches only, leaving tolerances unchanged.
- **reference_all**: Replace reference values with the calculated values
  for *all* matches (passing and failing), leaving tolerances unchanged.

Updates are applied directly to the in-memory YAML data structure
(ruamel.yaml round-trip nodes), which
:meth:`pseudotest.config.TestConfig.save` writes back to the file.
"""

import io
import logging
import math
import re
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from decimal import ROUND_CEILING, Context, Decimal
from enum import StrEnum
from itertools import chain
from pathlib import Path
from typing import Any

from ruamel.yaml.comments import CommentedSeq

from pseudotest.comparator import (
    BOOL_STRINGS,
    QUOTED_NUMBER,
    QUOTED_STRINGS,
    absolute_tolerance,
    compare,
    get_precision,
    is_boolean,
    number_text,
    parse_number,
)
from pseudotest.config import check_writable, matches_pattern, merged_mappings, own_keys, yaml
from pseudotest.exceptions import CliError, ExtractionError, NoInputError
from pseudotest.left_files import LeftFiles
from pseudotest.match_tree import MatchGroup, MatchLeaf, leaves, named_leaves
from pseudotest.matchers import (
    is_left_over,
    is_table_match,
    non_updatable_keys,
    read_table,
    reference_keys,
    table_name,
    table_range,
)
from pseudotest.results import MatchResult
from pseudotest.tables import TableFormat, find_lost_number, has_values

# ---------------------------------------------------------------------------
# Tolerance computation
# ---------------------------------------------------------------------------


# Integers below it have an exact floating-point value
_LARGEST_INTEGER = 2**53


def compute_tolerance(difference: float) -> float:
    """Return a tolerance that covers *difference* with a 10 % safety margin.

    The result is rounded **up** to two significant figures so the YAML
    value stays compact and human-readable. It is infinite if it would
    be too large for a number.

    >>> compute_tolerance(0.0034)
    0.0038
    >>> compute_tolerance(1.7)
    1.9
    """
    if difference == 0:
        return 0.0
    # Rounding drops the noise of the floating-point operations before rounding up: -42.5050 - -42.5000 is
    # 0.005000000000002558, which would otherwise give 0.0056 instead of 0.0055
    padded = Context(prec=12).multiply(Decimal(repr(float(difference))), Decimal("1.1"))
    return float(Context(prec=2, rounding=ROUND_CEILING).plus(padded))


# ---------------------------------------------------------------------------
# Type casting
# ---------------------------------------------------------------------------

# A number as written in a YAML file: sign, mantissa with its decimals, and exponent with its sign
_NUMBER_FORMAT = re.compile(r"([+-]?)\d*(\.\d*)?(?:([eE])([+-]?)(\d+))?")


def cast_like(value_str: str | None, reference: Any) -> Any:
    """Cast *value_str* to the type of *reference*, keeping all its digits.

    An integer reference gets an integer only when the value is integral. Falls back to returning *value_str* unchanged
    when the cast fails.
    """
    if value_str is None:
        return None
    # YAML cannot write the subclasses of the texts
    value_str = str(value_str)
    if is_boolean(reference):
        return BOOL_STRINGS.get(value_str.strip().lower(), value_str)
    if isinstance(reference, QUOTED_STRINGS):
        return type(reference)(value_str)
    text = number_text(value_str)
    if not isinstance(reference, int | float):
        # YAML reads the numbers of Fortran, such as 1.5D+00, as text
        return value_str if text is None or number_text(reference) is None else yaml.load(text)

    if text is None or not math.isfinite(float(text)):
        # Infinity and nan, or a number too large to be one
        return float(text) if text and not any(c.isdigit() for c in text) else value_str
    if isinstance(reference, int) and float(text).is_integer():
        return int(Decimal(text))
    return yaml.load(text)


def format_like(value_str: str, reference: float) -> Any:
    """Return the number *value_str* with the notation and the number of decimals of *reference*.

    A number in scientific notation has one digit before the decimal point, whatever the reference has.

    >>> print(format_like("-42.50503", yaml.load("1.0000")))
    -42.505
    """
    found = _NUMBER_FORMAT.match(getattr(reference, "text", repr(reference)))
    assert found, "a finite number always has this format"
    sign, decimals, exponent, exponent_sign, exponent_digits = found.groups()

    # A decimal zero has an exponent of its own
    value = Decimal(number_text(value_str) or "") or 0.0
    places = len(decimals or ".") - 1
    text = f"{value:{'+' if sign == '+' else ''}.{places}{exponent or 'f'}}"
    if not exponent:
        return yaml.load(text if places else f"{text}.")

    mantissa, power = re.split("[eE]", text)
    plus = "+" if exponent_sign else ""
    return yaml.load(f"{mantissa}{exponent}{'-' if int(power) < 0 else plus}{abs(int(power)):0{len(exponent_digits)}d}")


def _new_reference(result: MatchResult, reference: Any) -> Any:
    """Return the calculated value in the format of *reference*, or with all its digits if too much would be lost."""
    calculated = str(result.calculated)
    if isinstance(reference, float) and math.isfinite(reference) and math.isfinite(parse_number(calculated) or 0.0):
        formatted = format_like(calculated, reference)
        difference = compare(calculated, formatted).difference
        # A relative tolerance changes with the reference
        tolerance = absolute_tolerance(result.params.get("tol"), result.params.get("rtol"), formatted) or 0.0
        # The other half of the tolerance is for the differences of the next runs
        if difference is not None and difference <= tolerance / 2:
            return formatted
    return cast_like(calculated, reference)


# ---------------------------------------------------------------------------
# Per-match update application
# ---------------------------------------------------------------------------


class UpdateMode(StrEnum):
    """What ``pseudotest-update`` changes in the test file.

    Being a ``str``, a mode can also be given by its value, e.g. ``"tolerance"``.
    """

    TOLERANCE = "tolerance"
    REFERENCE = "reference"
    REFERENCE_ALL = "reference_all"

    @property
    def description(self) -> str:
        """What the mode updates, for the messages."""
        return {
            UpdateMode.TOLERANCE: "tolerances",
            UpdateMode.REFERENCE: "reference values",
            UpdateMode.REFERENCE_ALL: "reference values (all)",
        }[self]


@dataclass
class _Table:
    """New content of a reference file.

    Attributes:
        file: Path of the reference file
        new: Text of the file compared with it by the first of its matches
        is_needed: Whether one of the matches with this text needs it
    """

    file: Path
    new: str
    is_needed: bool


class MatchUpdater:
    """Updates the matches of a test file, in memory.

    Args:
        mode: What is updated
        patterns: Names of the matches and groups to update, or patterns (default: all of them)

    Attributes:
        mode: What is updated
        modified: Whether something was updated
    """

    def __init__(self, mode: UpdateMode | str, patterns: Sequence[str] = ()):
        self.mode = UpdateMode(mode)
        self._patterns = patterns
        # Names of all the matches, which a pattern can also be
        self._names: set[str] = set()
        self.modified = False
        # New references, by the identity of the match and the index of the element. Inputs can share their matches.
        self._references: dict[tuple[int, int], Any] = {}
        # Largest difference and precision of the values found by the inputs, and whether they are all integers, by the
        # same keys
        self._ranges: dict[tuple[int, int], tuple[float, float, bool]] = {}
        # Lists that belong to a single match, by the identity of the match and the parameter
        self._own_lists: set[tuple[int, str]] = set()
        # Matches using the parameters of a mapping, by its identity: their mapping and their number of elements
        self._users: dict[int, list[tuple[Mapping[str, Any], int]]] = {}
        # Reference files, by their path without symbolic links, and those of the protected matches as they are written
        self._tables: dict[Path, _Table] = {}
        self._protected: set[str] = set()
        # Those of the known failures
        self._kept_tables: set[Path] = set()
        self._warnings: set[str] = set()

    def register(self, trees: Iterable[list[MatchGroup | MatchLeaf]]) -> None:
        """Find the matches of a test file, in all its trees, sharing parameters through YAML anchors or protected."""
        for leaf, scopes in chain.from_iterable(leaves(tree) for tree in trees):
            for name, params in leaf.elements:
                if params.get("protected") and is_table_match(name, params):
                    self._protected.add(params["reference_file"])
            for scope in scopes:
                for source in (scope, *merged_mappings(scope)):
                    self._users.setdefault(id(source), []).append((leaf.definition, len(leaf.elements)))

    def check_patterns(self, trees: Iterable[list[MatchGroup | MatchLeaf]]) -> None:
        """Check that there is a match to update in the *trees* of the inputs to run.

        Raises:
            NoInputError: If no match has one of the names given to the updater
        """
        matches = [
            ((*groups, leaf.name), element)
            for tree in trees
            for leaf, groups in named_leaves(tree)
            for element, _ in leaf.elements
        ]
        self._names = {name for match in matches for name in _match_names(*match)}
        if self._patterns and not any(self._is_selected(*match) for match in matches):
            raise NoInputError(f"No match is called {' or '.join(map(repr, self._patterns))}")

    def _is_selected(self, path: Sequence[str], element: str) -> bool:
        """Whether a match must be updated.

        Args:
            path: Names of its groups, from the outermost one, and its own name
            element: Name of the element of the match
        """
        return not self._patterns or any(
            matches_pattern(name, self._patterns, self._names) for name in _match_names(path, element)
        )

    def _needs_scalar(self, match_def: MutableMapping[str, Any], key: str, size: int) -> bool:
        """Whether a parameter must have a single value, as a list would change another match using it.

        A list would give this match its number of elements, or have another length than its other lists.
        """
        return not isinstance(match_def.get(key), list) and any(
            count != size and (user is match_def or key not in own_keys(user))
            for user, count in self._users.get(id(match_def), [])
        )

    def apply(self, match_def: MutableMapping[str, Any], results: list[MatchResult], path: Sequence[str] = ()) -> None:
        """Update a match.

        Args:
            match_def: The raw YAML dict for this match entry (modified in-place)
            results: Result of each broadcast element, in order
            path: Names of its groups, from the outermost one, and its own name
        """
        fixed_keys = non_updatable_keys()
        shared = {key for key in reference_keys() if key in match_def and not isinstance(match_def[key], list)}
        for index, result in enumerate(results):
            is_selected = self._is_selected(path, result.name)
            # Skip protected matches, known and extraction failures, and non-updatable references
            if _is_kept(result) or result.calculated is None or result.reference_key in fixed_keys:
                continue
            if self.mode is UpdateMode.TOLERANCE:
                self.modified |= is_selected and self._update_tolerance(match_def, index, results)
            elif is_selected and (not result.passed or self.mode is UpdateMode.REFERENCE_ALL):
                self.modified |= self._update_reference(match_def, index, results)
            elif result.passed:
                # Another input sharing the match must not change a reference that suits this one
                slot = 0 if self._needs_scalar(match_def, result.reference_key or "", len(results)) else index
                self._references.setdefault((id(match_def), slot), result.reference)
        for key in shared:
            values = match_def[key]
            if isinstance(values, list) and all(value == values[0] for value in values):
                match_def[key] = values[0]
                self._own_lists.discard((id(match_def), key))

    def apply_tables(
        self,
        results: list[MatchResult],
        path: Sequence[str],
        work_dir: Path,
        test_dir: Path,
        left_files: LeftFiles | None = None,
    ) -> None:
        """Keep the files that differ from their reference files, before another input changes them.

        Args:
            results: Results of the elements of a match
            path: Names of its groups, from the outermost one, and its own name
            work_dir: Working directory, containing the files
            test_dir: Directory of the test file, containing the reference files
            left_files: Files that were in the working directory before the input ran
        """
        for result in results:
            params = result.params
            if self.mode is UpdateMode.TOLERANCE or not is_table_match(result.name, params) or params.get("protected"):
                continue
            file, reference = work_dir / params["file"], test_dir / params["reference_file"]
            if _is_kept(result):
                self._kept_tables.add(reference.resolve())
                continue
            if not file.is_file() or (left_files and is_left_over(params, work_dir, left_files)):
                continue
            new = _read_table_text(file, params)
            if new is None:
                continue
            is_needed = self._is_selected(path, result.name) and (
                not result.passed or self.mode is UpdateMode.REFERENCE_ALL
            )
            problem = self._table_problem(new, reference, params, test_dir) if is_needed else None
            table = self._tables.get(reference.resolve())
            if problem is None and table and is_needed and table.new != new:
                problem = "as another match uses it for a different file"
            if problem:
                self._warn(f"Not replacing the reference file {reference} for '{result.name}', {problem}")
            elif table is None:
                self._tables[reference.resolve()] = _Table(reference, new, is_needed)
            elif table.new == new:
                table.is_needed |= is_needed

    def _table_problem(self, new: str, reference: Path, params: Mapping[str, Any], test_dir: Path) -> str | None:
        """Return why a table cannot be the new content of a reference file, if so."""
        old = _read_text(reference)
        if new == old:
            return None
        if reference.resolve() in {(test_dir / name).resolve() for name in self._protected}:
            return "as a protected match uses it"
        try:
            check_writable(reference)
        except CliError as e:
            return f"as it is not possible: {e}"
        lines, table_format = new.split("\n"), TableFormat.of(params)
        if not has_values(lines, table_format):
            return f"as there are no values in {table_name(params)}"
        lost = find_lost_number(lines, old.split("\n"), table_format)
        return None if lost is None else f"as '{params['file']}' has '{lost}' instead of a number"

    def _warn(self, message: str) -> None:
        """Print a warning, but only once, as the elements of a match can have the same one."""
        if message not in self._warnings:
            self._warnings.add(message)
            logging.warning(message)

    @property
    def tables(self) -> dict[Path, tuple[str, str]]:
        """The old and the new text of each reference file to change."""
        needed = {path: table for path, table in self._tables.items() if table.is_needed}
        for path in self._kept_tables & needed.keys():
            self._warn(f"Not replacing the reference file {needed.pop(path).file}, as a known failure uses it")
        texts = {table.file: (_read_text(table.file), table.new) for table in needed.values()}
        return {file: (old, new) for file, (old, new) in texts.items() if old != new}

    def _own_list(self, match_def: MutableMapping[str, Any], key: str) -> list[Any]:
        """Return a list of the match, after copying it once, as other matches can share it through an anchor."""
        if (id(match_def), key) not in self._own_lists:
            self._own_lists.add((id(match_def), key))
            match_def[key] = deepcopy(match_def[key])
            if isinstance(match_def[key], CommentedSeq):
                match_def[key].anchor.value = None
        return match_def[key]

    def _update_reference(self, match_def: MutableMapping[str, Any], index: int, results: list[MatchResult]) -> bool:
        """Replace the reference value of the element *index* of a match with the calculated one."""
        result = results[index]
        key = result.reference_key
        if key is None or key not in match_def:
            logging.warning(f"Not updating the reference of '{result.name}', which is inherited from a group")
            return False

        calculated = parse_number(result.calculated)
        reference = None if isinstance(result.reference, QUOTED_STRINGS) else parse_number(result.reference)
        if reference is not None and math.isnan(reference) and result.passed:
            return False
        # A numeric reference is never replaced by text, e.g. a Fortran overflow such as '***', or by nan
        if reference is not None and (calculated is None or math.isnan(calculated)):
            logging.warning(
                f"Not replacing numeric reference {result.reference} with non-numeric value '{result.calculated}'"
            )
            return False

        new_reference = _new_reference(result, result.reference)
        needs_scalar = self._needs_scalar(match_def, key, len(results))
        if needs_scalar and len({other.calculated for other in results}) > 1:
            logging.warning(
                f"Not updating the reference of '{result.name}': its elements have different values, but a list would "
                "change another match sharing its parameters"
            )
            return False
        if self._references.setdefault((id(match_def), 0 if needs_scalar else index), new_reference) != new_reference:
            logging.warning(
                f"The matches sharing the reference of '{result.name}' give different values: "
                "keeping that of the first one"
            )
            return False
        if len(results) > 1 and not needs_scalar and not isinstance(match_def[key], list):
            # The elements share a reference, which cannot have several values
            match_def[key] = [match_def[key]] * len(results)
            self._own_lists.add((id(match_def), key))
        if isinstance(match_def[key], list):
            self._own_list(match_def, key)[index] = new_reference
        else:
            match_def[key] = new_reference
        return True

    def _update_tolerance(self, match_def: MutableMapping[str, Any], index: int, results: list[MatchResult]) -> bool:
        """Set or increase the ``tol`` key so that a failed match at *index* in *results* would pass."""
        result = results[index]
        # Tolerance only makes sense for numeric comparisons
        if result.difference is None:
            if result.reason == QUOTED_NUMBER:
                logging.warning(f"Not updating the tolerance of '{result.name}', whose reference is in quotes")
            return False
        if not math.isfinite(compute_tolerance(result.difference)):
            if not result.passed:
                logging.warning(
                    f"No tolerance can cover the difference between {result.calculated} and {result.reference}"
                )
            return False

        # The tolerance must also suit the previous inputs sharing the match
        needs_scalar = self._needs_scalar(match_def, "tol", len(results))
        slot = id(match_def), 0 if needs_scalar else index
        difference, precision, is_exact = self._ranges.get(slot, (0.0, 0.0, True))
        difference = max(difference, result.difference)
        precision = max(precision, _effective_precision(result))
        is_exact = is_exact and _has_integers(result)
        self._ranges[slot] = difference, precision, is_exact
        if result.passed:
            return False

        # Equal values only fail because the tolerance is smaller than the precision of the calculated value, and need
        # none, unless there is also a relative one. Otherwise, a tolerance below that precision would make the match
        # fail anyway.
        new_tol: float = 0.0
        if difference or result.params.get("rtol"):
            # Integers have no rounding error, for which the others have a margin
            new_tol = (
                int(difference)
                if is_exact and difference < _LARGEST_INTEGER
                else max(compute_tolerance(difference), precision)
            )
        if needs_scalar:
            # A larger tolerance also suits the other elements, which can inherit one
            match_def["tol"] = max(new_tol, *(other.params.get("tol") or 0 for other in results))
        elif len(results) > 1 or isinstance(match_def.get("tol"), list):
            # Broadcast: ensure tol is a list, in which the other elements keep their tolerances
            if not isinstance(match_def.get("tol"), list):
                match_def["tol"] = [other.params.get("tol") or 0 for other in results]
            self._own_list(match_def, "tol")[index] = new_tol
        else:
            match_def["tol"] = new_tol
        return True


def _match_names(path: Sequence[str], element: str) -> set[str]:
    """Return the names by which a match can be selected: its own ones, those of its groups, and its whole path."""
    paths = [" > ".join(path[:end]) for end in range(1, len(path) + 1)]
    return {*path, element, *paths, " > ".join([*path[:-1], element])}


def _is_kept(result: MatchResult) -> bool:
    """Whether a match must stay as it is."""
    return bool(result.params.get("protected")) or result.status == "known failure"


def _read_text(file: Path) -> str:
    """Return the text of a table, from which ``write_file`` writes the same bytes."""
    return file.read_bytes().decode("utf-8", "surrogateescape")


def _read_table_text(file: Path, params: Mapping[str, Any]) -> str | None:
    """Return the text of the table of a match in a file, or None if it is not there."""
    try:
        # In the lines that the match has read, whose ends are not those of the file
        table = table_range(read_table(file), params)
    except ExtractionError:
        return None
    lines = list(io.StringIO(_read_text(file), newline=""))
    return "".join(lines[table.start : table.stop])


def _effective_precision(result: MatchResult) -> float:
    """Return the precision of the calculated value, which is exact when an integer is compared with an integer."""
    return 0.0 if _has_integers(result) else get_precision(result.calculated or "")


def _has_integers(result: MatchResult) -> bool:
    """Whether an integer is compared with an integer."""
    return isinstance(result.reference, int) and (result.calculated or "").strip().lstrip("+-").isdigit()
