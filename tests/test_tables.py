"""Unit tests for pseudotest.tables."""

import pytest

from pseudotest.exceptions import ExitCode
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
        (["(0.0, 1.00)", "(1.0,2.00)", "(2.0,4.00)"], {}),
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
        (["0.0 1.00", "1.0 ****", "2.0 4.00"], {}, "1 value differs. The first one is in line 2, field 2"),
        (["0.0 1.01", "1 2", "2 4"], {"tolerance": 1e-4}, "Tolerance smaller than the precision"),
    ],
)
def test_different(lines, options, problem):
    assert problem in find_table_difference(lines, REFERENCE, **options)


@pytest.mark.parametrize(
    ("value", "reference", "largest"),
    [("nan", "1.0", "nan"), ("1234567.89012345", "1234567.89012346", "1e-08")],
)
@pytest.mark.parametrize("first", ["1.0", "1.0000000001"])
def test_largest_difference(first, value, reference, largest):
    """The largest difference is exact, wherever it is."""
    assert f"by up to {largest}." in find_table_difference([f"{first} {value}"], [f"1.0 {reference}"])


def test_parts_of_complex_numbers():
    assert find_table_difference(["(1.001,2.001)"], ["(1.000,2.000)"], tolerance=0.01) is None
    assert "field 2: 2.1 instead of 2.0" in find_table_difference(["(1.0,2.1)"], ["(1.0,2.0)"], tolerance=0.1 / 2)


def test_table_without_values(ws):
    ws.mock({"out": "# x y\n"})
    ws.input("empty.dat", "# x y\n\n")
    ws.matches("table: {file: out, reference_file: empty.dat}")
    result = ws.run()
    assert result.rc == ExitCode.USAGE
    assert "Reference file has no values" in result.log


def test_different_invalid_characters(ws):
    ws.executable("#!/bin/sh\nprintf '\\377\\n' > out\n")
    (ws.root / "reference.dat").write_bytes(b"\x80\n")
    ws.matches("table: {file: out, reference_file: reference.dat}")
    assert ws.run().rc == ExitCode.TEST_FAILURE
