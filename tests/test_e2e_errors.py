"""End-to-end tests of errors: mistakes in test files, exit codes, and the installed command-line scripts."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pseudotest.exceptions import ExitCode

ENERGY = "energy: {file: results.txt, grep: 'Energy:', field: 2, value: -42.5000}"


class TestTestFileErrors:
    """Mistakes in the test file are usage errors, reported in one line, without leaving a working directory."""

    @pytest.mark.parametrize(
        ("matches", "message"),
        [
            # A misspelled parameter used to turn the match into a group
            (
                "energy: {fiel: results.txt, grep: 'Energy:', field: 2, value: -42.5}",
                "Unknown match parameter 'fiel' in 'Inputs > input.txt > Matches > energy'",
            ),
            (
                "results: {fiel: results.txt, energy: {grep: 'Energy:', field: 2, value: -42.5}}",
                "Unknown match parameter 'fiel' in 'Inputs > input.txt > Matches > results'",
            ),
            # 'matches' is not the key naming broadcast elements
            (
                "multi: {matches: [a, b], file: results.txt, line: [1, 2], field: 2, value: [1, 2]}",
                "Unknown match parameter 'matches'",
            ),
            ("energy: {grep: 'Energy:', field: 2, value: -42.5}", "requires a 'file' or 'directory' parameter"),
            ("energy: {file: results.txt, line: 0, field: 2, value: -42.5}", "'line' is 1-based"),
            (
                "file: results.txt\ngrep: 'Energy:'\nfield: 2\nvalue: 99",
                "'Inputs > input.txt > Matches' has match parameters, e.g. 'file', but no named match",
            ),
            (
                "1: {file: results.txt, grep: 'Energy:', count: 1}\n'1': {file: results.txt, grep: force, count: 1}",
                "Several matches of 'Inputs > input.txt > Matches' are named '1'",
            ),
            (
                "all: {match: [energy, energy], file: results.txt, grep: ['Energy:', force], count: 1}",
                "Several elements of the match 'Inputs > input.txt > Matches > all' are named 'energy'",
            ),
            (
                "energy: {file: results.txt, grep: 'Energy:', count: 1, field: 2}",
                "Match 'Inputs > input.txt > Matches > energy': 'field' has no effect with 'count'",
            ),
            ("n_lines: {file: f, regex: E, count: 1, occurrence: 2}", "'occurrence' has no effect with 'count'"),
            ("table: {file: f, reference_file: r, line: 2}", "'line' of a table has no effect without 'grep'"),
            ("total: {file: f, aggregate: sum, field: 1, value: 1, lines: 2}", "'lines' of a table has no effect"),
            ("table: {file: f, reference_file: r, grep: E, skip_lines: 1}", "'skip_lines' has no effect with 'grep'"),
            ("table: {file: f, reference_file: r, grep: E, regex: E}", "'grep' and 'regex' cannot be used"),
            ("table: {file: f, reference_file: r, occurrence: 2}", "'occurrence' requires 'grep' or 'regex'"),
            ("energy: {file: f, grep: E, field: 2, value: 1, lines: 2}", "'lines' has no effect without"),
            ("energy: {file: f, grep: E, count: 1, lines: 2}", "'lines' has no effect with 'count'"),
            ("all: {match: energy, file: results.txt, line: 1, field: 2, value: 1}", "'match' must be the list"),
            ("energy:", "Match 'Inputs > input.txt > Matches > energy' has no parameters"),
            # A match named after a parameter used to be passed down as a parameter
            (
                "count: {directory: output_dir, count_files: 2}",
                "Match 'Inputs > input.txt > Matches > count' is named after a match parameter",
            ),
        ],
    )
    def test_invalid_match(self, ws, matches, message):
        ws.mock()
        ws.matches(matches)
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert message in result.log
        assert list(ws.work_root.iterdir()) == []

    @pytest.mark.parametrize(
        ("inputs", "message"),
        [
            # The files of all the inputs are checked before the first one runs
            ("input.txt:\n  missing.txt: {}", "Input file not found"),
            ("input.txt:\n    ExtraFiles: [missing.dat]", "Extra file not found"),
            ("missing.txt: {}", "Input file not found"),
            ("input.txt:\n    Executable: missing.py", "Executable 'missing.py' not available"),
            ("input.txt:\n    InputMethod: rename", "uses InputMethod 'rename' but has no 'RenameTo'"),
            ("input.txt:\n    Matches: [energy]", "'Matches' of input 'input.txt' must be a mapping of matches"),
            ("input.txt:\n    Matchs: {}", "Unknown key 'Matchs' in input 'input.txt'"),
            # A default placed under Inputs would be run as an input
            ("ExpectedFailure: true\n  input.txt: {}", "Parameters of input 'ExpectedFailure' must be a mapping"),
        ],
    )
    def test_invalid_input(self, ws, inputs, message):
        ws.mock()
        ws.config(f"Name: Invalid input\nExecutable: mock.py\nInputs:\n  {inputs}\n")
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert message in result.log
        assert list(ws.work_root.iterdir()) == []

    @pytest.mark.parametrize(
        ("content", "message"),
        [
            (None, "Test file not found"),
            ("Name: [unbalanced", "Failed to load test file"),
            ("Executable: mock.py\nInputs: {}\n", "has no 'Name'"),
            ("Name: No inputs\nExecutable: mock.py\n", "has no 'Inputs'"),
        ],
        ids=["missing", "invalid-yaml", "no-name", "no-inputs"],
    )
    def test_invalid_test_file(self, ws, content, message):
        if content is not None:
            ws.config(content)
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert message in result.log

    def test_errors_are_found_before_anything_runs(self, ws):
        ws.mock()
        ws.config(
            f"Name: Late error\nExecutable: mock.py\nInputs:\n  input.txt:\n    Matches:\n      {ENERGY}\n"
            "  other.txt:\n    Matches:\n      energy: {fiel: results.txt}\n"
        )
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert "Unknown match parameter 'fiel' in 'Inputs > other.txt > Matches > energy'" in result.log
        assert "Execution" not in result.out


class TestCommandLineErrors:
    def test_update_modes_are_exclusive(self, ws):
        with pytest.raises(SystemExit) as exit_info:
            ws.update("-t", "-r")
        assert exit_info.value.code == ExitCode.USAGE

    def test_update_mode_is_required(self, ws):
        with pytest.raises(SystemExit) as exit_info:
            ws.update("--timeout", "10")
        assert exit_info.value.code == ExitCode.USAGE


# ---------------------------------------------------------------------------
# Installed scripts
# ---------------------------------------------------------------------------


def installed_command(name: str) -> list[str]:
    """Return the command running the script *name* installed with the Python running the tests."""
    script = Path(sys.executable).parent / name
    if not script.exists():
        pytest.skip(f"{name} is not installed next to {sys.executable}")
    return [str(script)]


COMMANDS = {
    "pseudotest": lambda: installed_command("pseudotest"),
    "pseudotest-update": lambda: [*installed_command("pseudotest-update"), "-r"],
    "python-m-pseudotest": lambda: [sys.executable, "-m", "pseudotest"],
}


class TestInstalledScripts:
    """The scripts installed by pip handle errors as main() does, which was not the case of the entry points."""

    def _run(self, ws, command: list[str]) -> subprocess.CompletedProcess:
        env = {**os.environ, "TMPDIR": str(ws.work_root)}
        return subprocess.run(
            [*command, str(ws.test_file), "-D", str(ws.bin)], capture_output=True, text=True, env=env, check=False
        )

    @pytest.mark.parametrize(
        ("value", "rc"), [("-42.5000", ExitCode.OK), ("999.0", ExitCode.TEST_FAILURE)], ids=["pass", "fail"]
    )
    def test_exit_code(self, ws, value, rc):
        ws.mock()
        ws.matches(f"energy: {{file: results.txt, grep: 'Energy:', field: 2, value: {value}}}")
        result = self._run(ws, installed_command("pseudotest"))
        assert result.returncode == rc
        assert result.stderr == ""

    def test_compare(self, ws):
        ws.mock()
        (ws.bin / "new").mkdir()
        ws.matches("{}")
        ws.mock(name="new/mock.py")
        command = [*installed_command("pseudotest-compare"), str(ws.test_file), "-b", str(ws.bin)]
        command += ["-c", str(ws.bin / "new")]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        assert (result.returncode, result.stderr) == (ExitCode.OK, "")

    @pytest.mark.parametrize("command", COMMANDS.values(), ids=COMMANDS.keys())
    def test_usage_error_in_one_line(self, ws, command):
        ws.mock()
        ws.matches("energy: {fiel: results.txt, grep: 'Energy:', field: 2, value: -42.5}")
        result = self._run(ws, command())
        assert result.returncode == ExitCode.USAGE
        assert result.stderr == "ERROR: Unknown match parameter 'fiel' in 'Inputs > input.txt > Matches > energy'\n"
        assert list(ws.work_root.iterdir()) == []


class TestParametersWithoutEffect:
    @pytest.mark.parametrize(
        ("match", "message"),
        [
            ("{directory: output_dir, file_is_present: data_a.txt, tol: 1}", "'tol' has no effect"),
            ("{file: results.txt, line: 3, field: 2, value: converged, rtol: 0.1}", "'rtol' has no effect"),
            ("{file: results.txt, line: 3, field: 3, value: true, tol: 0.1}", "'tol' has no effect"),
            ("{file: results.txt, line: 1, field: 2, value: '-42.5', tol: 0.1}", "one in quotes is a text"),
            ("{directory: output_dir, count_files: 2, from_previous: true}", "'from_previous' has no effect"),
        ],
    )
    def test_error(self, ws, match, message):
        ws.mock()
        ws.matches(f"a: {match}")
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert "Match 'Inputs > input.txt > Matches > a'" in result.log
        assert message in result.log

    @pytest.mark.parametrize(
        "match",
        [
            "{file: results.txt, line: 3, field: 2, value: converged, tol: null}",
            # The tolerance is used by the second element
            "{file: results.txt, line: [3, 1], field: 2, value: [converged, -42.5], tol: 0.1}",
            "{file: results.txt, grep: WARNING, count: 3, tol: 1}",
        ],
    )
    def test_accepted(self, ws, match):
        ws.mock()
        ws.matches(f"a: {match}")
        assert ws.run().rc == ExitCode.OK

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("RenameTo: a\nInputs:\n  input.txt:\n", "'RenameTo' has no effect, as no input uses"),
            ("Inputs:\n  input.txt: {RenameTo: a}\n", "'RenameTo' of input 'input.txt' has no effect"),
            ("Matches: {a: {file: out}}\nInputs:\n  input.txt: {Matches: {}}\n", "Match 'Matches > a': a reference"),
            ("Inputs:\n  input.txt: {Executable: null}\n", "'Executable' of input 'input.txt'"),
            ('Inputs:\n  "a\\0b":\n', "has a null character"),
            ('Arguments: ["a\\0b"]\nInputs:\n  input.txt:\n', "must be a list of strings or integers"),
        ],
    )
    def test_inputs(self, ws, text, message):
        ws.mock()
        ws.config(f"Name: T\nExecutable: mock.py\n{text}")
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert message in result.log

    def test_location_of_the_other_errors(self, ws):
        ws.config("Name: T\nInputs:\n  input.txt:\n")
        assert "No 'Executable' defined for input 'input.txt'" in ws.run().log
        ws.mock()
        ws.matches("a: {file: [x, y], line: 1, field: 1, value: [1, 2, 3]}")
        assert "Match 'Inputs > input.txt > Matches > a': " in ws.run().log

    @pytest.mark.parametrize("name", ["stdout", "stderr"])
    def test_names_of_the_streams(self, ws, name):
        ws.mock()
        ws.input(name)
        ws.config(f"Name: T\nExecutable: mock.py\nInputs:\n  input.txt: {{ExtraFiles: [{name}]}}\n")
        assert f"cannot be copied to '{name}'" in ws.run().log
        ws.config(f"Name: T\nExecutable: mock.py\nInputs:\n  {name}:\n")
        assert f"cannot be copied to '{name}'" in ws.run().log

    def test_empty_directory(self, ws):
        """It is the working directory."""
        ws.mock()
        ws.matches("a: {directory: '', file_is_present: results.txt}")
        assert ws.run().rc == ExitCode.OK
