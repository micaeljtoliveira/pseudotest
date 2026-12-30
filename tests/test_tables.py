"""Unit tests for pseudotest.tables."""

import pytest

from pseudotest.exceptions import CliError, ExitCode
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


@pytest.mark.parametrize(
    ("lines", "options", "problem"),
    [
        (["0.0 1.5", "1.0 2.0", "2.0 4.0"], {"field_tolerances": {2: 0.5}, "tolerance": 0.1}, None),
        (["0.0 1.5", "1.0 2.0", "2.0 4.0"], {"field_tolerances": {-1: 0.5}}, None),
        (["0.0 1.5", "1.0 2.0", "2.0 4.0"], {"field_tolerances": {1: 0.5}}, "field 2: 1.5 instead of 1.00"),
        (["0.0 1.5", "1.0 2.0", "2.0 4.0"], {"field_tolerances": {1: 0.5}, "relative": 0.5}, None),
        # Another tolerance does not make up for that of the field
        (
            ["0.0 1.5", "1.0 2.0", "2.0 4.0"],
            {"field_tolerances": {2: 0}, "relative": 0.5},
            "field 2: 1.5 instead of 1.00",
        ),
        (REFERENCE, {"field_tolerances": {-3: 0.5}}, "No line has the field -3 of 'field_tol'"),
    ],
)
def test_field_tolerances(lines, options, problem):
    difference = find_table_difference(lines, REFERENCE, **options)
    assert difference is None if problem is None else problem in difference


def test_table_format(ws):
    """Header lines and other comments are not compared, also by an aggregate."""
    ws.mock({"out": "2026 12\n! new\n#1 1.0\n#2 2.5\n"})
    ws.input("ref", "2025\n\n#1 1.0\n  ! old\n#2 2.0\n")
    table = "table: {file: out, reference_file: ref, comment: '!%', skip_lines: 1, field_tol: {2: 0.5}}"
    total = "sum: {file: out, aggregate: sum, field: 2, value: 3.5, comment: '!', skip_lines: 1}"
    ws.matches(f"{table}\n{total}")
    assert ws.run("-r", str(ws.report)).rc == ExitCode.OK
    entry = ws.load_report()["Inputs"]["input.txt"]["Matches"]["table"]
    assert (entry["comment"], entry["skip_lines"], dict(entry["field_tol"])) == ("!%", 1, {2: 0.5})
    ws.matches("list: {file: out, reference_file: ref, comment: '!', skip_lines: [1, 1], tol: 0.5}")
    assert ws.run().rc == ExitCode.OK
    ws.matches("table: {file: out, reference_file: ref, skip_lines: 5}")
    assert "Reference file has no values" in ws.run().log
    ws.matches("table: {file: out, reference_file: ref, skip_lines: 1, comment: ''}")
    assert "The first one is in line 2, field 1: ! instead of #1" in ws.run().out


def test_inherited_field_tolerances(ws):
    """They do not replace the tolerance of a match with a single field."""
    ws.mock({"out": "1 2.5\n"})
    ws.input("ref", "1 2.0\n")
    ws.matches("g: {file: out, reference_file: ref, field_tol: {2: 1, 5: 1}, a: {field: 2, tol: 1e-6}}")
    assert "2.5 instead of 2.0" in ws.run().out


@pytest.mark.parametrize(
    ("keys", "problem"),
    [
        ("reference_file: ref, field_tol: {0: 1}", "'field_tol' must be a mapping of field numbers to tolerances"),
        ("reference_file: ref, field_tol: 1", "'field_tol' must be a mapping of field numbers to tolerances"),
        ("reference_file: ref, field_tol: {1: a}", "'field_tol' must be a mapping of field numbers to tolerances"),
        ("reference_file: ref, field: 1, field_tol: {1: 1}", "'field_tol' has no effect with 'field': use 'tol'"),
        ("line: 1, field: 1, value: 1, field_tol: {1: 1}", "'field_tol' has no effect without 'reference_file'"),
        (
            "line: 1, field: 1, value: 1, comment: '!'",
            "'comment' has no effect without 'reference_file' or",
        ),
        ("size: 1, skip_lines: 1", "'skip_lines' has no effect with 'size'"),
        ("reference_file: ref, comment: }", "'comment' must be a string of characters, in quotes"),
        ("reference_file: ref, skip_lines: -1", "'skip_lines' must be an integer, 0 or larger"),
    ],
)
def test_invalid_parameters(ws, keys, problem):
    ws.mock()
    ws.input("ref", "1\n")
    ws.matches(f"a: {{file: f, {keys.rstrip('}') if keys.endswith(': }') else keys}}}")
    result = ws.run()
    assert result.rc == ExitCode.USAGE
    assert problem in result.log


class TestUpdate:
    MATCHES = "table: {file: out, reference_file: ref, tol: 0.1}\na: {file: out, line: -1, field: 2, value: 1.0}"

    @pytest.fixture(autouse=True)
    def files(self, ws):
        ws.mock({"out": "# x\r\n1 1.5\n"})
        ws.input("ref", "1 1.0\n")
        ws.matches(f"{self.MATCHES}\n")

    def reference(self, ws):
        return (ws.root / "ref").read_bytes()

    def test_reference(self, ws):
        result = ws.update("-r")
        assert f"Updated reference file {ws.root / 'ref'}" in result.out
        assert self.reference(ws) == (b"# x\r\n1 1.5\n")
        assert ws.load_matches()["a"]["value"] == 1.5

    @pytest.mark.parametrize("mode", ["-r", "-R"])
    def test_passing(self, ws, mode):
        """Only -R replaces a reference file when the match passes."""
        ws.input("ref", "1 1.50\n")
        ws.matches("table: {file: out, reference_file: ref}")
        result = ws.update(mode)
        assert result.rc == ExitCode.OK
        assert ("Updated" in result.out) == (mode == "-R")
        assert self.reference(ws) == (b"1 1.50\n" if mode == "-r" else b"# x\r\n1 1.5\n")

    @pytest.mark.parametrize(
        ("mode", "keys", "table"),
        [
            ("-t", "", "1 2\n"),
            ("-r", "protected: true", "1 2\n"),
            ("-r", "", "# 1\n"),
            ("-r", "", "1 nan\n"),
            ("-r", "", "1 **\n"),
            ("-r", "", "1 1.0\n2 nan\n"),
            ("-r", "", "1 1.0 ***\n"),
            ("-r", "", None),
        ],
    )
    def test_unchanged(self, ws, mode, keys, table):
        ws.mock({} if table is None else {"out": table})
        ws.matches(f"table: {{file: out, reference_file: ref, {keys}}}")
        result = ws.update(mode)
        assert result.rc == ExitCode.TEST_FAILURE
        assert "Updated" not in result.out
        assert self.reference(ws) == b"1 1.0\n"
        warnings = {
            "# 1\n": "no values in 'out'",
            "1 nan\n": "has 'nan' instead of a number",
            "1 **\n": "has '**' instead",
            "1 1.0\n2 nan\n": "has 'nan' instead",
            "1 1.0 ***\n": "has '***' instead",
        }
        assert warnings.get(table, "") in result.log

    def test_other_output(self, ws):
        result = ws.update("-r", "-o", str(ws.root / "new.yaml"))
        assert "Not updating the reference file" in result.log
        assert self.reference(ws) == b"1 1.0\n"

    def test_inputs_with_different_files(self, ws):
        ws.input("1", "")
        ws.input("2", "")
        ws.input("ref", "0 1")
        (ws.root / "new").mkdir()
        ws.config("""
            Name: T
            Executable: cp.sh
            Inputs:
              "1": {}
              "2": {}
            Matches:
              table: {file: out, reference_file: [ref, ./new/../ref]}
            """)
        script = ws.bin / "cp.sh"
        script.write_text('#!/bin/sh\necho "$1 1" > out\n')
        script.chmod(0o755)
        result = ws.update("-r")
        assert "ref for 'table[0]', as another match uses it for a different file" in result.log
        assert self.reference(ws) == b"1 1\n"

    @pytest.mark.parametrize("from_previous", [False, True])
    def test_file_of_another_input(self, ws, from_previous):
        """Only a file that the input wrote, or that it uses on purpose, is a new reference."""
        ws.input("copied/out", "7 7\n")
        ws.mock({})
        ws.config(f"""
            Name: T
            Executable: mock.py
            ExtraFiles: [copied/out]
            Inputs:
              input.txt:
                Matches: {{t: {{file: out, reference_file: ref, from_previous: {str(from_previous).lower()}}}}}
            """)
        ws.update("-r")
        assert self.reference(ws) == (b"7 7\n" if from_previous else b"1 1.0\n")

    @pytest.mark.parametrize("matches", ["a: {F, field: 1}\nb: {F, field: 2}", "a: {F, field: [1, 2]}"])
    def test_fields_of_the_same_file(self, ws, matches):
        """A match that passes does not prevent the update that another one needs."""
        ws.mock({"out": "1 1.5\n"})
        ws.matches(matches.replace("F", "file: out, reference_file: ref"))
        result = ws.update("-r")
        assert self.reference(ws) == b"1 1.5\n"
        assert result.log == ""

    def test_file_that_suits_another_match(self, ws):
        ws.mock({"out": "1 1.5\n", "same": "1 1.00\n"})
        ws.matches("a: {file: same, reference_file: ref}\nb: {file: out, reference_file: ref}")
        assert "as another match uses it for a different file" in ws.update("-r").log
        assert self.reference(ws) == b"1 1.0\n"

    def test_protected_by_another_match(self, ws):
        matches = "a: {file: out, reference_file: ref, field: 1, protected: true}"
        ws.matches(f"{matches}\nb: {{file: out, reference_file: ./ref}}")
        assert "as a protected match uses it" in ws.update("-r").log
        assert self.reference(ws) == b"1 1.0\n"
        ws.mock({"out": "1 1.0\n"})
        assert ws.update("-R").log == ""

    def test_reference_file_that_cannot_be_written(self, ws, monkeypatch):
        def fail(file):
            raise CliError(f"Cannot write {file}: Permission denied")

        monkeypatch.setattr("pseudotest.config_updater.check_writable", fail)
        result = ws.update("-r", "--report", str(ws.report))
        assert result.rc == ExitCode.TEST_FAILURE
        assert "Permission denied" in result.log
        assert "Updated reference values" in result.out
        assert ws.report.exists()

    def test_dry_run_with_other_line_endings(self, ws):
        ws.mock({"out": "1 1.0\r\n2 2"})
        ws.input("ref", "1 1.0\n2 2\n")
        ws.matches("table: {file: out, reference_file: ref}")
        out = ws.update("-R", "--dry-run").out
        assert "-1 1.0\n-2 2\n+1 1.0\\r\n+2 2\n\\ No newline at end of file\n" in out

    def test_dry_run(self, ws):
        ws.mock({"out": "1 1.5\n\u00e9 1.5\n"})
        before = ws.test_file.read_text()
        result = ws.update("-r", "--dry-run", "-q")
        assert result.rc == ExitCode.TEST_FAILURE
        assert f"--- {ws.test_file}\n+++ {ws.test_file}\n@@" in result.out
        assert "value: 1.5}" in result.out
        assert f"+++ {ws.root / 'ref'}\n@@ -1 +1,2 @@\n-1 1.0\n+1 1.5\n+\u00e9 1.5" in result.out
        assert "Updated" not in result.out
        assert (ws.test_file.read_text(), self.reference(ws)) == (before, b"1 1.0\n")
        output = ws.root / "new.yaml"
        result = ws.update("-r", "--dry-run", "-o", str(output))
        assert f"+++ {output}" in result.out
        assert "ref" + "\n@@" not in result.out
        assert not output.exists()

    def test_dry_run_without_changes(self, ws):
        ws.mock({"out": "1 1.0\n"})
        result = ws.update("-R", "--dry-run")
        assert result.rc == ExitCode.OK
        assert "Nothing to update" in result.out


LOG = """\
Iteration 1
Eigenvalues:

  1 -1.0 1
  2  0.5 1

Iteration 2
Eigenvalues:
  # n E f
  1 -1.5 2
  2  0.7 1

  3  9.0 0
Total 0.7
"""


@pytest.mark.parametrize(
    ("keys", "total"),
    [
        ("grep: 'Eigenvalues:'", -0.5),
        ("grep: 'Eigenvalues:', occurrence: 2", -0.8),
        ("regex: '^(Eigen)', occurrence: -1", -0.8),
        ("grep: 'Iteration 1', line: 2", -0.5),
        ("grep: Iteration 2, line: 4", 0.7),
        ("grep: Iteration 2, line: 2, lines: 5", 8.2),
        ("grep: Total, line: -3, lines: 3", 9.7),
        ("grep: Total, line: 0, lines: 1", 0.7),
    ],
)
def test_table_inside_a_file(ws, keys, total):
    ws.mock({"log": LOG})
    ws.matches(f"total: {{file: log, {keys}, aggregate: sum, field: 2, value: {total}}}")
    result = ws.run()
    assert result.rc == ExitCode.OK, result.out


def test_reference_of_a_table_inside_a_file(ws):
    ws.mock({"log": LOG})
    ws.input("ref", "1 -1.5 2\n2 0.6 1\n")
    ws.matches("levels: {file: log, grep: 'Eigenvalues:', occurrence: -1, reference_file: ref}")
    result = ws.run("-r", str(ws.report))
    # The line is that of the file
    assert "The first one is in line 11, field 2: 0.7 instead of 0.6" in result.out
    assert ws.load_report()["Inputs"]["input.txt"]["Matches"]["levels"]["occurrence"] == -1

    ws.update("-r")
    assert (ws.root / "ref").read_text() == "  # n E f\n  1 -1.5 2\n  2  0.7 1\n"
    assert ws.run().rc == ExitCode.OK


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        ("grep: Eigenstates", "'Eigenstates' not found in 'log'"),
        ("grep: Total", "No line +1 from the line containing 'Total' in 'log'"),
        ("grep: Total, line: -1, lines: 3", "Only 2 lines of the table are in 'log', instead of 3"),
    ],
)
def test_table_that_is_not_there(ws, keys, message):
    ws.mock({"log": LOG})
    ws.input("ref", "1 2\n")
    ws.matches(f"table: {{file: log, reference_file: ref, {keys}}}")
    result = ws.run()
    assert result.rc == ExitCode.TEST_FAILURE
    assert message in result.out
    ws.update("-r")
    assert (ws.root / "ref").read_text() == "1 2\n"


def test_inherited_location_of_a_table(ws):
    ws.mock({"log": LOG})
    ws.input("ref", "1 -1.0 1\n2 0.5 1\n")
    ws.matches(
        """
        first:
          file: log
          grep: "Eigenvalues:"
          skip_lines: 3
          lines: 4
          table: {reference_file: ref}
          total: {aggregate: sum, field: 2, value: -0.5}
          spins: {regex: "Eigen(values)", aggregate: max, field: 1, value: 2}
          energy: {line: 2, field: 2, value: -1.0}
        """
    )
    result = ws.run()
    assert result.rc == ExitCode.OK, result.out + result.log


@pytest.mark.parametrize("pattern", ["regex: 'Levels$'", "regex: '^Levels[^:]'", "grep: Levels, occurrence: 2"])
def test_line_endings_of_a_table(ws, pattern):
    """The update writes the lines that were compared, with their own ends."""
    (ws.root / "log").write_bytes(
        b"Levels:\r\n1 1.0\r\n\r\nLevels\r\n2 2.0\r\n\xe9 3.0\r\n\r\nLevels (last)\r\n3 3.0\r\n"
    )
    ws.executable(f"#!/bin/sh\ncp {ws.root}/log .\n")
    ws.input("ref", "2 2.5\na 3.0\n")
    ws.matches(f"levels: {{file: log, {pattern}, reference_file: ref}}")
    expected = b"3 3.0\r\n" if "[^:]" in pattern else b"2 2.0\r\n\xe9 3.0\r\n"
    ws.update("-r")
    assert (ws.root / "ref").read_bytes() == expected
    assert ws.run().rc == ExitCode.OK


def test_table_found_by_a_group(ws):
    """The group is not the value if the match has its own field, or parameters of a table."""
    ws.mock({"log": LOG})
    ws.matches(
        """
        g:
          file: log
          aggregate: sum
          field: 2
          field_2: {regex: "^(Eigen)", field: 2, value: -0.5}
          offset: {regex: "^(Iteration)", line: 2, value: -0.5}
          one: {regex: "^(Eigen)", lines: 3, value: -0.5}
          group: {regex: "Total (.*)", value: 0.7}
        """
    )
    result = ws.run()
    assert "Failed matches    :     0" in result.out, result.out + result.log


@pytest.mark.parametrize("text", ["Forces:\n\n\nTimings:\n1 4.0\n", "Forces:\n# x\n\n1 4.0\n", "Forces:\n\n"])
def test_empty_table(ws, text):
    """The next table is not taken for it."""
    ws.mock({"log": text})
    ws.input("ref", "1 4.0\n")
    ws.matches(
        "total: {file: log, grep: Forces, aggregate: sum, field: 2, value: 4.0}\n"
        "table: {file: log, grep: Forces, reference_file: ref}"
    )
    result = ws.update("-r")
    assert "Failed matches    :     2" in result.out
    assert "No values in the table of 'log' found by 'Forces'" in result.out
    assert "as there are no values in the table of 'log' found by 'Forces'" in result.log


def test_lists_of_locations(ws):
    ws.mock({"log": LOG})
    ws.matches(
        "total: {file: log, match: [first, last], grep: [Iteration 1, Iteration 2], line: 2, lines: [3, 5], "
        "aggregate: sum, field: 2, value: [-0.5, 8.2]}"
    )
    assert ws.run().rc == ExitCode.OK
