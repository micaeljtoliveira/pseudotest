"""Unit tests for pseudotest.config_updater."""

import io
from collections import ChainMap

import pytest
from ruamel.yaml.scalarstring import SingleQuotedScalarString as Quoted

from pseudotest.comparator import compare
from pseudotest.config import broadcast_params, yaml
from pseudotest.config_updater import MatchUpdater, cast_like, compute_tolerance, format_like
from pseudotest.results import MatchResult


def _result(calculated: str, params: dict, reference_key: str = "value") -> MatchResult:
    """Return the result of a match with the *calculated* value and the parameters *params*."""
    comparison = compare(calculated, params[reference_key], params.get("tol"))
    return MatchResult(
        "match",
        ChainMap(params),
        comparison.passed,
        calculated,
        params[reference_key],
        reference_key,
        params.get("tol"),
        comparison.difference,
    )


class TestComputeTolerance:
    def test_zero_difference(self):
        assert compute_tolerance(0) == 0.0

    @pytest.mark.parametrize(
        ("difference", "tolerance"),
        [
            (0.0034, 0.0038),
            (1.7, 1.9),
            (123.0, 140.0),
            # Floating-point noise must not round the tolerance up
            (0.1, 0.11),
            (abs(-42.5050 - -42.5000), 0.0055),
            (abs(2.0005 - 2.0), 0.00055),
        ],
    )
    def test_rounded_up_to_two_significant_figures(self, difference, tolerance):
        assert compute_tolerance(difference) == tolerance


class TestCastToReferenceType:
    def test_successful_int_cast(self):
        result = cast_like("123", 42)
        assert result == 123
        assert isinstance(result, int)

    def test_failed_cast_falls_back_to_string(self):
        result = cast_like("hello", 42)
        assert result == "hello"
        assert isinstance(result, str)

    def test_successful_float_cast(self):
        result = cast_like("3.14", 1.0)
        assert result == 3.14
        assert isinstance(result, float)

    def test_successful_str_cast(self):
        result = cast_like("anything", "ref")
        assert result == "anything"
        assert isinstance(result, str)


def _update(mode: str, calculated: str | list[str], match_def: dict, inherited: dict | None = None) -> bool:
    """Compare the *calculated* values, one per element, with the references of *match_def*, and update it."""
    values = calculated if isinstance(calculated, list) else [calculated]
    elements = broadcast_params(ChainMap(match_def, inherited or {}))
    updater = MatchUpdater(mode)
    updater.apply(match_def, [_result(value, params) for value, params in zip(values, elements, strict=True)])
    return updater.modified


class TestUpdateTolerance:
    @pytest.mark.parametrize(
        ("calculated", "match_def"),
        [
            ("also_text", {"value": "text"}),
            ("1.1", {"value": Quoted("1.0")}),
            ("42.0", {"value": 42.0}),
            # A zero in scientific notation is exact, so a tolerance below 1e-8 is not reset
            ("0.00000000E+000", {"value": 0.0, "tol": 4.7e-22}),
            ("1.23", {"value": 1.23, "tol": 0.05}),
        ],
        ids=["text", "quoted", "equal", "scientific-zero", "tolerance-not-too-small"],
    )
    def test_nothing_to_update(self, calculated, match_def):
        before = dict(match_def)
        assert _update("tolerance", calculated, match_def) is False
        assert match_def == before

    def test_tolerance_too_small_for_equal_values(self):
        """When tol < effective precision and difference is 0, tolerance is reset to 0.0."""
        match_def = {"value": 1.23, "tol": 1e-6}
        assert _update("tolerance", "1.23", match_def) is True
        assert match_def["tol"] == 0.0

    def test_tolerance_not_below_precision_of_calculated_value(self):
        """The difference 0.005 needs tol 0.0055, but '1.23' is only precise to 0.01."""
        match_def = {"value": 1.225}
        assert _update("tolerance", "1.23", match_def) is True
        assert match_def["tol"] == 0.01

    def test_infinite_difference_not_covered(self, caplog):
        match_def = {"value": 1.5}
        assert _update("tolerance", "inf", match_def) is False
        assert "tol" not in match_def
        assert "No tolerance can cover" in caplog.text

    @pytest.mark.parametrize(
        ("match_tol", "group_tol", "updated"),
        [
            (None, None, [0.55, 0]),
            (0.01, None, [0.55, 0.01]),
            (None, 0.01, [0.55, 0.01]),
            # The tolerance of the first element was given to the second one
            (None, [0.1, 0.001], [0.55, 0.001]),
            ([0.1, 0.001], None, [0.55, 0.001]),
        ],
    )
    def test_other_elements_keep_their_tolerance(self, match_tol, group_tol, updated):
        match_def = {"value": [1.0, 2.0]} | ({} if match_tol is None else {"tol": match_tol})
        assert _update("tolerance", ["1.500", "2.000"], match_def, {"tol": group_tol}) is True
        assert match_def["tol"] == updated


def _rewrite(template: str, calculated: str) -> str:
    """Replace the reference written as *template* by *calculated* and return how it is written back."""
    data = yaml.load(f"value: {template}\n")
    data["value"] = format_like(calculated, data["value"])
    out = io.StringIO()
    yaml.dump(data, out)
    return out.getvalue().strip().split(": ", 1)[1]


class TestReferenceFormat:
    """Updated references keep the notation of the old ones without losing digits."""

    @pytest.mark.parametrize(
        ("template", "calculated"),
        [
            ("1.25568282E-01", "1.25568286E-01"),
            ("-1.40343322E-16", "-1.52345678E-16"),
            ("2.05890416E+01", "2.05890414E+01"),
            ("9.99999999E-02", "1.00000001E-01"),
            ("1.2345e-03", "1.2346e-03"),
        ],
    )
    def test_scientific_notation(self, template, calculated):
        assert _rewrite(template, calculated) == calculated

    def test_scientific_zero_is_kept(self):
        """ruamel.yaml writes it as 0.00000000E+09."""
        out = io.StringIO()
        yaml.dump(yaml.load("a: &z 0.00000000E+00\nb: *z\n"), out)
        assert out.getvalue() == "a: &z 0.00000000E+00\nb: *z\n"

    @pytest.mark.parametrize("calculated", ["-1.40343322E-16", "1.40343322E-16", "0.00000000E+00"])
    def test_mantissa_with_leading_zero_is_normalised(self, calculated):
        assert _rewrite("0.00000000E+09", calculated) == calculated

    @pytest.mark.parametrize(
        ("template", "calculated"),
        [
            ("-1.40343322E-16", "2.10000000E-17"),
            ("1.25568282E-01", "-1.25568286E-01"),
            ("-0.5000", "0.2500"),
            ("0.5000", "-0.2500"),
        ],
    )
    def test_sign_follows_value(self, template, calculated):
        assert _rewrite(template, calculated) == calculated

    def test_fixed_notation_keeps_decimal_places(self):
        assert _rewrite("-42.5000", "-42.505") == "-42.5050"

    @pytest.mark.parametrize(
        ("template", "calculated", "written"),
        [
            ("1E-01", "-1234.5678", "-1E+03"),
            ("1.0e+000", "1.2345D-120", "1.2e-120"),
            ("1.0E5", "0.00012345", "1.2E-4"),
            ("1.0E5", "123.45", "1.2E2"),
            ("5.", "-1234.5678", "-1235."),
            (".5", "0.26", "0.3"),
            ("+1.0", "2.5", "+2.5"),
            ("+1.0", "-2.5", "-2.5"),
        ],
    )
    def test_notation(self, template, calculated, written):
        assert _rewrite(template, calculated) == written


class TestCastLikeSpecialValues:
    @pytest.mark.parametrize(("value", "expected"), [("false", False), ("TRUE", True), ("no", False), ("yes", True)])
    def test_bool_reference(self, value, expected):
        """bool("false") is True, so booleans are parsed from their spelling."""
        assert cast_like(value, not expected) is expected

    def test_bool_reference_unrecognised_value_kept_as_string(self):
        assert cast_like("maybe", True) == "maybe"

    def test_int_reference_with_fractional_value(self):
        assert cast_like("12.5", 12) == 12.5

    def test_infinity_replaces_float_reference(self):
        assert cast_like("inf", 1.5) == float("inf")

    @pytest.mark.parametrize("value", ["1e999", "***"])
    def test_value_that_is_not_a_double_precision_number(self, value):
        assert cast_like(value, 1.5) == value

    def test_large_integer(self):
        assert cast_like("12345678901234567891", 1) == 12345678901234567891

    def test_quotes_are_kept(self):
        """Without its quotes, a string such as 1.5D+00 would be a number the next time."""
        assert isinstance(cast_like("1.5D+00", Quoted("1.0")), Quoted)


class TestUpdateReference:
    def test_text(self):
        match_def = {"value": "converged"}
        assert _update("reference", "diverged", match_def) is True
        assert match_def["value"] == "diverged"

    @pytest.mark.parametrize("calculated", ["***", "NaN"])
    def test_number_not_replaced_by_text_or_nan(self, caplog, calculated):
        match_def = {"value": 1.5}
        assert _update("reference", calculated, match_def) is False
        assert match_def["value"] == 1.5
        assert f"Not replacing numeric reference 1.5 with non-numeric value '{calculated}'" in caplog.text

    def test_nan_reference(self):
        assert _update("reference_all", "NaN", {"value": float("nan")}) is False

    @pytest.mark.parametrize(
        ("value", "tol", "calculated", "written"),
        [
            # The digits of the reference are enough for the match to pass
            ("-42.5000", "0.001", "-42.50503", "-42.5050"),
            ("-42.5000", "null", "-42.505", "-42.5050"),
            # Rounded to one decimal, the match would still fail
            ("-42.5", "1e-5", "-42.53434", "-42.53434"),
            ("0.5", "1e-6", "1.23D-04", "1.23e-04"),
            ("1", "null", "1.25", "1.25"),
            ("1.5", "null", ".Inf", None),
        ],
    )
    def test_updated_match_passes(self, value, tol, calculated, written):
        match_def = yaml.load(f"value: {value}\ntol: {tol}\n")
        if written is None:
            assert _update("reference", "inf", match_def) is True
            assert match_def["value"] == float("inf")
            return
        assert _update("reference", calculated, match_def) is True
        out = io.StringIO()
        yaml.dump(match_def, out)
        assert out.getvalue().splitlines()[0] == f"value: {written}"
        assert compare(calculated, match_def["value"], match_def["tol"]).passed

    def test_list_of_one_element(self):
        match_def = {"value": [1.0]}
        assert _update("reference", "1.5", match_def) is True
        assert match_def == {"value": [1.5]}

    def test_inherited_reference(self, caplog):
        match_def = {"field": 1}
        assert _update("reference", "1.5", match_def, {"value": 1.0}) is False
        assert match_def == {"field": 1}
        assert "Not updating the reference of 'match', which is inherited from a group" in caplog.text

    def test_protected_elements(self):
        match_def = {"value": [1.0, 2.0], "protected": [True, False]}
        assert _update("reference", ["5.0", "6.0"], match_def) is True
        assert match_def["value"] == [1.0, 6.0]
