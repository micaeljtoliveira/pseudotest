"""End-to-end tests of ``pseudotest-compare``: files, executions, masks and report of two builds."""

import hashlib
import sys
import time

import pytest

from pseudotest import build_comparator, compare_main
from pseudotest.build_comparator import compare_contents
from pseudotest.exceptions import ExitCode
from pseudotest.masks import hide_numbers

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
        files = {"f": ""}
        builds({"files": files, "stdout": "a", "stderr": "a"}, {"files": files, "stdout": "b", "stderr": "b"})
        assert ws.compare().rc == OK
        assert compare_files(ws, builds, {"sub/stdout": "a"}, {"sub/stdout": "b"}).rc == FAIL

    def test_same_working_directory(self, ws, builds):
        script = "#!/usr/bin/env python3\nimport os\nopen('cwd', 'w').write(os.getcwd())\n"
        ws.executable(script)
        ws.executable(script, "../new/mock.py")
        assert ws.compare().rc == OK

    @pytest.mark.parametrize("candidate", ["new", "old"])
    def test_input_rewritten_in_place(self, ws, builds, candidate):
        """The copy of the input is an output when the program changes it, and is not seen by the next inputs."""
        ws.config("Name: Test\nExecutable: mock.py\nInputMethod: rename\nRenameTo: geo\nInputs:\n  input.txt:\n  b:\n")
        ws.input("b")
        result = compare_files(ws, builds, {"geo": "old"}, {"geo": candidate}, "-r", str(ws.report))
        assert result.rc == (OK if candidate == "old" else FAIL)
        # Both inputs make the same difference, and both are reported
        assert result.out.count("geo:1: first of 1") == (0 if candidate == "old" else 2)
        assert list(ws.load_report()["Inputs"]["b"]["Outputs"]) == ["geo"]

    def test_unchanged_input_is_not_an_output(self, ws, builds):
        compare_files(ws, builds, {"f": ""}, {"f": ""}, "-r", str(ws.report))
        assert list(ws.load_report()["Inputs"]["input.txt"]["Outputs"]) == ["f"]

    @pytest.mark.parametrize(
        ("candidate", "rc"), [("os.getcwd() + '/a'", OK), ("os.getcwd() + '/b'", FAIL), (None, FAIL)]
    )
    def test_symbolic_link(self, ws, builds, candidate, rc):
        script = "#!/usr/bin/env python3\nimport os\n"
        ws.executable(script + "os.symlink(os.getcwd() + '/a', 'latest')\n")
        ws.executable(script + (f"os.symlink({candidate}, 'latest')\n" if candidate else ""), "../new/mock.py")
        assert ws.compare().rc == rc

    def test_large_binary_files(self, ws, builds):
        """Differences are counted across the chunks in which the files are compared."""
        size = 65536
        script = "#!/usr/bin/env python3\nopen('f', 'wb').write({})\n"
        ws.executable(script.format(f"bytes({3 * size})"))
        ws.executable(script.format(f"bytes({size + 4}) + b'x' + bytes({2 * size - 5}) + b'yz'"), "../new/mock.py")
        assert f"differ from byte {size + 5} (3 bytes differ)" in ws.compare().out

    @pytest.mark.skipif(sys.platform == "darwin", reason="macOS only accepts names in UTF-8")
    def test_names_and_lines_that_are_not_utf8(self, ws, builds):
        script = "#!/usr/bin/env python3\nopen(b'\\xff', 'wb').write({})\n"
        ws.executable(script.format(r"b'\xe9'"))
        ws.executable(script.format(r"b'\xe8'"), "../new/mock.py")
        result = ws.compare("-r", str(ws.report))
        assert result.rc == FAIL
        assert r"\xff:1: first of 1 different lines" in result.out
        report = ws.load_report()["Inputs"]["input.txt"]
        assert report["Differences"][r"\xff"]["baseline"] == r"\xe9"
        assert list(report["Outputs"]) == [r"\xff"]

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

    def test_nothing_compared(self, ws, builds):
        """The outputs of a program that only writes to stdout are not compared, so they can be different."""
        ws.config("Name: Test\nExecutable: mock.py\nExtraFiles: [test.yaml]\nInputs:\n  input.txt:\n")
        builds({"files": {}, "stdout": "a"}, {"files": {}, "stdout": "b"})
        result = ws.compare("-r", str(ws.report))
        assert result.rc == FAIL
        assert "No input wrote anything that is compared" in result.out
        # Extra files are only outputs if the program changes them
        assert ws.load_report()["Inputs"]["input.txt"]["Outputs"] == {}

    def test_extra_file_of_a_previous_input_is_not_an_output(self, ws, builds):
        ws.input("b.txt")
        ws.config("Name: Test\nExecutable: mock.py\nInputs:\n  input.txt: {ExtraFiles: [test.yaml]}\n  b.txt:\n")
        builds({"files": {}, "stdout": "a"}, {"files": {}, "stdout": "b"})
        result = ws.compare("-r", str(ws.report))
        assert result.rc == FAIL
        assert ws.load_report()["Inputs"]["b.txt"]["Outputs"] == {}

    @pytest.mark.parametrize(("candidate", "rc"), [("a", OK), ("b", FAIL)])
    def test_streams(self, ws, builds, candidate, rc):
        ws.matches("")
        builds({"files": {}, "stdout": "a"}, {"files": {}, "stdout": candidate})
        result = ws.compare("--streams", "-r", str(ws.report))
        assert result.rc == rc
        assert ("stdout:1: first of 1 different lines" in result.out) == (rc == FAIL)
        assert list(ws.load_report()["Inputs"]["input.txt"]["Outputs"]) == ["stdout"]

    def test_streams_of_each_input(self, ws, builds):
        """The streams of an input are its own, even if they are the same as those of the previous input."""
        ws.input("b.txt")
        ws.config("Name: Test\nExecutable: mock.py\nInputs:\n  input.txt:\n  b.txt:\n")
        builds({"files": {}, "stdout": "a"}, {"files": {}, "stdout": "b"})
        result = ws.compare("-s")
        assert "Different inputs   :     2" in result.out

    def test_empty_streams(self, ws, builds):
        ws.matches("")
        builds({"files": {}}, {"files": {}})
        result = ws.compare("-s")
        assert result.rc == FAIL
        assert "No input wrote anything that is compared" in result.out

    def test_selected_inputs(self, ws, builds):
        for name in ("a.in", "b.in", "c.in"):
            ws.input(name)
        ws.config("Name: Test\nExecutable: mock.py\nInputs:\n  a.in:\n  b.in: {Enabled: false}\n  c.in:\n")
        builds({}, {})
        result = ws.compare("-i", "[ab].in")
        assert result.rc == OK
        assert "b.in: Input disabled" in result.out
        assert "Total inputs       :     1" in result.out

        result = ws.compare("-i", "z*", "-i", "y")
        assert result.rc == USAGE
        assert "No input matches 'z*' or 'y'" in result.log

    def test_expected_exit_code(self, ws, builds):
        ws.config("Name: Test\nExecutable: mock.py\nExpectedFailure: 2\nInputs:\n  input.txt:\n")
        builds({"exit_code": 2}, {"exit_code": 2})
        assert "Warning" not in ws.compare().out
        builds({"exit_code": 3}, {"exit_code": 3})
        assert "Warning: unexpectedly failed (exit code 3) with both builds" in ws.compare().out

    def test_same_directory(self, ws, builds):
        ws.mock()
        (ws.root / "new").rmdir()
        (ws.root / "new").symlink_to(ws.bin)
        result = ws.compare()
        assert result.rc == USAGE
        assert "are the same directory" in result.log

    def test_timeout_of_both_builds(self, ws, builds):
        builds({"sleep": 30}, {"sleep": 30})
        result = ws.compare("-t", "1")
        assert result.rc == FAIL
        assert "input.txt: candidate timed out after 1 s" in result.out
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

    def test_absolute_executable(self, ws, builds):
        """Both builds would be the same program, and pass."""
        path = ws.mock()
        ws.config(f"Name: Test\nExecutable: {path}\nInputs:\n  input.txt:\n")
        result = ws.compare()
        assert result.rc == USAGE
        assert "has an absolute path" in result.log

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

    @pytest.mark.parametrize(
        ("mask", "old", "new", "rc"),
        [
            (r"v(\d+\.\d+(\S*))", "v1.0 x", "v2.0-beta x", OK),
            (r"v(\d+)(\S*)", "v1 x", "v2-beta x", OK),
            (r"time=(\S+)", "time=1.2 time=3.4", "time=1.3 time=3.55", OK),
            (r"time=(\S+)", "time=1.2 a time=3.4", "time=1.3 b time=3.4", FAIL),
            (r"name=(\S*)", "name= x", "name=abc x", OK),
            (r"écoulé: (\S+)", "écoulé: 1", "écoulé: 2", OK),
            (r"on (\S+)", "on à", "on b", OK),
        ],
        ids=["empty-nested", "empty-adjacent", "every-match", "between-matches", "empty-group", "non-ascii", "0xa0"],
    )
    def test_masked_groups(self, ws, builds, mask, old, new, rc):
        assert self.compare(ws, builds, {"f": old}, {"f": new}, f"- {{file: f, mask: '{mask}'}}").rc == rc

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
            ("- {file: f, ignore: false}", "The 'ignore' of mask 1 of"),
            ("- {file: f, ignore: true, mask: (a)}", "cannot be used with 'ignore'"),
            ("- {file: f, tol: 1, line: 1}", "'line' of mask 1 of"),
            ("- {file: f, tol: -1}", "must be a number, 0 or larger"),
            ("- {file: f, tol: }", "must be a number, 0 or larger"),
        ],
    )
    def test_invalid_masks(self, ws, builds, masks, message):
        result = self.compare(ws, builds, {}, {}, masks)
        assert result.rc == USAGE
        assert message in result.log

    def test_ignored_files(self, ws, builds):
        masks = "- {file: 'log/*', ignore: true}"
        files = {"log/a": "a", "b": "b"}
        assert self.compare(ws, builds, files, {"log/c": "\0", "b": "b"}, masks).rc == OK
        assert list(ws.load_report()["Inputs"]["input.txt"]["Outputs"]) == ["b"]
        assert self.compare(ws, builds, files, {"b": "c"}, masks).rc == FAIL
        assert "wrote anything that is compared" in self.compare(ws, builds, {"log/a": "a"}, {}, masks).out

    @pytest.mark.parametrize(
        ("tolerance", "old", "new", "rc"),
        [
            ("tol: 0.1", "E =  9.95 eV", "E = 10.05 eV", OK),
            ("tol: 0.1", "E = 9.95 eV", "E = 10.06 eV", FAIL),
            ("tol: 0.1", "E = 1.0 eV", "E = 1.0 Ry", FAIL),
            ("tol: 0.1", "H2 1", "H3 1", FAIL),
            ("tol: 0.1", "1.0 2.0", "1.0", FAIL),
            ("tol: 0.1", "1.0", "1.0\n1.0", FAIL),
            ("tol: 0.1", "1.0\n1.0", "1.0", FAIL),
            ("tol: 0.1", "1.0", "nan", FAIL),
            ("rtol: 1e-3", "-1.0D+02, 2", "-1.0001e2, 2", OK),
            ("rtol: 1e-3", "1.000-100", "1.002-100", FAIL),
            ("tol: 0.3", "1.0", "1.3", OK),
            ("rtol: 0.03", "10", "10.3", OK),
            ("tol: 1", "10-200", "10-300", FAIL),
            ("tol: 1", "1e9999999999999999999", "2e9999999999999999999", FAIL),
            ("tol: 1, rtol: 1e-3", "10000 1", "10010 2", OK),
            ("tol: 1", "\0 1", "\0 2", FAIL),
        ],
    )
    def test_tolerance(self, ws, builds, tolerance, old, new, rc):
        assert self.compare(ws, builds, {"f": old}, {"f": new}, f"- {{file: f, {tolerance}}}").rc == rc

    def test_lines_that_differ_more_than_the_tolerance(self, ws, builds):
        """Masks apply first, and any of the tolerances is enough."""
        masks = "[{file: f, tol: 0.1}, {file: '*', tol: 0.2}, {file: f, mask: 'on (.*)'}]"
        old, new = "on Monday 1.0\n1.0\n1.0\n", "on Friday\n1.2\n1.3\n"
        out = self.compare(ws, builds, {"f": old}, {"f": new}, masks).out
        assert "f:3: first of 1 different lines" in out

    def test_mask_and_tolerance(self, ws, builds):
        """A masked text is not a number."""
        masks = "[{file: f, mask: 'time (.\\..+)'}, {file: f, tol: 0.1}]"
        assert self.compare(ws, builds, {"f": "time 9.99"}, {"f": "time 10.01"}, masks).rc == FAIL

    def test_long_numbers(self):
        """The time does not depend on the square of their length."""
        start = time.perf_counter()
        hide_numbers("1" * 50_000 + "a")
        assert time.perf_counter() - start < 1

    def test_digest_with_a_tolerance(self, ws, builds):
        """It does not depend on the numbers, so that it is the same for a run with others."""
        masks = "- {file: f, tol: 0.1}"
        self.compare(ws, builds, {"f": "E = 1.0"}, {"f": "E = 1.0"}, masks)
        digest = ws.load_report()["Inputs"]["input.txt"]["Outputs"]["f"]
        assert digest == hashlib.sha256(b"E =\0#").hexdigest()

    def test_missing_masks_file(self, ws, builds):
        result = ws.compare("--masks", "missing.yaml")
        assert result.rc == USAGE
        assert "Masks file not found: missing.yaml" in result.log


@pytest.mark.parametrize("change", ["", "f", "extra", "input.txt"])
def test_outputs_do_not_depend_on_the_candidate(ws, builds, change):
    """The candidate changes, for the second input, a file that the baseline leaves as it is."""
    ws.config("Name: T\nExecutable: mock.py\nExtraFiles: [extra]\nInputs:\n  first:\n  input.txt:\n")
    ws.input("first")
    ws.input("extra")
    script = "#!/usr/bin/env python3\nimport sys\nopen('f', 'w').write('1')\n"
    ws.executable(script)
    ws.executable(
        script + f"if sys.argv[1] == 'input.txt' and {change!r}:\n    open({change!r}, 'w')\n", "../new/mock.py"
    )
    result = ws.compare("--report", str(ws.report))
    assert result.rc == (FAIL if change else OK)
    inputs = ws.load_report()["Inputs"]
    assert [list(result["Outputs"]) for result in inputs.values()] == [["f"], []]
    assert list(inputs["input.txt"]["Differences"]) == ([change] if change else [])


def test_extra_files_are_not_read(ws, builds, monkeypatch):
    """They can be large. The last input writes one again with the same content, which does not make it an output."""
    ws.config("""\
        Name: T
        Executable: mock.py
        Inputs:
          first: {File: input.txt, ExtraFiles: [extra]}
          second: {File: input.txt, ExtraFiles: [extra]}
          third: {File: input.txt}
          last: {File: input.txt, Arguments: [write]}
    """)
    ws.input("extra", "content")
    builds({}, {})
    script = "#!/usr/bin/env python3\nimport sys\nopen('f', 'a').write('1')\n"
    script += "if 'write' in sys.argv:\n    open('extra', 'w').write('content')\n"
    for name in ("mock.py", "../new/mock.py"):
        ws.executable(script, name)
    read = []
    original = build_comparator._read_output
    monkeypatch.setattr(build_comparator, "_read_output", lambda file: read.append(file.name) or original(file))
    assert ws.compare("--report", str(ws.report)).rc == OK
    assert read.count("extra") == 2
    assert [list(result["Outputs"]) for result in ws.load_report()["Inputs"].values()] == [["f"]] * 4


@pytest.mark.parametrize(
    ("commands", "different"),
    [
        # A directory moved over another one, whose files keep their dates
        ("rm -rf old; mv save old; mkdir save; echo $1 > save/x", "old/x"),
        ("mv d1 t; mv d2 d1; mv t d2", "d1/x"),
        ("ln -sf b a", "a"),
        ("ln -sfn b link", "link"),
    ],
)
def test_files_replaced_without_being_written(ws, builds, commands, different):
    """Only one of the builds does it, for the last input."""
    arguments = "".join(f"  in{i}: {{File: input.txt, Arguments: [{i}]}}\n" for i in range(3))
    ws.config(f"Name: T\nExecutable: mock.py\nExtraFiles: [a, b, d1, d2]\nInputs:\n{arguments}")
    for name in ("a", "b", "d1/x", "d2/x"):
        ws.input(name, name)
    start = "#!/bin/sh\n[ $1 = 0 ] && mkdir save old && echo 0 > save/x && echo > old/x && ln -s a link\n"
    for new, old in ((ws.bin, ws.root / "new"), (ws.root / "new", ws.bin)):
        ws.executable(f"{start}if [ $1 = 2 ]; then {commands}; fi\n", str(new / "mock.py"))
        ws.executable(f"{start}true\n", str(old / "mock.py"))
        assert ws.compare("--report", str(ws.report)).rc == FAIL
        assert different in ws.load_report()["Inputs"]["in2"]["Differences"]
        ws.report.unlink()


@pytest.mark.parametrize("sides", [("bin", "new"), ("new", "bin")])
def test_extra_file_changed_again(ws, builds, sides):
    """It is copied for each input, so a build that leaves it as after the previous input has changed it."""
    ws.config("""\
        Name: T
        Executable: mock.py
        ExtraFiles: [a]
        Inputs:
          in1: {File: input.txt, Arguments: [1]}
          in2: {File: input.txt, Arguments: [2]}
    """)
    ws.input("a", "a")
    for side, condition in zip(sides, ("-ge 1", "= 1"), strict=True):
        ws.executable(f"#!/bin/sh\nif [ $1 {condition} ]; then echo b > a; fi\n", str(ws.root / side / "mock.py"))
    assert ws.compare("--report", str(ws.report)).rc == FAIL
    assert [list(result["Differences"]) for result in ws.load_report()["Inputs"].values()] == [[], ["a"]]


def test_file_removed_by_the_candidate(ws, builds):
    """The baseline leaves the file written by the previous input, which is then not one of its outputs."""
    ws.config("Name: T\nExecutable: mock.py\nInputs:\n  first:\n  input.txt:\n")
    ws.input("first")
    script = "#!/usr/bin/env python3\nimport os, sys\nif sys.argv[1] == 'first':\n    open('f', 'w')\n"
    ws.executable(script)
    ws.executable(script + "else:\n    os.remove('f')\n", "../new/mock.py")
    assert ws.compare("--report", str(ws.report)).rc == FAIL
    result = ws.load_report()["Inputs"]["input.txt"]
    assert result["Differences"] == {"f": {"kind": "only in baseline"}}
    assert result["Outputs"] == {}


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


@pytest.mark.parametrize(
    ("baseline", "candidate", "count"),
    [
        ("abcdef", "Xabcdef", 1),
        ("abcdef", "acdef", 1),
        ("abcdef", "abXdeY", 2),
        ("abcdef", "bcdefa", 2),
        ("abcdef", "Xabcde", 2),
        # Lines repeated many times
        ("a" + "bcd" * 100 + "e", "bcd" * 100 + "f", 2),
        # Too many lines to look for those that moved
        ("ab" * 6000, "ba" * 6000, 12000),
    ],
)
def test_number_of_different_lines(baseline, candidate, count):
    contents = ("\n".join(text).encode() for text in (baseline, candidate))
    assert compare_contents("f", *contents, []).count == count
