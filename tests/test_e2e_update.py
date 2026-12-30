"""End-to-end tests of ``pseudotest-update``: tolerance (-t), reference (-r) and all-reference (-R) updates."""

from pathlib import Path
from typing import Any, NamedTuple

import pytest

from pseudotest.exceptions import ExitCode

OK = ExitCode.OK
FAIL = ExitCode.TEST_FAILURE

# Outputs of the executable for all the update tests
OUTPUT = {
    "results.txt": (
        "Energy: -42.5050 Ry\n"
        "Force: 3.0000 Ha\n"
        "Overflow: ***\n"
        "Converged: false\n"
        "Short: 1.23\n"
        "Wavefunction: 1.25568286E-01\n"
    ),
    "output_dir/found.txt": "ok\n",
}

# Tolerance written for the difference of 0.005 between -42.5050 and -42.5000
TOL = 0.0055

# Marks a parameter that must not be in the updated match
ABSENT = object()


def leaf(name: str, grep: str, value: str, **params: str) -> str:
    """Return a match of the second field of the line of results.txt containing *grep*, in YAML flow style."""
    extra = "".join(f", {key}: {param}" for key, param in params.items())
    return f"{name}: {{file: results.txt, grep: '{grep}', field: 2, value: {value}{extra}}}"


ENERGY = leaf("energy", "Energy:", "-42.5000")  # fails, the output is -42.5050
ENERGY_PASSING = leaf("energy", "Energy:", "-42.5050")
ENERGY_WITHIN_TOL = leaf("energy", "Energy:", "-42.5049", tol="0.001")  # passes, but differs from the output
ENERGY_PROTECTED = leaf("energy", "Energy:", "-42.5000", protected="true")
FORCE_FAILING = leaf("force", "Force:", "99.0000")
MISSING_FILE = "missing: {directory: output_dir, file_is_present: missing_file.txt}"


def lookup(matches: Any, path: str) -> Any:
    """Return the match at *path* (match names separated by '/') in *matches*."""
    for name in path.split("/"):
        matches = matches[name]
    return matches


class Case(NamedTuple):
    mode: str
    matches: str
    rc: int
    # Expected parameters of the updated matches, by match path; None when the test file must be unchanged
    expected: dict[str, dict[str, Any]] | None


CASES = {
    # Failing matches are updated
    "tolerance-set": Case("-t", ENERGY, FAIL, {"energy": {"value": -42.5, "tol": TOL}}),
    "tolerance-increased": Case(
        "-t", leaf("energy", "Energy:", "-42.5000", tol="0.001"), FAIL, {"energy": {"value": -42.5, "tol": TOL}}
    ),
    "tolerance-below-precision-reset": Case(
        "-t", leaf("energy", "Energy:", "-42.5050", tol="0.000001"), FAIL, {"energy": {"tol": 0.0}}
    ),
    "tolerance-not-below-output-precision": Case(
        "-t", leaf("short", "Short:", "1.225"), FAIL, {"short": {"value": 1.225, "tol": 0.01}}
    ),
    "reference": Case("-r", ENERGY, FAIL, {"energy": {"value": -42.505}}),
    "reference-keeps-tolerance": Case(
        "-r", leaf("energy", "Energy:", "-42.5000", tol="0.001"), FAIL, {"energy": {"value": -42.505, "tol": 0.001}}
    ),
    "reference-all": Case("-R", ENERGY, FAIL, {"energy": {"value": -42.505}}),
    "reference-bool": Case("-r", leaf("flag", "Converged:", "true"), FAIL, {"flag": {"value": False}}),
    "reference-only-failing": Case(
        "-r", f"{ENERGY}\n{FORCE_FAILING}", FAIL, {"energy": {"value": -42.505}, "force": {"value": 3.0}}
    ),
    # Passing matches are only updated by -R
    "tolerance-passing": Case("-t", ENERGY_PASSING, OK, None),
    "reference-passing": Case("-r", ENERGY_WITHIN_TOL, OK, None),
    "reference-all-passing": Case("-R", ENERGY_WITHIN_TOL, OK, {"energy": {"value": -42.505, "tol": 0.001}}),
    # Values that cannot be extracted, or are not numbers, are not written
    "tolerance-extraction-failure": Case("-t", leaf("missing", "NONEXISTENT:", "99.0"), FAIL, None),
    "reference-extraction-failure": Case("-r", leaf("missing", "NONEXISTENT:", "99.0"), FAIL, None),
    "reference-overflow": Case("-r", leaf("overflow", "Overflow:", "1.5"), FAIL, None),
    "reference-missing-directory": Case("-r", "file_count: {directory: missing_dir, count_files: 3}", FAIL, None),
    # file_is_present is never updated
    "tolerance-file-is-present": Case(
        "-t", f"{ENERGY}\n{MISSING_FILE}", FAIL, {"energy": {"tol": TOL}, "missing": {"tol": ABSENT}}
    ),
    "reference-file-is-present": Case(
        "-r",
        f"{ENERGY}\n{MISSING_FILE}",
        FAIL,
        {"energy": {"value": -42.505}, "missing": {"file_is_present": "missing_file.txt"}},
    ),
    # Protected matches are never updated, also when they inherit protected from a group
    "tolerance-protected": Case("-t", ENERGY_PROTECTED, FAIL, None),
    "reference-protected": Case("-r", ENERGY_PROTECTED, FAIL, None),
    "reference-all-protected": Case("-R", ENERGY_PROTECTED, FAIL, None),
    "tolerance-protected-group": Case("-t", f"results:\n  protected: true\n  {ENERGY}", FAIL, None),
    "reference-protected-group": Case("-r", f"results:\n  protected: true\n  {ENERGY}", FAIL, None),
    "reference-not-protected": Case(
        "-r", leaf("energy", "Energy:", "-42.5000", protected="false"), FAIL, {"energy": {"value": -42.505}}
    ),
    "reference-protected-and-not": Case(
        "-r", f"{ENERGY_PROTECTED}\n{FORCE_FAILING}", FAIL, {"energy": {"value": -42.5}, "force": {"value": 3.0}}
    ),
    "reference-protected-group-sibling": Case(
        "-r",
        f"protected_results:\n  protected: true\n  {ENERGY}\nresults:\n  {FORCE_FAILING}",
        FAIL,
        {"protected_results/energy": {"value": -42.5}, "results/force": {"value": 3.0}},
    ),
    # Broadcast matches are updated element by element
    "tolerance-broadcast": Case(
        "-t",
        "values: {match: [energy, force], file: results.txt, grep: ['Energy:', 'Force:'], field: 2, "
        "value: [-42.5000, 3.0000]}",
        FAIL,
        {"values": {"tol": [TOL, 0]}},
    ),
    "reference-broadcast": Case(
        "-r",
        "values: {match: [energy, force], file: results.txt, grep: ['Energy:', 'Force:'], field: 2, "
        "value: [-42.5000, 3.0000]}",
        FAIL,
        {"values": {"value": [-42.505, 3.0]}},
    ),
}


class TestUpdate:
    @pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
    def test_update(self, ws, case):
        ws.mock(OUTPUT)
        ws.matches(case.matches)
        original = ws.test_file.read_text()

        assert ws.update(case.mode).rc == case.rc

        if case.expected is None:
            assert ws.test_file.read_text() == original
            return
        matches = ws.load_matches()
        for path, params in case.expected.items():
            match = lookup(matches, path)
            for key, value in params.items():
                if value is ABSENT:
                    assert key not in match
                else:
                    assert match[key] == value, f"{path}.{key}"

    @pytest.mark.parametrize(
        "case",
        [
            CASES[name]
            for name in ["tolerance-set", "tolerance-not-below-output-precision", "reference", "reference-all"]
        ]
        + [CASES["tolerance-broadcast"], CASES["reference-broadcast"]],
        ids=[
            "tolerance",
            "tolerance-precision",
            "reference",
            "reference-all",
            "tolerance-broadcast",
            "reference-broadcast",
        ],
    )
    def test_updated_test_passes(self, ws, case):
        ws.mock(OUTPUT)
        ws.matches(case.matches)
        ws.update(case.mode)
        assert ws.run().rc == OK

    @pytest.mark.parametrize("mode", ["-t", "-r", "-R"])
    def test_failed_execution_not_updated(self, ws, mode):
        ws.mock({}, exit_code=1)
        ws.matches(ENERGY)
        original = ws.test_file.read_text()
        assert ws.update(mode).rc == FAIL
        assert ws.test_file.read_text() == original

    def test_non_numeric_value_is_reported(self, ws):
        ws.mock(OUTPUT)
        ws.matches(leaf("overflow", "Overflow:", "1.5"))
        result = ws.update("-r")
        assert "Not replacing numeric reference 1.5 with non-numeric value '***'" in result.log


class TestUpdatedFile:
    """The updated test file keeps the formatting of the original."""

    MATCH = """\
        energy:
          file: results.txt
          grep: "Energy:"     # comment
          field: 2
          value: -42.5000
        """

    @pytest.mark.parametrize(("mode", "changed"), [("-r", "value: -42.5050"), ("-t", "tol: ")])
    def test_formatting_kept(self, ws, mode, changed):
        ws.mock(OUTPUT)
        ws.matches(self.MATCH)
        ws.update(mode)

        updated = ws.test_file.read_text()
        assert changed in updated
        for line in ["file: results.txt", 'grep: "Energy:"     # comment', "field: 2"]:
            assert line in updated
        if mode == "-t":
            assert "value: -42.5000" in updated

    def test_scientific_notation_kept(self, ws):
        ws.mock(OUTPUT)
        ws.matches(leaf("wavefunction", "Wavefunction:", "1.25568282E-01", tol="3.3e-09"))
        assert ws.update("-r").rc == FAIL
        assert "value: 1.25568286E-01" in ws.test_file.read_text()
        assert ws.run().rc == OK

    def test_output_to_another_file(self, ws):
        ws.mock(OUTPUT)
        ws.matches(ENERGY)
        original = ws.test_file.read_text()
        updated = ws.root / "updated.yaml"

        ws.update("-r", "--output", str(updated))

        assert ws.test_file.read_text() == original
        assert ws.load_matches(updated)["energy"]["value"] == -42.505
        assert ws.run(test_file=updated).rc == OK


class TestUpdateOptions:
    def test_report_and_preserve(self, ws):
        """pseudotest-update writes a report and keeps the working directory, as pseudotest does."""
        ws.mock(OUTPUT)
        ws.matches(ENERGY)
        result = ws.update("-r", "--report", str(ws.report), "--preserve")

        assert "Updated reference values in" in result.out
        energy = ws.load_report()["Inputs"]["input.txt"]["Matches"]["energy"]
        assert (energy["value"], energy["reference"], energy["status"]) == (-42.505, -42.5, "fail")
        assert [path.name for path in ws.work_root.iterdir()][0].startswith("pseudotest_")

    @pytest.mark.skipif(not Path("/dev/full").exists(), reason="Only on Linux")
    def test_report_that_cannot_be_written(self, ws):
        """The test file is updated first, so that the result of the run is not lost, e.g. if the disk is full."""
        ws.mock(OUTPUT)
        ws.matches(ENERGY)
        result = ws.update("-r", "--report", "/dev/full")
        assert result.rc == ExitCode.RUNTIME
        assert "Cannot write" in result.log
        assert ws.load_matches()["energy"]["value"] == -42.505

    def test_output_written_without_changes(self, ws):
        ws.mock(OUTPUT)
        ws.matches(ENERGY_PASSING)
        updated = ws.root / "updated.yaml"
        assert ws.update("-r", "-o", str(updated)).rc == OK
        assert updated.read_text().rstrip() == ws.test_file.read_text().rstrip()


@pytest.mark.parametrize("mode", ["-r", "-R"])
@pytest.mark.parametrize("first", ["1.0", "2.0"], ids=["first-passes", "first-fails"])
def test_matches_shared_by_inputs(ws, mode, first):
    """A reference cannot have the values of two inputs: the first one is kept, with a warning."""
    ws.executable("#!/bin/sh\ncat $1 > out\n")
    ws.input("a", f"E {first}\n")
    ws.input("b", "E 3.0\n")
    ws.config(
        "Name: Test\nExecutable: mock.py\nMatches:\n  energy: {file: out, line: 1, field: 2, value: 1.0}\n"
        "Inputs:\n  a:\n  b:\n"
    )
    result = ws.update(mode)
    assert "The matches sharing the reference of 'energy' give different values" in result.log
    assert ws.load_config()["Matches"]["energy"]["value"] == float(first)


def test_tolerance_shared_by_inputs(ws):
    """The tolerance suits all the inputs, in whatever order they are."""
    ws.executable("#!/bin/sh\ncat $1 > out\n")
    for name, value in [("a", "1.1"), ("b", "1.0"), ("c", "1")]:
        ws.input(name, f"E {value}\n")
    for order in ("abc", "cba"):
        inputs = "".join(f"  {name}:\n" for name in order)
        ws.config(
            "Name: Test\nExecutable: mock.py\n"
            "Matches:\n  energy: {file: out, line: 1, field: 2, value: 1.0, tol: 0.01}\n"
            f"Inputs:\n{inputs}"
        )
        ws.update("-t")
        assert ws.load_config()["Matches"]["energy"]["tol"] == 1.0
        assert ws.run().rc == OK


def test_lists_shared_by_matches(ws):
    """Updating a match does not change the others that use the same anchor."""
    ws.mock(files={"out": "E 1.0 2.0\n"})
    ws.config(
        """\
        x-tol: &tol [0.1, 0.1]
        Name: Test
        Executable: mock.py
        Inputs:
          input.txt:
            Matches:
              first: {file: out, line: 1, field: [2, 3], value: [1.0, 3.0], tol: *tol}
              second: {file: out, line: 1, field: [2, 3], value: [1.5, 2.0], tol: *tol}
              third: {file: out, line: 1, field: [2, 3], value: [1.0, 2.0], tol: *tol}
        """
    )
    ws.update("-t")
    text = ws.test_file.read_text()
    assert "x-tol: &tol [0.1, 0.1]" in text
    assert "value: [1.0, 3.0], tol: [0.1, 1.1]}" in text
    assert "value: [1.5, 2.0], tol: [0.55, 0.1]}" in text
    assert "value: [1.0, 2.0], tol: *tol}" in text


def test_fortran_reference_stays_a_number(ws):
    ws.mock(files={"out": "E 1.7\n"})
    ws.matches("energy: {file: out, line: 1, field: 2, value: 1.5D+00, tol: 0.1}")
    ws.update("-r")
    assert "value: 1.7, tol: 0.1}" in ws.test_file.read_text()


def test_tolerance_of_a_number_in_quotes(ws):
    ws.mock(files={"out": "E 1.50001\n"})
    ws.matches("group: {tol: 0.001, energy: {file: out, line: 1, field: 2, value: '1.5'}}")
    result = ws.update("-t")
    assert "remove its quotes to compare numbers" in result.out
    assert "Not updating the tolerance of 'energy', whose reference is in quotes" in result.log


@pytest.mark.parametrize(
    ("match", "tol"),
    [
        # The only other number of lines that is accepted is the one that was found
        ("file: out, grep: E, count: 14", "tol: 11}"),
        ("file: out, line: 1, field: 2, value: 1", "tol: 0.55}"),
        ("file: out, line: 1, field: 2, value: 0.5", "tol: 1.1}"),
        # A zero in scientific notation is exact too, but the next run can give another number
        ("file: zero, line: 1, field: 1, value: 1", "tol: 1.1}"),
    ],
)
def test_tolerance_of_an_integer(ws, match, tol):
    """Integers are exact, so only their difference matters."""
    ws.mock(files={"out": "E 1.5\nE\nE\n", "zero": "0.00E+00\n"})
    ws.matches(f"n_lines: {{{match}}}")
    ws.update("-t")
    assert tol in ws.test_file.read_text()
    assert ws.run().rc == ExitCode.OK


@pytest.mark.parametrize(("tol", "value"), [("0.06", "1.15"), ("0.1", "1.2"), ("0.2", "1.2")])
def test_reference_keeps_half_of_the_tolerance(ws, tol, value):
    """Rounding to the digits of the old reference could leave nothing for the differences of the next runs."""
    ws.mock(files={"out": "1.15\n"})
    ws.matches(f"m: {{file: out, line: 1, field: 1, value: 3.0, tol: {tol}}}")
    ws.update("-r")
    assert f"value: {value}," in ws.test_file.read_text()


@pytest.mark.parametrize(("value", "tol"), [("1.23", 0.01), ("1.2", 0.033)])
def test_tolerance_of_a_match_with_a_relative_one(ws, value, tol):
    """The absolute tolerance replaces a relative one that is too small, even when the values are equal."""
    ws.mock(files=OUTPUT)
    ws.matches(leaf("short", "Short:", value, rtol="1.0e-4"))
    assert ws.update("-t").rc == FAIL
    assert ws.load_matches()["short"]["tol"] == tol
    assert ws.run().rc == OK


@pytest.mark.parametrize(
    ("printed", "value", "rtol", "updated"), [("0.0123", "1000.0", 0.05, 0.0123), ("1.234", "100.0", 0.01, 1.234)]
)
def test_reference_with_a_relative_tolerance(ws, printed, value, rtol, updated):
    """The tolerance is relative to the new reference, and not to the one it replaces."""
    ws.mock(files={"out": f"E {printed}\n"})
    ws.matches(f"energy: {{file: out, line: 1, field: 2, value: {value}, rtol: {rtol}}}")
    ws.update("-r")
    assert ws.load_matches()["energy"]["value"] == updated
    assert ws.run().rc == OK


class TestSharedReference:
    """The elements of a broadcast match can share a reference, until they have different values."""

    @pytest.mark.parametrize(
        ("files", "value", "updated"),
        [
            ("[a, b]", "2.0", "[3.0, 4.0]"),
            ("[c, b]", "2.0", "[2.0, 4.0]"),
            ("[a, a]", "2.0", "3.0"),
            ("[a, b]", "&v 2.0", "[3.0, 4.0]"),
        ],
    )
    def test_update(self, ws, files, value, updated):
        ws.mock(files={"a": "E 3.0\n", "b": "E 4.0\n", "c": "E 2.0\n"})
        ws.matches(f"e: {{file: {files}, line: 1, field: 2, value: {value}}}")
        ws.update("-r")
        assert f"value: {updated}}}" in ws.test_file.read_text()
        assert ws.run().rc == OK

    def test_anchor(self, ws):
        """The other user of the anchor keeps its reference."""
        ws.mock(files={"b": "E 4.0\n", "c": "E 2.0\n"})
        ws.matches(
            """\
            e: {file: [c, b], line: 1, field: 2, value: &v 2.0}
            f: {file: c, line: 1, field: 2, value: *v}
            """
        )
        ws.update("-r")
        matches = ws.load_matches()
        assert (matches["e"]["value"], matches["f"]["value"]) == ([2.0, 4.0], 2.0)
        assert ws.run().rc == OK


class TestSharedParameters:
    """A list must not change the other matches using the same mapping, nor make the file invalid."""

    FILES = {"a": "E 1.0\n", "b": "E 2.0\n", "c": "E 3.0\n", "d": "E 1.0\n"}
    MERGED = """\
        m1: &m {file: [a, b], line: 1, field: 2, value: 1.0}
        m2: {<<: *m, file: FILE}
        """
    ALIASED = """\
        g1: {file: [a, b], m: &m {line: 1, field: 2, value: 1.0}}
        g2: {file: FILE, m: *m}
        """
    GROUP = """\
        m1: &m {file: [a, b], line: 1, field: 2, value: 1.0}
        g2: {<<: *m, file: FILE, x: {protected: false}}
        """

    @pytest.mark.parametrize("matches", [MERGED, ALIASED, GROUP], ids=["merged", "aliased", "group"])
    @pytest.mark.parametrize("file", ["a", "[a, d, a]"])
    def test_other_number_of_elements(self, ws, matches, file):
        ws.mock(files=self.FILES)
        ws.matches(matches.replace("FILE", file))
        text = ws.test_file.read_text()
        for mode in ("-r", "-R"):
            result = ws.update(mode)
            assert "a list would change another match sharing its parameters" in result.log
            assert "value: [" not in ws.test_file.read_text()
            if mode == "-r":
                assert ws.test_file.read_text().rstrip() == text.rstrip()
        assert "Failed matches    :     1" in ws.run().out

        ws.update("-t")
        assert "tol: 1.1}" in ws.test_file.read_text()
        assert ws.run().rc == OK

    @pytest.mark.parametrize("matches", [MERGED, ALIASED], ids=["merged", "aliased"])
    def test_same_number_of_elements(self, ws, matches):
        ws.mock(files=self.FILES)
        ws.matches(matches.replace("FILE", "[d, b]"))
        ws.update("-r")
        assert "value: [1.0, 2.0]" in ws.test_file.read_text()
        assert ws.run().rc == OK

    def test_other_match_with_its_own_reference(self, ws):
        ws.mock(files=self.FILES)
        ws.matches("m1: &m {file: [a, b], line: 1, field: 2, value: 1.0}\nm2: {<<: *m, file: c, value: 3.0}")
        ws.update("-r")
        assert "value: [1.0, 2.0]" in ws.test_file.read_text()
        assert ws.run().rc == OK

    def test_same_values(self, ws):
        """A single value suits all the elements."""
        ws.mock(files=self.FILES)
        ws.matches(self.ALIASED.replace("[a, b]", "[a, d]").replace("FILE", "a").replace("1.0", "5.0"))
        ws.update("-r")
        assert "value: 1.0}" in ws.test_file.read_text()
        assert ws.run().rc == OK


@pytest.mark.parametrize(
    ("value", "printed", "tol"),
    [("0.0", "4.9E-324", None), ("-1.7E+308", "1.7E+308", None), ("0.0", "1.0E-300", 1.1e-300)],
)
def test_extreme_differences(ws, value, printed, tol):
    """The other matches are updated even if the tolerance is not a number."""
    ws.mock(files={"out": f"{printed} 2.5\n"})
    ws.matches(
        f"""\
        a: {{file: out, line: 1, field: 1, value: {value}}}
        b: {{file: out, line: 1, field: 2, value: 1.5}}
        """
    )
    result = ws.update("-t")
    assert result.rc == ExitCode.TEST_FAILURE
    matches = ws.load_matches()
    assert matches["b"]["tol"] == 1.1
    if tol:
        assert matches["a"]["tol"] == tol


class TestSafeWriting:
    def test_interrupted_write_keeps_the_file(self, ws, monkeypatch):
        ws.mock(OUTPUT)
        ws.matches(ENERGY)
        text = ws.test_file.read_text()

        def fail(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("os.fdopen", fail)
        result = ws.update("-r")
        assert result.rc == ExitCode.RUNTIME
        assert "No space left on device" in result.log
        assert ws.test_file.read_text() == text
        assert [path.name for path in ws.root.iterdir() if path.name.startswith(".")] == []

    def test_links_and_permissions_are_kept(self, ws):
        ws.mock(OUTPUT)
        ws.matches(ENERGY)
        real = ws.test_file.rename(ws.root / "real.yaml")
        real.chmod(0o640)
        ws.test_file.symlink_to(real)
        ws.update("-r")
        assert ws.test_file.is_symlink()
        assert real.stat().st_mode & 0o777 == 0o640
        assert ws.load_matches()["energy"]["value"] == -42.505

    def test_hard_links_are_kept(self, ws):
        ws.mock(OUTPUT)
        ws.matches(ENERGY)
        other = ws.root / "other.yaml"
        other.hardlink_to(ws.test_file)
        ws.update("-r")
        assert "-42.505" in other.read_text()

    @pytest.mark.parametrize(
        ("option", "path", "problem"),
        [
            ("--report", "missing/file", "No such file or directory"),
            ("-o", "bin", "Is a directory"),
        ],
    )
    def test_paths_are_checked_first(self, ws, option, path, problem):
        ws.executable(f"#!/bin/sh\ntouch {ws.root}/ran\n")
        ws.matches(ENERGY)
        result = ws.update("-r", option, str(ws.root / path))
        assert result.rc == ExitCode.RUNTIME
        assert f"Cannot write {ws.root / path}: {problem}" in result.log
        assert not (ws.root / "ran").exists()
