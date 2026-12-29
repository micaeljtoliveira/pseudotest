"""Unit tests for pseudotest.value_extractors."""

import pytest

from pseudotest.value_extractors import (
    extract_column_from_line,
    extract_field_from_line,
    find_occurrence,
    get_target_line,
    number_cut_by_column,
)


class TestGetTargetLine:
    def test_positive_out_of_bounds(self):
        assert get_target_line(["a", "b"], 5) is None

    def test_negative_index(self):
        assert get_target_line(["a", "b", "c"], -1) == "c"
        assert get_target_line(["a", "b", "c"], -3) == "a"

    def test_negative_out_of_bounds(self):
        assert get_target_line(["a", "b"], -5) is None


@pytest.mark.parametrize(("occurrence", "index"), [(1, 0), (2, 2), (3, 3), (4, None), (-1, 3), (-3, 0), (-4, None)])
def test_find_occurrence(occurrence, index):
    lines = ["step 1", "done", "step 2", "step 3"]
    assert find_occurrence(lines, lambda line: "step" in line, occurrence) == index


class TestExtractFieldFromLine:
    def test_out_of_bounds(self):
        assert extract_field_from_line("one two", 5) is None

    def test_comma_separated(self):
        assert extract_field_from_line("first,second,third", 2) == "second"

    def test_comma_with_spaces(self):
        assert extract_field_from_line("first, second, third", 2) == "second"

    def test_consecutive_commas_empty_field(self):
        assert extract_field_from_line("a,,b", 2) == ""

    def test_consecutive_commas_field_after_empty(self):
        assert extract_field_from_line("a,,b", 3) == "b"


class TestExtractColumnFromLine:
    def test_out_of_bounds(self):
        assert extract_column_from_line("short", 100) is None
        assert extract_column_from_line("short\n", 6) is None

    def test_comma_ends_token(self):
        assert extract_column_from_line("  hello,world test", 3) == "hello"


class TestNumberCutByColumn:
    @pytest.mark.parametrize(
        ("line", "number"),
        [
            ("gap      11.0342  direct", "11.0342"),
            ("gap      -1.0342  direct", "-1.0342"),
            ("gap 1.0342E-010  direct", "1.0342E-010"),
            ("gap       1.0342  direct", None),
            ("gap     E=1.0342  direct", None),
            ("abcdefghi1.0342", "1.0342"),
            # The dash is not a sign
            ("abcdefghi-12", None),
        ],
    )
    def test_number_starting_before_the_column(self, line, number):
        assert number_cut_by_column(line, 11) == number

    def test_text_is_not_a_number(self):
        assert number_cut_by_column("converged", 4) is None
