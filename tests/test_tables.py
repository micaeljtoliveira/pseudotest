"""Unit tests for pseudotest.tables."""

import pytest

from pseudotest.tables import find_table_difference

REFERENCE = ["# x  y\n", "0.0  1.00\n", "\n", "1.0  2.00\n", "2.0  4.00\n"]


@pytest.mark.parametrize(
    ("lines", "options"),
    [
        (REFERENCE, {}),
        # Comments, empty lines and spacing do not matter, nor how the numbers are written
        (["0. 1.0", "  # end", "1.0D+00, 2.0", "2 4"], {}),
        (["0.0 1.01", "1.0 2.01", "2.0 4.00"], {"tolerance": 0.01}),
        (["0.0 1.01", "1.0 2.02", "2.0 4.04"], {"relative": 0.01}),
        (["9.9 1.00", "9.9 2.00", "9.9 4.00"], {"field": 2}),
    ],
)
def test_same(lines, options):
    assert find_table_difference(lines, REFERENCE, **options) is None


@pytest.mark.parametrize(
    ("lines", "options", "problem"),
    [
        (["0.0 1.00"], {}, "The number of lines with values is 1 instead of 3"),
        (["0.0 1.00", "# c", "1.0", "2.0 4.00"], {}, "Line 3 has 1 fields instead of 2"),
        (REFERENCE, {"field": 3}, "No field 3 in line 2, which has 2"),
        (
            ["0.0 1.02", "1.0 2.00", "2.0 4.50"],
            {"tolerance": 0.01},
            "2 values differ, by up to 0.5. The first one is in line 1, field 2: 1.02 instead of 1.00 "
            "(Difference larger than the tolerance)",
        ),
        (["0.0 1.00", "1.0 ****", "2.0 4.00"], {}, "1 value differs, by up to 0. The first one is in line 2, field 2"),
        (["0.0 1.01", "1 2", "2 4"], {"tolerance": 1e-4}, "Tolerance smaller than the precision"),
    ],
)
def test_different(lines, options, problem):
    assert problem in find_table_difference(lines, REFERENCE, **options)
