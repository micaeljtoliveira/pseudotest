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

import logging
import math
import re
from collections.abc import MutableMapping
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pseudotest.comparator import (
    BOOL_STRINGS,
    QUOTED_STRINGS,
    compare,
    get_precision,
    is_boolean,
    number_text,
    parse_number,
)
from pseudotest.config import yaml
from pseudotest.matchers import NON_UPDATABLE_KEYS
from pseudotest.results import MatchResult

# ---------------------------------------------------------------------------
# Tolerance computation
# ---------------------------------------------------------------------------


def compute_tolerance(difference: float) -> float:
    """Return a tolerance that covers *difference* with a 10 % safety margin.

    The result is rounded **up** to two significant figures so the YAML
    value stays compact and human-readable.

    >>> compute_tolerance(0.0034)
    0.0038
    >>> compute_tolerance(1.7)
    1.9
    """
    if difference == 0:
        return 0.0
    padded = difference * 1.1
    magnitude = math.floor(math.log10(padded))
    factor = 10 ** (magnitude - 1)
    # Rounding drops the noise of the floating-point operations before rounding up: -42.5050 - -42.5000 is
    # 0.005000000000002558, which would otherwise give 0.0056 instead of 0.0055
    raw = math.ceil(round(padded / factor, 9)) * factor
    ndigits = -(magnitude - 1)
    return round(raw, ndigits)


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
    if is_boolean(reference):
        return BOOL_STRINGS.get(value_str.strip().lower(), value_str)
    if isinstance(reference, QUOTED_STRINGS):
        return type(reference)(value_str)
    if not isinstance(reference, int | float):
        return value_str

    text = number_text(value_str)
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
    """Return the calculated value in the format of *reference*, or with all its digits if the match would then fail."""
    calculated = str(result.calculated)
    if isinstance(reference, float) and math.isfinite(reference) and math.isfinite(parse_number(calculated) or 0.0):
        formatted = format_like(calculated, reference)
        difference = compare(calculated, formatted).difference
        if difference is not None and difference <= (result.tolerance or 0.0):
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


class MatchUpdater:
    """Updates the matches of a test file, in memory.

    Attributes:
        mode: What is updated
        modified: Whether something was updated
    """

    def __init__(self, mode: UpdateMode | str):
        self.mode = UpdateMode(mode)
        self.modified = False
        # New references, by the identity of the match and the index of the element. Inputs can share their matches.
        self._references: dict[tuple[int, int], Any] = {}

    def apply(self, match_def: MutableMapping[str, Any], results: list[MatchResult]) -> None:
        """Update a match.

        Args:
            match_def: The raw YAML dict for this match entry (modified in-place)
            results: Result of each broadcast element, in order
        """
        for index, result in enumerate(results):
            # Skip protected matches, extraction failures and non-updatable references
            if (
                result.params.get("protected")
                or result.calculated is None
                or result.reference_key in NON_UPDATABLE_KEYS
            ):
                continue
            if self.mode is UpdateMode.TOLERANCE:
                self.modified |= not result.passed and _update_tolerance(match_def, index, results)
            elif not result.passed or self.mode is UpdateMode.REFERENCE_ALL:
                self.modified |= self._update_reference(match_def, index, result)

    def _update_reference(self, match_def: MutableMapping[str, Any], index: int, result: MatchResult) -> bool:
        """Replace a reference value with the calculated one."""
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
        if self._references.setdefault((id(match_def), index), new_reference) != new_reference:
            logging.warning(
                f"The inputs sharing the match '{result.name}' give different values: keeping that of the first one"
            )
            return False
        if isinstance(match_def[key], list):
            match_def[key][index] = new_reference
        else:
            match_def[key] = new_reference
        return True


def _update_tolerance(match_def: MutableMapping[str, Any], index: int, results: list[MatchResult]) -> bool:
    """Set or increase the ``tol`` key so the match at *index* in *results* would pass."""
    result = results[index]
    # Tolerance only makes sense for numeric comparisons
    if result.difference is None:
        return False
    if not math.isfinite(result.difference):
        logging.warning(f"No tolerance can cover the difference between {result.calculated} and {result.reference}")
        return False

    # Equal values only fail because the tolerance is smaller than the precision of the calculated value, and need none.
    # Otherwise, a tolerance below that precision would make the match fail anyway.
    new_tol = 0.0
    if result.difference:
        new_tol = max(compute_tolerance(result.difference), get_precision(str(result.calculated)))

    if len(results) > 1 or isinstance(match_def.get("tol"), list):
        # Broadcast: ensure tol is a list, in which the other elements keep their tolerances
        if not isinstance(match_def.get("tol"), list):
            match_def["tol"] = [other.params.get("tol") or 0 for other in results]
        match_def["tol"][index] = new_tol
    else:
        match_def["tol"] = new_tol
    return True
