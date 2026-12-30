"""Unit tests for pseudotest.formatting."""

import io
import logging
from collections import ChainMap
from unittest.mock import patch

import pytest

from pseudotest.formatting import Colors, Console
from pseudotest.results import MatchResult


class TestColorsTTY:
    def test_colors_enabled_on_tty(self):
        """Cover the isatty=True branch of Colors.__init__."""
        fake_tty = io.StringIO()
        fake_tty.isatty = lambda: True
        with patch("sys.stdout", fake_tty):
            c = Colors()
        assert c.BLUE == "\033[34m"
        assert c.RED == "\033[31m"
        assert c.GREEN == "\033[32m"
        assert c.RESET == "\033[0m"

    @pytest.mark.parametrize(
        ("variables", "terminal", "enabled"),
        [
            ({"NO_COLOR": "1"}, True, False),
            ({"NO_COLOR": ""}, True, True),
            ({"FORCE_COLOR": "1"}, False, True),
            ({"FORCE_COLOR": ""}, False, False),
            ({"NO_COLOR": "1", "FORCE_COLOR": "1"}, True, False),
        ],
    )
    def test_environment(self, monkeypatch, variables, terminal, enabled):
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr("sys.stdout.isatty", lambda: terminal)
        assert Colors().enabled == enabled

    def test_closed_output(self, monkeypatch):
        monkeypatch.setattr("sys.stdout", None)
        assert not Colors().enabled


class TestExecutionOutput:
    def test_missing_and_empty(self, capsys):
        Console().execution_output("input.txt", {"stdout": None, "stderr": "\n"})
        assert capsys.readouterr().out.split("\n") == [
            *("", "=== STDOUT from input.txt does not exist ==="),
            *("", "=== STDERR from input.txt is empty ===", ""),
        ]

    @pytest.mark.parametrize(("lines", "shown"), [(10, 10), (20, 10)])
    def test_last_lines_shown(self, capsys, lines, shown):
        Console().execution_output("input.txt", {"stdout": "".join(f"line {i}\n" for i in range(lines))})
        out = capsys.readouterr().out
        assert out.count("\nline ") == shown
        assert ("showing last 10 lines" in out) == (lines > shown)
        assert f"line {lines - 1}\n" in out

    def test_all_lines_shown_in_debug(self, capsys, caplog):
        caplog.set_level(logging.DEBUG)
        Console().execution_output("input.txt", {"stdout": "".join(f"line {i}\n" for i in range(20))})
        assert capsys.readouterr().out.count("\nline ") == 20


class TestQuietConsole:
    def test_headings(self, capsys):
        """Only the headings above a failure are shown, once."""
        console = Console(quiet=True)
        console.heading("Title", -1)
        console.heading("a", 1)
        console.heading("group", 2)
        console.status("passes", True, 3)
        console.status("sibling of the group", False, 2)
        console.heading("other group", 2)
        console.status("fails", False, 3)
        console.info("Elapsed")
        console.heading("b", 1)
        console.show("Summary")
        lines = [line.replace(" [FAIL]", "").rstrip() for line in capsys.readouterr().out.splitlines()]
        assert lines == ["Title", "  a", "    sibling of the group", "    other group", "      fails", "Summary"]


class TestMatchResult:
    def _lines(self, capsys, result):
        Console().match_result(result, 0)
        return [line.strip() for line in capsys.readouterr().out.splitlines()]

    def test_passed(self, capsys):
        lines = self._lines(capsys, MatchResult("energy", ChainMap(), True, "1.0", 1.0, "value"))
        assert lines == ["energy" + " " * 53 + "[ OK ]"]

    def test_tolerance_smaller_than_precision(self, capsys):
        result = MatchResult("short", ChainMap(), False, "1.23", 1.23, "value", 1e-6, 0.0, 0.01, "reason")
        assert self._lines(capsys, result)[1:] == [
            "-" * 45,
            "Unreliable comparison: the tolerance is smaller than the precision of the calculated value",
            "Calculated value    : 1.23",
            "Effective precision : 0.01",
            "Tolerance           : 1e-06",
            "Use a tolerance of at least 0.01, or print the value with more digits",
            "-" * 45,
        ]

    def test_numeric_difference(self, capsys):
        result = MatchResult("energy", ChainMap(), False, "10.0", 20.0, "value", 0.5, 10.0)
        assert self._lines(capsys, result)[2:-1] == [
            "Calculated value : 10.0",
            "Reference value  : 20.0",
            "Difference       : 10.0",
            "Deviation [%]    : 50.000000",
            "Tolerance        : 0.5",
            "Tolerance [%]    : 2.500000",
        ]

    def test_string_difference(self, capsys):
        result = MatchResult("status", ChainMap(), False, "converged", "diverged", "value")
        assert self._lines(capsys, result)[2:-1] == ["Calculated value : 'converged'", "Expected value   : 'diverged'"]

    def test_failed_extraction(self, capsys):
        result = MatchResult("energy", ChainMap(), False, reason="'results.txt' not found")
        assert self._lines(capsys, result)[2:-1] == ["'results.txt' not found"]
