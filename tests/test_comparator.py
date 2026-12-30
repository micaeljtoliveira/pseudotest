"""Unit tests for pseudotest.comparator."""

import math

import pytest
from ruamel.yaml.scalarstring import SingleQuotedScalarString as Quoted

from pseudotest.comparator import (
    Comparison,
    absolute_tolerance,
    compare,
    get_precision,
    parse_number,
    quick_compare,
)

# ---------------------------------------------------------------------------
# Number parsing
# ---------------------------------------------------------------------------


class TestParseNumber:
    def test_special_values(self):
        assert math.isnan(parse_number("nan"))
        assert parse_number("-inf") == -math.inf
        assert parse_number("+Infinity") == math.inf

    def test_fortran_exponent(self):
        assert parse_number("1.5D+00") == 1.5
        assert parse_number("-2.5d-01") == -0.25

    @pytest.mark.parametrize("value", ["D", "***", None, True, "", "1_000", "12e", "not_a_num"])
    def test_not_a_number(self, value):
        assert parse_number(value) is None


# ---------------------------------------------------------------------------
# get_precision
# ---------------------------------------------------------------------------


class TestGetPrecision:
    @pytest.mark.parametrize(
        ("value", "precision"),
        [
            ("abc", 0.0),
            ("42", 1.0),
            ("3.14", 0.01),
            ("0.000", 0.001),
            ("1.23e+02", 1.0),
            ("5e+03", 1000.0),
            ("1.5D+01", 1.0),
            # A single power of ten avoids rounding noise such as 1.0000000000000001e-24
            ("-1.40343322E-16", 1e-24),
            # A zero in scientific notation, inf and nan are exact
            ("0.00000000E+000", 0.0),
            ("-0.0000E+00", 0.0),
            ("inf", 0.0),
            ("nan", 0.0),
        ],
    )
    def test_precision(self, value, precision):
        assert get_precision(value) == pytest.approx(precision, rel=1e-12)

    @pytest.mark.parametrize("exponent", [-300, -23, 22, 23, 300])
    def test_powers_of_ten_are_exact(self, exponent):
        """10.0**23 is 1.0000000000000001e+23, so a tolerance of 1e23 would be too small."""
        assert get_precision(f"2E{exponent:+}") == float(f"1e{exponent}")


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------


class TestCompare:
    def test_numbers_equal(self):
        assert compare("-42.5000", -42.5) == Comparison(True, 0.0)

    def test_numbers_within_tolerance(self):
        assert compare("10.0", 10.2, tolerance=0.5) == Comparison(True, pytest.approx(0.2))

    def test_numbers_differ(self):
        assert compare("0.0001", 0.0) == Comparison(False, 0.0001, reason="Values differ")

    def test_difference_larger_than_tolerance(self):
        assert compare("10.0", 20.0, tolerance=0.5) == Comparison(
            False, 10.0, reason="Difference larger than the tolerance"
        )

    def test_tolerance_smaller_than_precision(self):
        """A tolerance smaller than the precision of the calculated value fails, even for equal values."""
        comparison = compare("1.23", 1.23, tolerance=1e-6)
        assert not comparison.passed
        assert comparison.precision == pytest.approx(0.01)
        assert comparison.reason == "Tolerance smaller than the precision of the calculated value"

    def test_any_tolerance_is_reliable_for_scientific_zero(self):
        assert compare("0.00000000E+000", 0.0, tolerance=4.7e-22).passed

    def test_strings(self):
        assert compare("converged", "converged") == Comparison(True)
        assert compare("converged", "diverged") == Comparison(False, reason="Values differ")

    def test_fortran_exponent_matches_float_reference(self):
        assert compare("1.5D+00", 1.5).passed

    def test_equal_infinities_match(self):
        assert compare("inf", float("inf")).passed
        assert compare("-Infinity", float("-inf")).passed
        assert compare("inf", float("inf"), tolerance=1e-6).passed

    def test_opposite_infinities_do_not_match(self):
        assert not compare("-inf", float("inf")).passed

    def test_nan_matches_nan_only(self):
        assert compare("NaN", float("nan")).passed
        assert not compare("NaN", 1.0).passed

    @pytest.mark.parametrize("digits", range(1, 13))
    def test_difference_of_one_last_digit(self, digits):
        """A tolerance of one unit in the last printed digit accepts it; 1.1 - 1.0 is larger than 0.1 in binary."""
        unit = 10**digits
        for number in range(0, 300, 7):
            calculated, reference = (f"{n // unit}.{n % unit:0{digits}d}" for n in (number + 1, number))
            assert compare(calculated, float(reference), tolerance=float(f"1e-{digits}")).passed
            assert not compare(calculated, float(reference), tolerance=0.99 * float(f"1e-{digits}")).passed

    def test_difference_has_no_rounding_noise(self):
        assert compare("-42.50003", -42.4).difference == 0.10003

    def test_integers_are_exact(self):
        """A small tolerance, e.g. inherited from a group, can be checked for integers."""
        assert compare("2", 2, tolerance=1e-4).passed
        assert compare("3", 2, tolerance=1e-4).reason == "Difference larger than the tolerance"
        assert compare("2", 2.0001, tolerance=1e-4).precision == 1.0

    def test_large_integers(self):
        assert not compare("12345678901234567891", 12345678901234567890).passed
        assert compare("12345678901234567890", 12345678901234567890).passed

    def test_more_digits_than_double_precision(self):
        """The reference is read in double precision, so the calculated value can only be compared with that one."""
        assert compare("0.12345678901234567890123", 0.12345678901234567890123).passed

    @pytest.mark.parametrize("reference", ["99e99999", "13e45678", 0.0, float("inf")])
    def test_numbers_do_not_overflow(self, reference):
        assert not compare("12e45678", reference).passed
        assert not compare("12e-45678", reference).passed

    def test_exponent_too_large_for_a_number(self):
        exponent = "9" * 30
        assert compare(f"1e{exponent}", f"1e{exponent}") == Comparison(True)
        assert not compare(f"1e{exponent}", f"2e{exponent}").passed

    def test_quoted_reference_is_text(self):
        assert compare("1.10", Quoted("1.10")).passed
        assert not compare("1.1", Quoted("1.10")).passed
        assert not compare("1.1", Quoted("1.10"), tolerance=0.1).passed

    @pytest.mark.parametrize(
        ("value", "reference", "passed"),
        [
            ("true", True, True),
            ("T", True, True),
            (".FALSE.", False, True),
            ("F", True, False),
            ("maybe", False, False),
        ],
    )
    def test_booleans(self, value, reference, passed):
        assert compare(value, reference).passed is passed


class TestQuickCompare:
    @pytest.mark.parametrize("tolerance", [None, 1e-3, 0.02, 1.0])
    @pytest.mark.parametrize("relative", [None, 1e-2])
    @pytest.mark.parametrize("value", ["1.01", "1.000", "-1.0", "1.5E+00", "2.", "1.0e2", "0.0", "1.0200"])
    def test_same_outcome(self, value, tolerance, relative):
        """Equal numbers match whatever their precision, as in a table."""
        quick = quick_compare(value, "1.00", tolerance, relative)
        comparison = compare(value, "1.00", absolute_tolerance(tolerance, relative, "1.00"))
        if quick:
            assert quick.passed == (comparison.passed or comparison.difference == 0)
            assert quick.difference == pytest.approx(comparison.difference)

    @pytest.mark.parametrize(
        ("value", "reference", "tolerance"),
        [
            ("text", "1.0", None),
            ("1.04", "text", None),
            ("2", "1.0", None),
            ("nan", "1.0", None),
            ("1.5D+00", "1.0", None),
            ("1.0E+400", "1.0", None),
            ("0.0", "0.00", None),
            # Close to the tolerance, or to the precision
            ("1.1", "1.0", 0.1),
            ("1.05", "1.04", 0.01),
            ("1.05", "1.045", 0.01),
        ],
    )
    def test_exact_comparison_needed(self, value, reference, tolerance):
        assert quick_compare(value, reference, tolerance, None) is None
