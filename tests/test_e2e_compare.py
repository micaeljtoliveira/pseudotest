"""End-to-end tests of ``pseudotest-compare``: files, executions, masks and report of two builds."""

import hashlib

import pytest

from pseudotest import compare_main
from pseudotest.exceptions import ExitCode

OK = ExitCode.OK
FAIL = ExitCode.TEST_FAILURE
USAGE = ExitCode.USAGE

HEADER = "# solver 1.0 on 2026-01-01\nEnergy: -42.5\n"
MASK = r"""
- file: "*.dat"
  line: 1
  mask: '^# solver (\S+) on (\S+)$'
"""


@pytest.fixture
def builds(ws):
    """Write the executables of both builds, each given by the arguments of ``ws.mock``."""
    (ws.root / "new").mkdir()
    ws.config("Name: Test\nExecutable: mock.py\nInputs:\n  input.txt:\n")

    def write(baseline, candidate):
        ws.mock(**baseline)
        ws.mock(**candidate, name="../new/mock.py")

    return write


def compare_files(ws, builds, baseline, candidate, *args):
    """Compare two builds writing the given files."""
    builds({"files": baseline}, {"files": candidate})
    return ws.compare(*args)


class TestFiles:
    def test_identical(self, ws, builds):
        files = {"a.dat": HEADER, "sub/b.dat": "1\n", "binary": "\0\1"}
        result = compare_files(ws, builds, files, files)
        assert result.rc == OK
        assert "[ OK ]" in result.out
        assert "Different inputs   :     0" in result.out
        assert list(ws.work_root.iterdir()) == []

    @pytest.mark.parametrize(
        ("baseline", "candidate", "expected"),
        [
            ("a\nE 1.0\nc\n", "a\nE 1.1\nd\n", ["f:2: first of 2 different lines", "'E 1.0'", "'E 1.1'"]),
            ("a\n", "a \n", ["f:1: first of 1 different lines", "'a '"]),
            ("a\n", "a\r\n", ["f:1: first of 1 different lines", r"'a\r'"]),
            ("a\n", "a", ["f:2: first of 1 different lines", "baseline  : ''", "candidate : (no such line)"]),
            ("a", "a\nb", ["f:2: first of 1 different lines", "baseline  : (no such line)", "'b'"]),
            ("\0ab", "\0cbd", ["f: binary files differ from byte 2 (2 bytes differ)"]),
            ("x" * 500, "y" * 500, ["x" * 159 + "..."]),
        ],
        ids=["digit", "trailing-space", "carriage-return", "last-newline", "added-line", "binary", "long-line"],
    )
    def test_changed_content(self, ws, builds, baseline, candidate, expected):
        result = compare_files(ws, builds, {"f": baseline}, {"f": candidate})
        assert result.rc == FAIL
        assert "[FAIL]" in result.out
        for text in expected:
            assert text in result.out

    def test_file_of_one_build(self, ws, builds):
        result = compare_files(ws, builds, {"a": "", "sub/old": ""}, {"a": "", "sub/new": ""})
        assert result.rc == FAIL
        assert "sub/old: only in baseline" in result.out
        assert "sub/new: only in candidate" in result.out

    def test_streams_are_ignored_at_the_top_only(self, ws, builds):
        builds({"files": {}, "stdout": "a", "stderr": "a"}, {"files": {}, "stdout": "b", "stderr": "b"})
        assert ws.compare().rc == OK
        assert compare_files(ws, builds, {"sub/stdout": "a"}, {"sub/stdout": "b"}).rc == FAIL

    def test_same_working_directory(self, ws, builds):
        script = "#!/usr/bin/env python3\nimport os\nopen('cwd', 'w').write(os.getcwd())\n"
        ws.executable(script)
        ws.executable(script, "../new/mock.py")
        assert ws.compare().rc == OK

    def test_difference_reported_once(self, ws, builds):
        """Inputs share a working directory, and only the input that makes a difference fails."""
        script = """\
            #!/usr/bin/env python3
            import sys
            with open(sys.argv[1]) as f, open("log", "a") as log:
                text = f.read()
                if text != "nothing":
                    log.write(text.replace("BUILD", "{}"))
            """
        ws.executable(script.format("old"))
        ws.executable(script.format("new"), "../new/mock.py")
        ws.input("1", "same\n")
        ws.input("2", "BUILD\n")
        ws.input("3", "nothing")
        ws.config("Name: Test\nExecutable: mock.py\nInputs:\n  '1':\n  '2':\n  '3':\n")
        assert ws.compare("-r", str(ws.report)).rc == FAIL
        inputs = ws.load_report()["Inputs"]
        assert [inputs[name]["status"] for name in "123"] == ["pass", "fail", "pass"]
        assert inputs["2"]["Differences"]["log"]["line"] == 2
        assert list(inputs["3"]["Outputs"]) == []


class TestExecutions:
    def config(self, ws, expected_failure):
        ws.config(
            "Name: Test\nExecutable: mock.py\nInputs:\n"
            f"  input.txt:\n    ExpectedFailure: {expected_failure}\n  other.txt:\n    ExpectedFailure: true\n"
        )
        ws.input("other.txt")

    def test_different_exit_codes(self, ws, builds):
        builds({"exit_code": 1}, {"exit_code": 2})
        result = ws.compare()
        assert result.rc == FAIL
        assert "Execution: baseline exit code 1, candidate exit code 2" in result.out

    def test_expected_failure(self, ws, builds):
        self.config(ws, "true")
        builds({"exit_code": 1}, {"exit_code": 1})
        result = ws.compare()
        assert result.rc == OK
        assert "Unexpected outcomes:     0" in result.out

    def test_unexpected_success(self, ws, builds):
        self.config(ws, "false")
        builds({}, {})
        result = ws.compare()
        assert result.rc == OK
        assert "Warning: unexpectedly succeeded with both builds" in result.out
        assert "Unexpected outcomes:     1" in result.out

    def test_no_successful_run(self, ws, builds):
        """Two builds that cannot run write the same files, which shows nothing."""
        builds({"exit_code": 1}, {"exit_code": 1})
        result = ws.compare()
        assert result.rc == FAIL
        assert "Warning: unexpectedly failed (exit code 1) with both builds" in result.out
        assert "No input ran successfully with the baseline" in result.out

    def test_timeout_of_both_builds(self, ws, builds):
        builds({"sleep": 30}, {"sleep": 30})
        result = ws.compare("-t", "1")
        assert result.rc == FAIL
        assert "Execution: baseline did not complete, candidate did not complete" in result.out

    def test_disabled(self, ws, builds):
        ws.config("Name: Test\nEnabled: false\n")
        result = ws.compare("--report", str(ws.report))
        assert result.rc == OK
        assert "Test disabled" in result.out
        assert ws.load_report() == {"Name": "Test", "Enabled": False, "status": "pass", "Inputs": {}}

    def test_preserve(self, ws, builds):
        builds({"files": {"f": "old"}}, {"files": {"f": "new"}})
        ws.compare("-p")
        (work_dir,) = ws.work_root.iterdir()
        assert (work_dir / "baseline" / "f").read_text() == "old"
        assert (work_dir / "candidate" / "f").read_text() == "new"

    def test_missing_executable(self, ws, builds):
        ws.mock()
        result = ws.compare()
        assert result.rc == USAGE
        assert "Executable 'mock.py' not available" in result.log
        assert list(ws.work_root.iterdir()) == []


class TestMasks:
    def compare(self, ws, builds, baseline, candidate, masks=MASK):
        path = ws.config(masks, "masks.yaml")
        return compare_files(ws, builds, baseline, candidate, "--masks", str(path), "--report", str(ws.report))

    def test_masked_text(self, ws, builds):
        new = HEADER.replace("1.0", "2.0-beta").replace("2026-01-01", "2026-12-31")
        result = self.compare(ws, builds, {"sub/a.dat": HEADER}, {"sub/a.dat": new})
        assert result.rc == OK
        masked = "# solver \0 on \0\nEnergy: -42.5\n"
        digest = hashlib.sha256(masked.encode()).hexdigest()
        assert ws.load_report()["Inputs"]["input.txt"]["Outputs"] == {"sub/a.dat": digest}

    @pytest.mark.parametrize(
        ("name", "old", "new", "line"),
        [
            ("a.dat", HEADER, HEADER.replace("solver", "other"), 1),
            ("a.dat", HEADER, HEADER.replace("42.5", "42.6"), 2),
            ("a.txt", HEADER, HEADER.replace("1.0", "2.0"), 1),
            ("a.dat", "\n" + HEADER, "\n" + HEADER.replace("1.0", "2.0"), 2),
        ],
        ids=["rest-of-the-line", "other-line", "other-file", "header-on-another-line"],
    )
    def test_text_that_is_not_masked(self, ws, builds, name, old, new, line):
        result = self.compare(ws, builds, {name: old}, {name: new})
        assert result.rc == FAIL
        assert f"{name}:{line}: first of 1 different lines" in result.out

    def test_difference_shown_as_written(self, ws, builds):
        new = HEADER.replace("1.0", "2.0").replace("on", "at")
        result = self.compare(ws, builds, {"a.dat": HEADER}, {"a.dat": new})
        assert "candidate : '# solver 2.0 at 2026-01-01'" in result.out

    def test_every_line_and_optional_or_nested_groups(self, ws, builds):
        masks = r"""
        - {file: f, mask: 'time (\d+)( ms)?'}
        - {file: f, mask: 'id ((\d)\d*)'}
        """
        old, new = "time 1 ms\ntime 2\nid 12\n", "time 3 ms\ntime 456\nid 7\n"
        assert self.compare(ws, builds, {"f": old}, {"f": new}, masks).rc == OK

    def test_line_beyond_the_end(self, ws, builds):
        masks = "- {file: f, line: 9, mask: '(a)'}"
        assert self.compare(ws, builds, {"f": "a"}, {"f": "b"}, masks).rc == FAIL

    @pytest.mark.parametrize(
        ("masks", "message"),
        [
            ("a: [", "Failed to load masks file"),
            ("file: f", "must contain a list of masks"),
            ("- f", "must be a mapping"),
            ("- {file: f, mask: (a), lines: 1}", "Unknown parameter 'lines'"),
            ("- {file: f}", "needs a 'mask'"),
            ("- {file: 1, mask: (a)}", "needs a 'file'"),
            ("- {file: f, mask: (a), line: 0}", "must be a positive integer"),
            ("- {file: f, mask: (a), line: true}", "must be a positive integer"),
            ("- {file: f, mask: '(a'}", "not a valid regular expression"),
            ("- {file: f, mask: a}", "has no group"),
        ],
    )
    def test_invalid_masks(self, ws, builds, masks, message):
        result = self.compare(ws, builds, {}, {}, masks)
        assert result.rc == USAGE
        assert message in result.log

    def test_missing_masks_file(self, ws, builds):
        result = ws.compare("--masks", "missing.yaml")
        assert result.rc == USAGE
        assert "Masks file not found: missing.yaml" in result.log


def test_report(ws, builds):
    builds({"files": {"b": "\0a", "t": "x\ny", "old": ""}}, {"files": {"b": "\0b", "t": "x"}, "exit_code": 3})
    assert ws.compare("--report", str(ws.report)).rc == FAIL
    report = ws.load_report()
    assert report["status"] == "fail"
    result = report["Inputs"]["input.txt"]
    assert list(result["Outputs"]) == ["b", "old", "t"]
    del result["Outputs"]
    assert result == {
        "ExpectedFailure": False,
        "Exit codes": {"baseline": 0, "candidate": 3},
        "status": "fail",
        "Differences": {
            "b": {"kind": "binary", "byte": 2, "count": 1},
            "old": {"kind": "only in baseline"},
            "t": {"kind": "text", "line": 2, "count": 1, "baseline": "y", "candidate": None},
        },
    }


@pytest.mark.parametrize("missing", ["--baseline", "--candidate"])
def test_both_builds_are_required(ws, missing):
    given = {"--baseline": "--candidate", "--candidate": "--baseline"}[missing]
    with pytest.raises(SystemExit) as exit_info:
        ws._call(compare_main, ["test.yaml", given, "bin"])
    assert exit_info.value.code == USAGE
