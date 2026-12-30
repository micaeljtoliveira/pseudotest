"""Value comparison and numeric precision analysis for pseudotest."""

import math
import re
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal, InvalidOperation
from typing import Any, NamedTuple

from ruamel.yaml.scalarbool import ScalarBoolean
from ruamel.yaml.scalarstring import (
    DoubleQuotedScalarString,
    FoldedScalarString,
    LiteralScalarString,
    SingleQuotedScalarString,
)

# Fortran writes exponents with 'D' (e.g. 1.5D+00), which Python's float() does not accept,
_FORTRAN_EXPONENT = re.compile(r"(?<=[\d.])[dD](?=[+-]?\d)")

# and leaves the letter out of an exponent of three digits (e.g. 0.15-100)
_FORTRAN_LONG_EXPONENT = re.compile(r"([+-]?(?:\d+\.\d*|\.\d+))([+-]\d{3})")

# Stricter than float(), which accepts 1_000
_NUMBER = re.compile(r"[+-]?((\d+\.?\d*|\.\d+)(e[+-]?\d+)?|inf|infinity|nan)", re.IGNORECASE)
_INTEGER = re.compile(r"[+-]?\d+")

# Numbers compared by quick_compare(), whose groups are the decimals and the exponent, and bounds of their size
_QUICK_NUMBER = re.compile(r"[+-]?\d+\.(\d*)(?:[eE]([+-]?\d{1,3}))?", re.ASCII)
_TINY, _HUGE = 1e-250, 1e250

# Differences are computed in decimal arithmetic, as 1.1 - 1.0 is larger than 0.1 in binary. Nothing overflows.
DECIMAL = Context(prec=60, Emax=MAX_EMAX, Emin=MIN_EMIN, traps=[])

# Types of the strings that are quoted, or are blocks of text, in a YAML file
QUOTED_STRINGS = (SingleQuotedScalarString, DoubleQuotedScalarString, FoldedScalarString, LiteralScalarString)

# Reason of the failure of a comparison with a number in quotes
QUOTED_NUMBER = "The reference is compared as text, without tolerance: remove its quotes to compare numbers"

# Spellings of a boolean in the output files, including those of Fortran
BOOL_STRINGS: dict[str, bool] = {
    **dict.fromkeys(["true", "t", ".true.", "yes", "on"], True),
    **dict.fromkeys(["false", "f", ".false.", "no", "off"], False),
}

# ---------------------------------------------------------------------------
# Numeric helpers
# ---------------------------------------------------------------------------


class ComputedNumber(str):
    """Text of a number that the program did not print, whose digits do not tell its precision.

    Attributes:
        precision: Precision of the number, 0 if it is exact
    """

    precision: float

    def __new__(cls, value: float | Decimal, precision: float = 0.0) -> "ComputedNumber":
        number = super().__new__(cls, value)
        number.precision = precision
        return number


def number_text(value: Any) -> str | None:
    """Return *value* written as Python writes numbers, or None if it is not a number.

    >>> number_text("-1.50D+00")
    '-1.50e+00'
    >>> number_text("0.15-100")
    '0.15e-100'
    """
    text = _FORTRAN_EXPONENT.sub("e", str(value).strip())
    if long_exponent := _FORTRAN_LONG_EXPONENT.fullmatch(text):
        text = "e".join(long_exponent.groups())
    return text if _NUMBER.fullmatch(text) else None


def parse_number(value: Any) -> float | None:
    """Parse *value* as a float, accepting Fortran-style ``D`` exponents.

    Args:
        value: Value to parse, usually a string extracted from an output file

    Returns:
        The parsed number (which may be inf or nan), or None if *value* is not a number.
    """
    text = number_text(value)
    return None if text is None else float(text)


def complex_part(text: str) -> str:
    """Return a number without the parenthesis of the complex number it is a part of, and any other text unchanged.

    Fortran writes a complex number as ``(1.0,2.0)``, which is split at the comma.

    >>> complex_part("(1.0"), complex_part("2.0)"), complex_part("(2.0)"), complex_part("(Ry")
    ('1.0', '2.0', '(2.0)', '(Ry')
    """
    if not text.startswith("(") and not text.endswith(")"):
        return text
    part = text[1:] if text.startswith("(") else text.removesuffix(")")
    return text if number_text(part) is None else part


def parse_decimal(value: Any) -> Decimal | None:
    """Parse *value* as a decimal number, which is exact, or return None if it is not a number."""
    text = number_text(value)
    try:
        return None if text is None else Decimal(text)
    except InvalidOperation:
        # The exponent has too many digits even for a decimal number
        return None


def is_boolean(value: Any) -> bool:
    """Check if *value* is a boolean of a YAML file."""
    return isinstance(value, bool | ScalarBoolean)


def is_number(value: Any) -> bool:
    """Whether a value of a YAML file is compared as a number, i.e. is not a boolean, a text or a number in quotes."""
    return not isinstance(value, QUOTED_STRINGS) and number_text(value) is not None


# ---------------------------------------------------------------------------
# Numeric precision
# ---------------------------------------------------------------------------


def get_precision(value_str: str) -> float:
    """Get the precision/resolution from a numeric string representation.

    Analyzes the string format of a number to determine the smallest
    representable difference using that format.

    Args:
        value_str: String representation of a number (e.g. "3.14", "1.23e+02")

    Returns:
        The precision implied by the string format, or 0.0 for non-numeric input,
        for inf and nan, and for a zero written in scientific notation, which are exact.
    """
    if isinstance(value_str, ComputedNumber):
        return value_str.precision

    number = parse_number(value_str)
    if number is None or not math.isfinite(number):
        return 0.0

    # Handle scientific notation, including Fortran-style 'D' exponent
    clean_str = number_text(value_str) or ""
    sci_match = re.match(r"^[+-]?(\d*\.?\d*)[eE]([+-]?\d+)$", clean_str)
    if sci_match:
        mantissa, exp_str = sci_match.groups()
        # Every non-zero value is written with its own exponent, so a zero is exact
        if float(mantissa) == 0.0:
            return 0.0
        exponent = int(exp_str)
        decimal_digits = len(mantissa.split(".")[1]) if "." in mantissa else 0

        # Python rounds a power of ten correctly when it reads it, but not when it computes it
        return float(f"1e{exponent - decimal_digits}")

    # Handle regular numbers
    if "." in clean_str:
        _integer_part, decimal_part = clean_str.split(".", 1)
        return 10 ** (-len(decimal_part))
    else:
        # Integer value, precision is 1
        return 1.0


# ---------------------------------------------------------------------------
# Main comparison
# ---------------------------------------------------------------------------


class Comparison(NamedTuple):
    """Outcome of the comparison of a calculated value with its reference."""

    passed: bool
    # Absolute difference of a numeric comparison, None for strings
    difference: float | None = None
    # Precision of the calculated value, set when the tolerance is smaller than it
    precision: float | None = None
    # Why the comparison failed
    reason: str | None = None


def scale(tolerance: float, factor: float) -> float:
    """Return a tolerance multiplied by a factor, without the rounding errors of binary numbers.

    >>> scale(0.1, 3)
    0.3
    """
    return float(DECIMAL.multiply(Decimal(repr(float(tolerance))), Decimal(repr(float(factor)))))


def absolute_tolerance(tolerance: float | None, relative: float | None, reference: Any) -> float | None:
    """Return the larger of an absolute tolerance and one relative to the *reference* value.

    >>> absolute_tolerance(1e-3, 0.1, 3)
    0.3
    """
    number = parse_decimal(reference)
    if not relative or number is None or not number.is_finite():
        return tolerance
    return max(tolerance or 0.0, float(DECIMAL.multiply(Decimal(repr(float(relative))), abs(number))))


def number_difference(calculated: str, reference: str) -> Decimal:
    """Return the absolute difference of two texts, which is infinite unless they are numbers.

    >>> print(number_difference("1.1", "1.0D+00"))
    0.1
    """
    first, second = parse_decimal(calculated), parse_decimal(reference)
    if first is None or second is None:
        return Decimal("inf")
    return DECIMAL.abs(DECIMAL.subtract(first, second))


def compare(calculated_value: str, reference_value: Any, tolerance: float | None = None) -> Comparison:
    """Compare *calculated_value* against *reference_value*.

    Performs a numerical comparison with tolerance when both values are numbers, or an exact string comparison
    otherwise. A quoted reference is a string even if it looks like a number, and a boolean one matches the usual
    spellings of a boolean. A tolerance smaller than the precision of the calculated value, as printed, makes the
    comparison fail.

    Args:
        calculated_value: Value calculated/extracted by the matcher
        reference_value: Expected reference value to compare against
        tolerance: Optional numerical tolerance for floating point comparison.
                  If None, exact equality is required for numbers.

    Returns:
        The outcome of the comparison.
    """
    if is_boolean(reference_value):
        same = BOOL_STRINGS.get(calculated_value.strip().lower()) is bool(reference_value)
        return Comparison(same, reason=None if same else "Values differ")

    calculated = parse_decimal(calculated_value)
    reference = None if isinstance(reference_value, QUOTED_STRINGS) else parse_decimal(reference_value)

    if calculated is None or reference is None:
        if str(calculated_value) == str(reference_value):
            return Comparison(True)
        if calculated is not None and parse_decimal(reference_value) is not None:
            return Comparison(False, reason=QUOTED_NUMBER)
        return Comparison(False, reason="Values differ")

    integers = all(_INTEGER.fullmatch(str(value).strip()) for value in (calculated_value, reference_value))
    difference = DECIMAL.create_decimal(0)
    if not _same_number(calculated, reference, integers):
        difference = DECIMAL.abs(DECIMAL.subtract(calculated, reference))

    # A tolerance smaller than the effective precision cannot be checked: treat it as an error. Integers are exact.
    if tolerance and tolerance > 0 and not integers:
        precision = get_precision(calculated_value)
        if tolerance < precision:
            return Comparison(
                False, float(difference), precision, "Tolerance smaller than the precision of the calculated value"
            )

    # Any comparison with a nan difference is false
    if not difference.is_nan() and difference <= Decimal(repr(float(tolerance or 0))):
        return Comparison(True, float(difference))
    return Comparison(
        False, float(difference), reason="Difference larger than the tolerance" if tolerance else "Values differ"
    )


def quick_compare(
    calculated_value: str, reference_value: str, tolerance: float | None, relative: float | None
) -> Comparison | None:
    """Compare two texts like :func:`compare`, but much faster, in double precision and without giving any reason.

    Args:
        calculated_value: Calculated value
        reference_value: Reference value
        tolerance: Absolute tolerance
        relative: Tolerance relative to the reference value

    Returns:
        The outcome, or None when :func:`compare` is needed: unless both are numbers with a decimal point, or when the
        difference or the precision is too close to the tolerance
    """
    found = _QUICK_NUMBER.fullmatch(calculated_value)
    if not found or not _QUICK_NUMBER.fullmatch(reference_value):
        return None
    calculated, reference = float(calculated_value), float(reference_value)
    difference = abs(calculated - reference)
    allowed = max(tolerance or 0.0, (relative or 0.0) * abs(reference))
    if not _TINY < abs(calculated) + abs(reference) + allowed < _HUGE:
        return None
    if difference == 0.0:
        return Comparison(True, difference)
    # The rounding errors are smaller
    if abs(difference - allowed) <= 1e-15 * (abs(calculated) + abs(reference) + allowed):
        return None
    if difference > allowed:
        return Comparison(False, difference)
    decimals, exponent = found.groups()
    # A little more than the precision of the calculated value
    precision = 1.001 * 10.0 ** (int(exponent or 0) - len(decimals))
    return Comparison(True, difference) if allowed > precision else None


def _same_number(calculated: Decimal, reference: Decimal, integers: bool) -> bool:
    """Whether two numbers are equal. Two nans are, and so are two numbers read as the same double precision number.

    The reference was read from the YAML file in double precision, so it can have fewer digits than the calculated
    value. Integers are read with all their digits.
    """
    if calculated.is_nan() or reference.is_nan():
        return calculated.is_nan() and reference.is_nan()
    if calculated == reference:
        return True
    # Two different numbers can both overflow to infinity, or underflow to zero
    double = float(calculated)
    return not integers and double == float(reference) and math.isfinite(double) and double != 0.0
