"""Unit tests for pseudotest.match_tree, and for the evaluation of the tree by pseudotest.runner."""

import pytest

from pseudotest.exceptions import UsageError
from pseudotest.match_tree import parse_matches
from pseudotest.runner import PseudoTestRunner


@pytest.fixture
def work_dir(tmp_path):
    (tmp_path / "a.txt").write_text("Energy: 1.0\n")
    (tmp_path / "b.txt").write_text("Energy: 2.0\n")
    return tmp_path


class TestRunMatches:
    def test_group_parameters_inherited_and_overridden(self, work_dir):
        matches = {
            "group": {
                "file": "a.txt",
                "grep": "Energy:",
                "field": 2,
                "inherited": {"value": 1.0},
                "overridden": {"file": "b.txt", "value": 2.0},
                "subgroup": {"file": "b.txt", "nested": {"value": 2.0}},
            }
        }
        runner = PseudoTestRunner()
        results = runner.run_matches(parse_matches(matches, "Matches"), work_dir)

        assert (runner.summary.total_matches, runner.summary.failed_matches) == (3, 0)
        assert results["group"]["inherited"]["file"] == "a.txt"
        assert results["group"]["overridden"]["file"] == "b.txt"
        assert results["group"]["subgroup"]["nested"]["value"] == 2.0

    def test_failed_matches_counted(self, work_dir):
        runner = PseudoTestRunner()
        matches = {"energy": {"file": "a.txt", "grep": "Energy:", "field": 2, "value": 3.0}}
        runner.run_matches(parse_matches(matches, "Matches"), work_dir)
        assert (runner.summary.total_matches, runner.summary.failed_matches) == (1, 1)

    def test_reserved_key_with_scalar_is_inherited_parameter(self, work_dir):
        """A parameter next to the matches is inherited, not evaluated as a match."""
        runner = PseudoTestRunner()
        matches = {"file": "a.txt", "energy": {"grep": "Energy:", "field": 2, "value": 1.0}}
        results = runner.run_matches(parse_matches(matches, "Matches"), work_dir)
        assert list(results) == ["energy"]
        assert runner.summary.total_matches == 1


class TestParseMatches:
    def test_error_locates_the_match(self):
        with pytest.raises(UsageError, match="'Inputs > a.inp > Matches > group > energy'"):
            parse_matches({"group": {"energy": {"fiel": "a.txt"}}}, "Inputs > a.inp > Matches")

    def test_inherited_parameters_keep_their_order(self):
        """The order was that of a set, which changes from run to run."""
        group = {"tol": 1, "grep": "E", "protected": False, "file": "o", "energy": {"field": 2, "value": 1}}
        (node,) = parse_matches({"group": group}, "Matches")
        ((_, params),) = node.children[0].elements
        assert list(params) == ["tol", "grep", "protected", "file", "field", "value"]

    def test_names_of_the_elements(self):
        params = {"file": "o", "line": 1, "field": 1}
        matches = {
            "one": {**params, "value": [1]},
            "two": {**params, "value": [1, 2]},
            "named": {**params, "value": [1], "match": ["a"]},
        }
        names = [node.report_names for node in parse_matches(matches, "Matches")]
        assert names == [["one"], ["two[0]", "two[1]"], ["a"]]
