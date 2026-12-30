"""End-to-end tests of ``pseudotest``: matches, input methods and the execution of the inputs."""

import logging
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pseudotest.exceptions import ExitCode, ExtractionError
from pseudotest.formatting import Colors
from pseudotest.matchers import register_match_handler
from pseudotest.runner import PseudoTestRunner

ENERGY = "energy: {file: results.txt, grep: 'Energy:', field: 2, value: -42.5000}"


def work_dir_of(out: str) -> Path:
    """Return the working directory printed in the output of a run."""
    return Path(re.search(r"Using workdir: (.+)", out).group(1))


def status_line(out: str, name: str) -> str:
    """Return the status, OK or FAIL, displayed for the match or step *name*."""
    found = re.search(rf"^ *{re.escape(name)} +\[ ?(OK|FAIL) ?\]$", out, re.MULTILINE)
    assert found, f"no status line for {name!r} in:\n{out}"
    return found.group(1)


# ---------------------------------------------------------------------------
# Matches
# ---------------------------------------------------------------------------


class TestMatches:
    def test_match_types(self, ws):
        ws.mock()
        ws.matches(
            """\
            by_field: {file: results.txt, grep: 'Energy:', field: 2, value: -42.5000}
            string: {file: results.txt, grep: Status, field: 2, value: converged}
            by_line: {file: results.txt, line: 4, field: 2, value: 10}
            last_line: {file: results.txt, line: -1, field: 1, value: 'WARNING:'}
            offset: {file: results.txt, grep: 'Energy:', line: 1, field: 3, value: 1.2345e-03}
            by_column: {file: results.txt, line: 1, column: 9, value: -42.5000}
            complex: {file: results.txt, grep: 'Energy:', field_re: 4, field_im: 5, value: 0.5}
            line_count: {file: results.txt, grep: WARNING, count: 2}
            file_size: {file: results.txt, size: 135}
            present: {directory: output_dir, file_is_present: data_a.txt}
            files: {directory: output_dir, count_files: 2}
            """
        )
        result = ws.run()
        assert result.rc == ExitCode.OK
        names = ["by_field", "string", "by_line", "last_line", "offset", "by_column", "complex", "line_count"]
        for name in [*names, "file_size", "present", "files"]:
            assert status_line(result.out, name) == "OK"
        assert "Total matches     :    11" in result.out

    def test_mismatch_is_detailed(self, ws):
        ws.mock()
        ws.matches("energy: {file: results.txt, grep: 'Energy:', field: 2, value: 999.9}")
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert status_line(result.out, "energy") == "FAIL"
        assert "Calculated value : -42.5000" in result.out
        assert "Reference value  : 999.9" in result.out
        assert "Failed matches    :     1" in result.out

    def test_extraction_failure_is_reported(self, ws):
        ws.mock()
        ws.matches("missing_pattern: {file: results.txt, grep: 'Not there', field: 2, value: 1}")
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert status_line(result.out, "missing_pattern") == "FAIL"
        assert "'Not there' not found in 'results.txt'" in result.out

    def test_occurrence_and_regex(self, ws):
        ws.mock(files={"log": "step 1 E=1.50\nstep 2 E=1.25 (a)\nstep 3 E=1.20 (b)\n"})
        ws.matches("""\
            file: log
            last: {grep: step, occurrence: -1, field: 2, value: 3}
            second: {grep: step, occurrence: 2, column: 10, value: 1.25}
            before last: {grep: step, occurrence: -1, line: -1, field: 2, value: 2}
            group: {regex: 'E=(\\S+)', occurrence: -1, value: 1.20}
            by field: {regex: '^step +2', field: 2, value: 2}
            number: {regex: '\\([ab]\\)$', count: 2}
            missing: {grep: step, occurrence: 4, field: 2, value: 1}
            text: {regex: 'step 9', field: 2, value: 1}
            optional: {regex: 'step(x)?', value: 1}
        """)
        result = ws.run()
        assert "Failed matches    :     3" in result.out
        assert "Occurrence 4 of 'step' not found in 'log', which has 3" in result.out
        assert "'step 9' not found in 'log'" in result.out
        assert "The group of 'step(x)?' is not in line 'step 1 E=1.50'" in result.out

    def test_control_characters_of_a_value(self, ws):
        """They could hide the value in a terminal."""
        ws.mock(files={"log": "E \x1b[2K\x9b1\n"})
        ws.matches("e: {file: log, line: 1, field: 2, value: 1.0}")
        assert r"Calculated value : '\x1b[2K\x9b1'" in ws.run().out

    @pytest.mark.parametrize("function", ["is_file", "open"])
    def test_unreadable_files(self, ws, monkeypatch, function):
        """Root can read everything, so the answers of the system are replaced."""
        ws.mock()
        ws.input("table", "1\n")
        ws.matches("m: {file: results.txt, reference_file: table}")
        original = getattr(Path, function)
        unreadable = "table"

        def fail(path, *args, **kwargs):
            if path.name == unreadable:
                raise PermissionError(13, "Permission denied")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, function, fail)
        result = ws.run()
        assert (result.rc, "table: Permission denied" in result.log) == (ExitCode.USAGE, True)
        unreadable = ws.test_file.name
        result = ws.run()
        assert (result.rc, "Failed to load test file" in result.log) == (ExitCode.USAGE, True)

    def test_named_pipe(self, ws):
        """Reading a pipe that nothing writes to would wait for ever."""
        ws.executable("#!/bin/sh\nmkfifo pipe\n")
        ws.matches("pipe: {file: pipe, grep: x, count: 0}")
        result = ws.run()
        assert (result.rc, "'pipe' cannot be read: not a regular file" in result.out) == (ExitCode.TEST_FAILURE, True)

    def test_relative_tolerance(self, ws):
        """The larger of the two tolerances is used."""
        ws.mock(files={"log": "1010.0\n0.0020\n1010.0\n1.0\n"})
        ws.matches("""\
            file: log
            field: 1
            rtol: 0.01
            large: {line: 1, value: 1000}
            small: {line: 2, value: 0.0010, tol: 0.001}
            zero: {line: 2, value: 0, tol: 0.002}
            too far: {line: 3, value: 990}
            infinite: {line: 4, value: .inf}
        """)
        result = ws.run()
        assert "Failed matches    :     2" in result.out
        assert "Tolerance        : 9.9" in result.out

    def test_reference_file(self, ws):
        ws.mock(files={"spectrum": "# E I\n1.0 0.50\n2.0 0.71\n"})
        ws.input("reference/spectrum.dat", "1.0 0.50\n2.0 0.70\n")
        ws.matches("""\
            file: spectrum
            reference_file: reference/spectrum.dat
            close: {tol: 0.1}
            columns: {match: [E, I], field: [1, 2]}
            missing: {file: other}
        """)
        result = ws.run("-r", str(ws.report))
        assert status_line(result.out, "close") == "OK"
        assert status_line(result.out, "E") == "OK"
        assert "1 value differs, by up to 0.01. The first one is in line 3, field 2: 0.71 instead of 0.70" in result.out
        assert "'other' not found" in result.out
        entry = ws.load_report()["Inputs"]["input.txt"]["Matches"]["close"]
        assert entry["reference_file"] == entry["reference"] == "reference/spectrum.dat"

        # A reference file is never updated
        before = ws.test_file.read_text()
        ws.update("-t")
        assert ws.test_file.read_text() == before

    def test_missing_reference_file(self, ws):
        ws.mock()
        ws.matches("tables: {table: {file: results.txt, reference_file: missing.dat}}")
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert "Reference file not found: " in result.log

    def test_fortran_numbers(self, ws):
        """Three-digit exponents have no letter, and complex numbers are in parentheses."""
        ws.mock(files={"log": "0.1500-100 (3.0E+00,4.0E+00)\n"})
        ws.matches("""\
            file: log
            line: 1
            small: {field: 1, value: 1.5e-101, tol: 1.0e-104}
            magnitude: {field_re: 2, field_im: 3, value: 5.0}
        """)
        assert ws.run().rc == ExitCode.OK

    def test_group_parameters_are_inherited(self, ws):
        ws.mock()
        ws.matches(
            """\
            results_group:
              file: results.txt
              energy: {grep: 'Energy:', field: 2, value: -42.5000}
              iterations: {grep: Iterations, field: 2, value: 10}
            """
        )
        result = ws.run()
        assert result.rc == ExitCode.OK
        assert "      results_group\n" in result.out
        assert status_line(result.out, "iterations") == "OK"

    @pytest.mark.parametrize(
        ("names", "expected"),
        [("match: [energy, iterations]", ["energy", "iterations"]), ("", ["multi[0]", "multi[1]"])],
        ids=["named", "indexed"],
    )
    def test_broadcast(self, ws, names, expected):
        ws.mock()
        ws.matches(
            f"""\
            multi:
              {names}
              file: results.txt
              grep: ['Energy:', Iterations]
              field: 2
              value: [-42.5000, 10]
            """
        )
        result = ws.run()
        assert result.rc == ExitCode.OK
        for name in expected:
            assert status_line(result.out, name) == "OK"

    def test_registered_match_type(self, ws, restore_match_registry):
        """The example of a new match type of the developer guide."""

        def handle_line_count(work_dir, params):
            try:
                lines = (work_dir / params["file"]).read_text().splitlines()
            except OSError as e:
                raise ExtractionError(f"'{params['file']}' cannot be read: {e.strerror}", "line_count") from e
            return str(len(lines)), "line_count"

        register_match_handler(
            predicate=lambda params: "file" in params and "line_count" in params,
            handler=handle_line_count,
            keys={"file", "line_count"},
            reference_keys={"line_count"},
        )
        ws.mock()
        ws.matches("output_lines: {file: results.txt, line_count: 6}")
        assert ws.run().rc == ExitCode.OK


# ---------------------------------------------------------------------------
# Input methods and input files
# ---------------------------------------------------------------------------

STDIN_READER = """\
#!/usr/bin/env python3
import sys

data = sys.stdin.read()
with open("results.txt", "w") as f:
    f.write(f"got {len(data)} bytes\\n")
"""

ARGUMENT_READER = """\
#!/usr/bin/env python3
import sys

with open(sys.argv[1]) as f:
    data = f.read()
with open("results.txt", "w") as f:
    f.write(f"got {len(data)} bytes\\n")
"""


class TestInputs:
    @pytest.mark.parametrize(("method", "script"), [("argument", ARGUMENT_READER), ("stdin", STDIN_READER)])
    def test_input_method(self, ws, method, script):
        ws.executable(script)
        ws.input(content="hello world\n")
        ws.config(
            f"""\
            Name: Input method
            Executable: mock.py
            InputMethod: {method}
            Inputs:
              input.txt:
                Matches:
                  bytes: {{file: results.txt, line: 1, field: 2, value: 12}}
            """
        )
        assert ws.run().rc == ExitCode.OK

    def test_rename_method(self, ws):
        ws.mock({"results.txt": "rename_ok 1\n"}, requires=("inp.dat",))
        ws.config(
            """\
            Name: Rename method
            Executable: mock.py
            InputMethod: rename
            RenameTo: inp.dat
            Inputs:
              input.txt:
                Matches:
                  ok: {file: results.txt, line: 1, field: 2, value: 1}
            """
        )
        assert ws.run().rc == ExitCode.OK

    @pytest.mark.parametrize(
        ("method", "working_name"),
        [("argument", "input.txt"), ("stdin", "input.txt"), ("rename\nRenameTo: inp", "inp")],
    )
    def test_input_file_removed_after_run(self, ws, method, working_name):
        """The input file is not mistaken for an output, whatever the input method."""
        ws.mock()
        ws.config(f"Name: Cleanup\nExecutable: mock.py\nInputMethod: {method}\nInputs:\n  input.txt: {{}}\n")
        result = ws.run("--preserve")
        assert result.rc == ExitCode.OK
        work_dir = work_dir_of(result.out)
        assert (work_dir / "results.txt").exists()
        assert not (work_dir / working_name).exists()

    def test_input_in_subdirectory_is_used_by_name(self, ws):
        ws.executable(ARGUMENT_READER)
        ws.input("inputs/case.in", content="hello world\n")
        ws.config(
            """\
            Name: Input in subdirectory
            Executable: mock.py
            Inputs:
              inputs/case.in:
                Matches:
                  bytes: {file: results.txt, line: 1, field: 2, value: 12}
            """
        )
        assert ws.run().rc == ExitCode.OK

    def test_input_without_parameters(self, ws):
        """An input written as 'input.txt:' runs with the top-level parameters."""
        ws.mock()
        ws.config("Name: No parameters\nExecutable: mock.py\nInputs:\n  input.txt:\n")
        assert ws.run().rc == ExitCode.OK

    def test_extra_files_are_copied(self, ws):
        ws.mock({"results.txt": "extra_ok 1\n"}, requires=("extra.dat",))
        ws.input("data/extra.dat", content="extra content\n")
        ws.config(
            """\
            Name: Extra files
            Executable: mock.py
            Inputs:
              input.txt:
                ExtraFiles: [data/extra.dat]
                Matches:
                  ok: {file: results.txt, line: 1, field: 2, value: 1}
            """
        )
        assert ws.run().rc == ExitCode.OK


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


class TestExecution:
    def test_failed_execution_shows_end_of_output(self, ws):
        ws.mock({}, exit_code=1, stdout="".join(f"line {i}\n" for i in range(20)))
        ws.matches(ENERGY)
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert status_line(result.out, "Execution") == "FAIL"
        assert "=== STDOUT from input.txt ===" in result.out
        assert "showing last 10 lines" in result.out
        assert "line 19\n" in result.out
        assert "line 5\n" not in result.out
        # Matches are not evaluated after a failed execution
        assert "Total matches     :     0" in result.out

    def test_expected_failure(self, ws):
        ws.mock({}, exit_code=1, stdout="some output\n")
        ws.config("Name: Expected failure\nExecutable: mock.py\nInputs:\n  input.txt:\n    ExpectedFailure: true\n")
        result = ws.run()
        assert result.rc == ExitCode.OK
        assert status_line(result.out, "Failed execution") == "OK"
        assert "STDOUT" not in result.out

    def test_expected_failure_that_succeeds_fails(self, ws):
        ws.mock()
        ws.config("Name: Expected failure\nExecutable: mock.py\nInputs:\n  input.txt:\n    ExpectedFailure: true\n")
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert status_line(result.out, "Failed execution") == "FAIL"

    @pytest.mark.parametrize(("exit_code", "rc"), [(2, ExitCode.OK), (1, ExitCode.TEST_FAILURE)])
    def test_expected_exit_code(self, ws, exit_code, rc):
        ws.mock(exit_code=exit_code)
        ws.config("Name: T\nExecutable: mock.py\nInputs:\n  input.txt:\n    ExpectedFailure: 2\n")
        result = ws.run()
        assert result.rc == rc
        assert ("ended with exit code 1 instead of 2" in result.out) == (exit_code == 1)

    def test_timeout_of_an_input(self, ws):
        ws.mock(sleep=10)
        ws.config("Name: T\nExecutable: mock.py\nInputs:\n  input.txt:\n    Timeout: 0.3\n")
        result = ws.run("-t", "60")
        assert result.rc == ExitCode.TEST_FAILURE
        assert "timed out after 0.3 s" in result.out

    def test_expected_failure_does_not_accept_a_timeout(self, ws):
        ws.mock(sleep=30)
        ws.config("Name: Expected failure\nExecutable: mock.py\nInputs:\n  input.txt:\n    ExpectedFailure: true\n")
        result = ws.run("-t", "1")
        assert result.rc == ExitCode.TEST_FAILURE
        assert "timed out after 1 s" in result.out
        assert status_line(result.out, "Failed execution") == "FAIL"

    def test_expected_failure_does_not_accept_a_missing_launcher(self, ws, monkeypatch):
        monkeypatch.setenv("MPIEXEC", "missing_launcher")
        ws.mock(exit_code=1)
        ws.config("Name: Expected failure\nExecutable: mock.py\nInputs:\n  input.txt:\n    ExpectedFailure: true\n")
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert "failed to run" in result.out

    def test_warning_without_matches(self, ws):
        ws.mock()
        ws.matches("{}")
        result = ws.run()
        assert result.rc == ExitCode.OK
        assert "Warning: no match was evaluated" in result.out
        ws.matches(ENERGY)
        assert "Warning" not in ws.run().out

    def test_standard_input_is_empty(self, ws, monkeypatch):
        """A program that reads its standard input must not wait for the terminal, nor read the input of a script."""
        ws.executable(STDIN_READER)
        ws.matches("bytes: {file: results.txt, line: 1, field: 2, value: 0}")
        read_end, write_end = os.pipe()
        os.write(write_end, b"text")
        os.close(write_end)
        saved = os.dup(0)
        os.dup2(read_end, 0)
        try:
            assert ws.run("-t", "5").rc == ExitCode.OK
        finally:
            os.dup2(saved, 0)
            os.close(saved)
            os.close(read_end)

    @pytest.mark.parametrize(
        "check",
        [
            "file: results.txt, grep: 'Energy:', field: 2, value: -42.5",
            "file: results.txt, size: 135",
            "directory: output_dir, file_is_present: data_a.txt",
        ],
    )
    def test_file_of_a_previous_input(self, ws, check):
        """A file that an input did not write is that of a previous one, and would hide that nothing was written."""
        ws.mock(name="write.py")
        ws.mock({"new.txt": ""}, name="nothing.py")
        ws.input("second.txt")

        def config(extra=""):
            ws.config(
                f"Name: Test\nInputs:\n  input.txt:\n    Executable: write.py\n    Matches:\n      a: {{{check}}}\n"
                f"  second.txt:\n    Executable: nothing.py\n    Matches:\n      b: {{{check}{extra}}}\n"
            )

        config()
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert status_line(result.out, "a") == "OK"
        assert status_line(result.out, "b") == "FAIL"
        assert "The file was not written by this input" in result.out

        config(", from_previous: true")
        assert ws.run().rc == ExitCode.OK

    @pytest.mark.parametrize(
        ("script", "rc"), [("exit 0", ExitCode.TEST_FAILURE), ("echo '1 2' > spectrum.dat", ExitCode.OK)]
    )
    def test_extra_file_is_not_an_output(self, ws, script, rc):
        """The copy of a reference file would match it, although nothing was written."""
        ws.executable(f"#!/bin/sh\n{script}\n")
        ws.input("spectrum.dat", "1 2\n")
        ws.config(
            """
            Name: Test
            Executable: mock.py
            ExtraFiles: ['*.dat']
            Inputs:
              input.txt:
                Matches:
                  table: {file: spectrum.dat, reference_file: spectrum.dat}
            """
        )
        result = ws.run()
        assert result.rc == rc
        assert ("copied from 'ExtraFiles'" in result.out) == (rc != ExitCode.OK)

    def test_file_written_again_is_not_that_of_a_previous_input(self, ws):
        ws.executable("#!/bin/sh\necho 'E 1' > out\n")
        inputs = [f"case_{i}" for i in range(20)]
        for name in inputs:
            ws.input(name)
        ws.config(
            "Name: Test\nExecutable: mock.py\nMatches:\n  e: {file: out, line: 1, field: 2, value: 1}\nInputs:\n"
            + "".join(f"  {name}:\n" for name in inputs)
        )
        assert ws.run().rc == ExitCode.OK

    def test_output_with_the_date_and_size_of_the_previous_one(self, ws):
        """A program can set the date of its output, which must be read again for each input."""
        ws.executable("#!/bin/sh\ncp $1 out; touch -t 202001010000 out\n")
        ws.input("a", "E 1.0\n")
        ws.input("b", "E 2.0\n")
        ws.config(
            "Name: Test\nExecutable: mock.py\nMatches:\n  energy: {file: out, line: 1, field: 2, value: 1.0}\n"
            "Inputs:\n  a:\n  b:\n"
        )
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert "Calculated value : 2.0" in result.out

    @pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
    def test_request_to_end_stops_the_executable(self, ws, number):
        """The executable is not in the process group of the command, which must stop it."""
        ws.executable("#!/bin/sh\necho $$ > ../pid\nexec sleep 30\n")
        ws.matches("")
        command = [sys.executable, "-m", "pseudotest", str(ws.test_file), "-D", str(ws.bin)]
        process = subprocess.Popen(command, env=os.environ | {"TMPDIR": str(ws.work_root)}, stdout=subprocess.DEVNULL)
        pid_file = ws.work_root / "pid"
        while not (pid_file.exists() and pid_file.read_text()):
            time.sleep(0.02)
        process.send_signal(number)
        assert process.wait(10) == 128 + number
        # The working directory is removed too
        assert list(ws.work_root.iterdir()) == [pid_file]
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)

    def test_stderr_of_successful_execution_not_shown(self, ws):
        ws.mock(stderr="some warning on stderr\n")
        ws.matches(ENERGY)
        result = ws.run()
        assert result.rc == ExitCode.OK
        assert "some warning on stderr" not in result.out

    def test_timeout_is_reported(self, ws):
        ws.mock(sleep=30)
        ws.matches(ENERGY)
        result = ws.run("-t", "1")
        assert result.rc == ExitCode.TEST_FAILURE
        assert "=== input.txt: timed out after 1 s ===" in result.out

    def test_disabled_test_is_skipped(self, ws):
        ws.config("Name: Disabled\nEnabled: false\nExecutable: missing.py\nInputs:\n  input.txt: {}\n")
        result = ws.run()
        assert result.rc == ExitCode.OK
        assert "Test disabled: skipping test" in result.out

    def test_inputs_share_the_working_directory(self, ws):
        """Each input runs in the working directory of the previous ones, e.g. to restart from their outputs."""
        ws.executable(
            """\
            #!/usr/bin/env python3
            with open("history.txt", "a") as f:
                f.write("run\\n")
            """
        )
        ws.input("second.txt")
        ws.config(
            """\
            Name: Shared working directory
            Executable: mock.py
            Inputs:
              input.txt:
                Matches:
                  runs: {file: history.txt, grep: run, count: 1}
              second.txt:
                Matches:
                  runs: {file: history.txt, grep: run, count: 2}
            """
        )
        assert ws.run().rc == ExitCode.OK

    @pytest.mark.parametrize("preserve", [True, False])
    def test_working_directory_removed_unless_preserved(self, ws, preserve):
        ws.mock()
        ws.matches(ENERGY)
        result = ws.run(*(["--preserve"] if preserve else []))
        assert result.rc == ExitCode.OK
        assert (work_dir_of(result.out) / "results.txt").exists() is preserve

    def test_runner_reuse_resets_counters(self, ws):
        ws.mock()
        ws.matches("wrong: {file: results.txt, grep: 'Energy:', field: 2, value: 1}")
        runner = PseudoTestRunner()
        runner.run(str(ws.test_file), str(ws.bin), False, 60)
        summary = runner.run(str(ws.test_file), str(ws.bin), False, 60)
        assert (summary.total_matches, summary.failed_matches) == (1, 1)


class TestPythonAPI:
    def test_run_returns_summary(self, ws):
        ws.mock()
        ws.matches(
            """\
            energy: {file: results.txt, grep: 'Energy:', field: 2, value: -42.5000}
            wrong: {file: results.txt, grep: Iterations, field: 2, value: 11}
            """
        )
        summary = PseudoTestRunner().run(str(ws.test_file), str(ws.bin), False, 60)

        assert summary.name == "Test"
        assert (summary.enabled, summary.failed_executions) == (True, 0)
        assert [(result.name, result.passed) for result in summary.match_results] == [
            ("energy", True),
            ("wrong", False),
        ]
        assert (summary.total_matches, summary.failed_matches, summary.passed) == (2, 1, False)
        assert summary.exit_code == ExitCode.TEST_FAILURE
        assert summary.updated_file is None

    def test_update_mode_as_value(self, ws):
        """The update mode can be given by its value, and the summary gives the updated file."""
        ws.mock()
        ws.matches("wrong: {file: results.txt, grep: Iterations, field: 2, value: 11}")
        summary = PseudoTestRunner().run(str(ws.test_file), str(ws.bin), False, 60, update_mode="reference")
        assert summary.updated_file == ws.test_file
        assert ws.load_matches()["wrong"]["value"] == 10

    def test_disabled_test(self, ws):
        ws.config("Name: Disabled\nEnabled: false\nExecutable: missing.py\nInputs:\n  input.txt: {}\n")
        summary = PseudoTestRunner().run(str(ws.test_file), str(ws.bin), False, 60)
        assert (summary.name, summary.enabled, summary.total_matches, summary.exit_code) == (
            "Disabled",
            False,
            0,
            ExitCode.OK,
        )

    def test_colors_used_for_all_statuses(self, ws):
        """The colors given to the runner are used for the executions and the matches."""
        colors = Colors()
        colors.BLUE, colors.RED, colors.GREEN, colors.RESET = "<b>", "<r>", "<g>", "</>"
        ws.mock()
        ws.matches(
            """\
            energy: {file: results.txt, grep: 'Energy:', field: 2, value: -42.5000}
            wrong: {file: results.txt, grep: Iterations, field: 2, value: 11}
            """
        )
        PseudoTestRunner(colors=colors).run(str(ws.test_file), str(ws.bin), False, 60)
        out = ws.run_output()
        assert "<b>***** Test *****</>" in out
        assert re.search(r"Execution +\[<g> OK </>\]", out)
        assert re.search(r"energy +\[<g> OK </>\]", out)
        assert re.search(r"wrong +\[<r>FAIL</>\]", out)


class TestMPI:
    def test_processors_ignored_without_mpiexec(self, ws, monkeypatch):
        monkeypatch.delenv("MPIEXEC", raising=False)
        ws.mock()
        ws.config("Name: Serial\nExecutable: mock.py\nInputs:\n  input.txt:\n    Processors: 4\n")
        assert ws.run().rc == ExitCode.OK

    @pytest.mark.parametrize(
        ("options", "limit"), [("--timeout-factor=0.5", "0.1"), ("--timeout-factor=2 --timeout=9", "0.4")]
    )
    def test_timeout_factor(self, ws, options, limit):
        ws.mock(sleep=30)
        ws.config("Name: Test\nExecutable: mock.py\nTimeout: 0.2\nInputs:\n  input.txt:\n")
        assert f"timed out after {limit} s" in ws.run(*options.split()).out

    def test_launcher_runs_executable(self, ws, monkeypatch):
        """A fake launcher records its process-count arguments, then runs the executable."""
        record = ws.root / "launcher_args.txt"
        launcher = ws.executable(
            f"""\
            #!/usr/bin/env python3
            import os, sys

            with open({str(record)!r}, "w") as f:
                f.write(" ".join(sys.argv[1:3]))
            os.execv(sys.argv[3], sys.argv[3:])
            """,
            name="mpiexec",
        )
        monkeypatch.setenv("MPIEXEC", str(launcher))
        ws.mock()
        ws.config(
            f"""\
            Name: MPI
            Executable: mock.py
            Inputs:
              input.txt:
                Processors: 4
                Matches:
                  {ENERGY}
            """
        )
        assert ws.run().rc == ExitCode.OK
        assert record.read_text() == "-np 4"


def test_arguments_as_written(ws):
    ws.executable('#!/bin/sh\necho "$1 $2 $V"\n')
    ws.config(
        """
        Name: Test
        Executable: mock.py
        Arguments: [007, 0x10]
        Environment: {V: 0012}
        Inputs:
          input.txt:
            Matches:
              text: {file: stdout, grep: 007 0x10 0012, count: 1}
        """
    )
    assert ws.run().rc == ExitCode.OK


def test_regex_does_not_see_the_end_of_the_line(ws):
    ws.mock({"out": "a\nb \n"})
    ws.matches(r"spaces: {file: out, regex: '\s+$', count: 1}")
    assert ws.run().rc == ExitCode.OK


@pytest.mark.parametrize(("field", "value"), [(1, "1.0"), (2, "2.0"), (1, "(1.0")])
def test_part_of_a_complex_number(ws, field, value):
    ws.mock({"out": "(1.0,2.0)\n"})
    ws.matches(f"part: {{file: out, line: 1, field: {field}, value: {value}}}")
    assert ws.run().rc == ExitCode.OK


class TestComputedValues:
    """The digits of a value that the program did not print do not tell its precision."""

    @pytest.mark.parametrize(
        ("printed", "value", "tol", "rc"),
        [
            ("0.0E+00 0.0E+00", 0, "1e-8", ExitCode.OK),
            ("3.0 4.0", 5, "0.1", ExitCode.OK),
            ("3.0 4.0", 5, "0.01", ExitCode.TEST_FAILURE),
            # The magnitude has many digits, but the parts only one decimal
            ("2.2 2.2", 3.111269837220809, "1e-6", ExitCode.TEST_FAILURE),
            ("inf 1.0", ".inf", "1e-3", ExitCode.OK),
            ("2.2000000 2.20", 3.111269837220809, "0.01", ExitCode.OK),
        ],
    )
    def test_magnitude(self, ws, printed, value, tol, rc):
        ws.mock(files={"out": f"{printed}\n"})
        ws.matches(f"z: {{file: out, line: 1, field_re: 1, field_im: 2, value: {value}, tol: {tol}}}")
        result = ws.run()
        assert result.rc == rc
        assert ("larger tolerance" in result.out or "precision" in result.out.lower()) is (rc != ExitCode.OK)

    def test_updated_tolerance_of_a_magnitude(self, ws):
        ws.mock(files={"out": "3.000000 4.000000\n"})
        ws.matches("z: {file: out, line: 1, field_re: 1, field_im: 2, value: 5.000001}")
        ws.update("-t")
        assert ws.load_matches()["z"]["tol"] == 1.1e-6
        assert ws.run().rc == ExitCode.OK


class TestOverriddenLocation:
    def test_file_and_directory(self, ws):
        ws.mock()
        ws.matches(
            """\
            in_file:
              file: results.txt
              files: {directory: output_dir, count_files: 2}
            in_directory:
              directory: output_dir
              n_lines: {file: results.txt, grep: WARNING, count: 2}
            """
        )
        assert ws.run().rc == ExitCode.OK


class TestFiles:
    def test_read_only_extra_directory(self, ws):
        """The next input needs a writable copy, and root could write anyway."""
        ws.input("data/f")
        ws.input("b.in")
        ws.executable("#!/bin/sh\nls -ld data | cut -c1-4 >> modes\nchmod 500 data .\n")
        ws.config("Name: T\nExecutable: mock.py\nExtraFiles: [data]\nInputs:\n  input.txt:\n  b.in:\n")
        assert ws.run("--preserve").rc == ExitCode.OK
        [work_dir] = ws.work_root.iterdir()
        assert (work_dir / "modes").read_text() == "drwx\n" * 2
        assert not (work_dir / "b.in").exists()

    def test_read_only_directory_is_removed(self, ws):
        """Root can remove it anyway, so the directory must be made writable first."""
        ws.executable("#!/bin/sh\nmkdir -p a/b\nln -s /missing a/link\ntouch a/b/f\nchmod 500 a/b a\n")
        ws.matches("a: {directory: a, count_files: 1}")
        ws.run()
        assert list(ws.work_root.iterdir()) == []

    def test_directory_that_cannot_be_removed(self, ws, monkeypatch, caplog):
        caplog.set_level(logging.DEBUG)
        ws.mock()
        ws.matches("a: {file: results.txt, line: 1, field: 2, value: -42.5}")
        monkeypatch.setattr("shutil.rmtree", lambda *args, **kwargs: None)
        result = ws.run()
        assert "Cannot remove the directory" in result.log
        assert "Removed directory" not in result.log

    def test_utf8_whatever_the_locale(self, ws):
        ws.mock(files={"out": ""})
        ws.executable("#!/bin/sh\nprintf 'énergie 1.5\\n' > out\n")
        ws.matches("énergie: {file: out, grep: énergie, field: 2, value: 2.5}")
        env = {
            "PATH": os.environ["PATH"],
            "TMPDIR": str(ws.work_root),
            "LC_ALL": "C",
            "PYTHONUTF8": "0",
            "PYTHONCOERCECLOCALE": "0",
        }
        command = [sys.executable, "-m", "pseudotest", str(ws.test_file), "-D", str(ws.bin)]
        result = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
        assert (result.returncode, result.stderr) == (ExitCode.TEST_FAILURE, "")
        assert "\\xe9nergie" in result.stdout


class TestTimeoutOption:
    def test_decimal(self, ws):
        ws.mock(sleep=5)
        ws.matches("a: {file: results.txt, line: 1, field: 2, value: -42.5}")
        result = ws.run("--timeout", "0.2")
        assert result.rc == ExitCode.TEST_FAILURE
        assert "0.2" in result.out

    @pytest.mark.parametrize("value", ["-5", "0", "nan", "soon"])
    def test_invalid(self, ws, value, capsys):
        with pytest.raises(SystemExit) as exit_info:
            ws.run("--timeout", value)
        assert exit_info.value.code == ExitCode.USAGE
        assert f"'{value}' is not a positive number" in capsys.readouterr().err
