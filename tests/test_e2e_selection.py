"""End-to-end tests of the options selecting and listing the tests."""

import os
import re

import pytest

from pseudotest import main, update_main
from pseudotest.exceptions import ExitCode, Interrupted

# The second and the third inputs fail
FAILURES = """
    Name: Failures
    Labels: [fast]
    Executable: mock.py
    Inputs:
      a.in:
        Matches:
          group: {status: {file: results.txt, grep: Energy, field: 2, value: -42.5}}
      b.in:
        Matches:
          group: {energy: {file: results.txt, grep: Energy, field: 2, value: 1.0}}
      c.in: {Executable: fails, Matches: {}}
      d.in: {DependsOn: [c.in]}
      e.in: {Enabled: false}
"""


@pytest.fixture
def failures(ws):
    ws.mock()
    ws.mock(name="fails", exit_code=1)
    for name in "abcde":
        ws.input(f"{name}.in")
    ws.config(FAILURES)


def inputs(ws):
    """Return the names of the inputs of the last report that were run."""
    return [name for name, entry in ws.load_report()["Inputs"].items() if entry.get("Execution") in ("pass", "fail")]


@pytest.mark.usefixtures("failures")
class TestFailed:
    def test_inputs_that_did_not_pass(self, ws):
        report = str(ws.report)
        assert ws.run("-r", report).rc == ExitCode.TEST_FAILURE
        assert ws.run("--failed", report, "-r", report).rc == ExitCode.TEST_FAILURE
        assert inputs(ws) == ["b.in", "c.in"]

        # The results of several runs add up
        ws.mock(name="fails")
        assert ws.run("-i", "c.in", "-r", report).rc == ExitCode.OK
        assert ws.update("-r", "--failed", report, "--report", report).rc == ExitCode.TEST_FAILURE
        assert inputs(ws) == ["b.in", "c.in", "d.in"]
        assert ws.load_config()["Inputs"]["b.in"]["Matches"]["group"]["energy"]["value"] == -42.5

    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_test_files(self, ws, jobs, monkeypatch):
        """Those without any failure are skipped, and those that are not in the report run."""
        monkeypatch.chdir(ws.root)
        for name in ("good.yaml", "new.yaml"):
            ws.config("Name: Good\nExecutable: mock.py\nInputs: {a.in: }\n", name)
        report, options = str(ws.report), ["-D", str(ws.bin), "-j", jobs]
        assert ws._call(main, ["test.yaml", "./good.yaml", "-r", report, *options]).rc == ExitCode.TEST_FAILURE
        result = ws._call(main, ["./test.yaml", "good.yaml", "new.yaml", "--failed", report, *options])
        assert "All the selected inputs already passed: skipping test" in result.out
        assert re.findall(r"(\w+\.yaml) +\[(.*?)\]", result.out) == [
            ("test.yaml", "FAIL"),
            ("good.yaml", "SKIP"),
            ("new.yaml", " OK "),
        ]

    @pytest.mark.parametrize("jobs", ["1", "2"])
    @pytest.mark.parametrize("problem", ["stopped", "error", "interruption"])
    def test_older_results(self, ws, jobs, problem):
        """Those of a test file that did not run to its end do not count any more."""
        test = "Name: T\nExecutable: mock.py\nInputs: {a.in: }\n"
        files = [str(ws.config(test, name)) for name in ("a.yaml", "b.yaml", "c.yaml")]
        options = ["-D", str(ws.bin), "-j", jobs, "-r", str(ws.report)]
        assert ws._call(main, [*files, *options]).rc == ExitCode.OK

        if problem == "interruption":
            ws.executable("#!/bin/sh\nkill -INT $PSEUDOTEST_PID\nsleep 5\n", "stop")
            ws.config(f"{test}Environment: {{PSEUDOTEST_PID: {os.getpid()}}}\n".replace("mock.py", "stop"), "a.yaml")
            with pytest.raises(Interrupted):
                ws._call(main, [*files, *options])
        else:
            ws.config(test.replace("a.in", "missing.in"), "a.yaml")
            ws._call(main, [*files, *options, *(["-x"] if problem == "stopped" else [])])
        ws.config(test, "a.yaml")
        out = ws._call(main, [*files, *options, "--failed", str(ws.report)]).out
        assert re.search(r"a\.yaml +\[ OK \]", out)
        if problem != "error" and jobs == "1":
            assert re.search(r"c\.yaml +\[ OK \]", out)
        if problem == "error":
            assert out.count("[SKIP]") == 2
            reasons = [
                test["reason"] for doc in ws.load_report_documents() for test in doc.values() if "reason" in test
            ]
            assert len(reasons) == 1
            assert "Input file not found" in reasons[0]

    def test_many_inputs(self, ws):
        """Their names are longer than what the arguments of a command can have."""
        names = [f"{'long' * 40}_{number}" for number in range(1000)]
        entries = "".join(f"    {name}: {{Execution: pass}}\n" for name in names)
        files = [str(ws.test_file), str(ws.config("Name: B\nExecutable: mock.py\nInputs: {a.in: }\n", "b.yaml"))]
        ws.report.write_text(f"{files[1]}:\n  Inputs:\n{entries}")
        result = ws._call(main, [*files, "-D", str(ws.bin), "-j", "2", "--failed", str(ws.report)])
        assert result.rc == ExitCode.TEST_FAILURE

    def test_other_files_written(self, ws):
        report, junit, output = str(ws.report), ws.root / "junit.xml", ws.root / "new.yaml"
        ws.config("Name: B\nExecutable: mock.py\nInputs:\n  a.in:\n")
        ws.run("-r", report)
        out = ws.run("--failed", report, "--junit", str(junit), "--durations", "3").out
        assert "Slowest" not in out
        assert 'message="All the selected inputs already passed"' in junit.read_text()
        assert ws.update("-r", "--failed", report, "-o", str(output), "--dry-run").rc == ExitCode.OK
        assert not output.exists()
        assert ws.update("-r", "--failed", report, "-o", str(output)).rc == ExitCode.OK
        assert output.read_text() == ws.test_file.read_text()

    def test_nothing_failed(self, ws):
        report = str(ws.report)
        ws.run("-i", "a.in", "-r", report)
        assert ws.run("-i", "a.in", "--failed", report).rc == ExitCode.OK
        # The pattern is still checked
        assert ws.run("-i", "x", "--failed", report).rc == ExitCode.USAGE

    @pytest.mark.parametrize(
        ("content", "message"),
        [
            (None, "Failed to load report"),
            ("- 1\n", "is not a report of pseudotest"),
            ("a.yaml: 1\n", "The report of 'a.yaml'"),
            ("a.yaml: {Inputs: {a: {Exit codes: 1}}}\n", "is not one of pseudotest"),
        ],
    )
    def test_invalid_report(self, ws, content, message):
        if content:
            ws.report.write_text(content)
        result = ws.run("--failed", str(ws.report))
        assert result.rc == ExitCode.USAGE
        assert message in result.log


@pytest.mark.usefixtures("failures")
def test_fail_fast(ws):
    result = ws.run("-x", "-r", str(ws.report))
    assert result.rc == ExitCode.TEST_FAILURE
    assert inputs(ws) == ["a.in", "b.in"]
    assert ws.load_report()["Inputs"]["c.in"] == {"Execution": "skip", "reason": "Stopped after a failure"}
    assert result.out.count("Stopped after a failure: skipping input") == 2
    assert ws.load_report()["Inputs"]["e.in"] == {"Enabled": False, "reason": "Input disabled"}
    assert "e.in" not in ws.run("--durations", "9").out.partition("Slowest inputs:")[2]


@pytest.mark.usefixtures("failures")
@pytest.mark.parametrize("jobs", ["1", "2"])
def test_fail_fast_after_an_error(ws, jobs):
    """A test file that cannot run is a failure too, and the labels of those that are not run do not matter."""
    bad = ws.config("Name: Bad\nLabels: [fast]\nInputs: 1\n", "bad.yaml")
    files = [str(bad), str(ws.test_file)]
    result = ws._call(main, [*files, "-x", "-D", str(ws.bin), "--label", "fast", "-j", jobs])
    assert result.rc == ExitCode.USAGE
    assert "No input" not in result.log
    if jobs == "1":
        assert "[SKIP]" in result.out
    result = ws._call(main, [*files, "-x", "-D", str(ws.bin), "-i", "nothing", "-j", jobs])
    assert "No input" not in result.log
    assert result.out.count("[FAIL]") == 1


@pytest.mark.usefixtures("failures")
class TestExcludedLabels:
    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_excluded(self, ws, jobs):
        for name, labels in {"slow": "[slow]", "both": "[fast, slow]"}.items():
            ws.config(f"Name: {name}\nLabels: {labels}\nExecutable: mock.py\nInputs: {{a.in: }}\n", f"{name}.yaml")
        files = [str(ws.root / f"{name}.yaml") for name in ("test", "slow", "both")]
        options = ["-i", "a.in", "-D", str(ws.bin), "-j", jobs, "--exclude-label"]
        result = ws._call(main, [*files, *options, "slow", "--exclude-label", "x"])
        assert result.rc == ExitCode.OK
        assert re.findall(r"(\w+)\.yaml +\[(.*?)\]", result.out) == [
            ("test", " OK "),
            ("slow", "SKIP"),
            ("both", "SKIP"),
        ]

    def test_nothing_left(self, ws):
        result = ws.run("--exclude-label", "fast", "--label", "fast")
        assert result.rc == ExitCode.USAGE
        message = "No input is in a test file with the label 'fast' and is in a test file without the label 'fast'"
        assert message in result.log


@pytest.mark.usefixtures("failures")
class TestList:
    def test_list(self, ws):
        ws.config("Name: Off\nEnabled: false\n", "off.yaml")
        ws.config("Name: Other\nInputs: {x.in: }\n", "other.yaml")
        files = [str(ws.root / f"{name}.yaml") for name in ("test", "off", "other")]
        result = ws._call(main, [*files, "--list", "-i", "d.in", "-i", "e.in", "-j", "2"])
        assert result.rc == ExitCode.OK
        assert result.out.splitlines() == [
            f"{files[0]}: Failures [fast]",
            "  c.in",
            "  d.in",
            "  e.in (Input disabled)",
            f"{files[1]}: Off (Test disabled)",
        ]

    def test_failures(self, ws):
        ws.run("-r", str(ws.report))
        assert ws.run("--list", "--failed", str(ws.report)).out.split()[2:] == [
            *("[fast]", "b.in", "c.in", "d.in", "e.in", "(Input", "disabled)")
        ]

    @pytest.mark.parametrize("options", [["--list", "-r", "x"], ["--list", "--durations", "1"], ["--list", "--check"]])
    def test_conflicts(self, ws, options, capsys):
        with pytest.raises(SystemExit) as exit_info:
            ws.run(*options)
        assert exit_info.value.code == ExitCode.USAGE
        assert "--list" in capsys.readouterr().err


@pytest.mark.usefixtures("failures")
class TestDurations:
    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_slowest(self, ws, jobs):
        ws.mock(name="slow", sleep=0.3)
        slow = ws.config("Name: Slow\nExecutable: slow\nInputs: {a.in: }\n", "slow.yaml")
        files = [str(ws.test_file), str(slow)]
        result = ws._call(main, [*files, "-D", str(ws.bin), "--durations", "2", "-q", "-j", jobs])
        lines = result.out.partition("Slowest inputs:\n")[2].splitlines()
        assert len(lines) == 2
        assert re.fullmatch(rf" +0\.\d{{3}}s  {re.escape(str(slow))}: a\.in", lines[0])

    @pytest.mark.parametrize("number", ["0", "x"])
    def test_invalid_number(self, ws, number, capsys):
        with pytest.raises(SystemExit):
            ws.run("--durations", number)
        assert f"'{number}' is not a positive integer" in capsys.readouterr().err


class TestMatch:
    MATCHES = """
        Energies:
          total: {file: log, line: 1, field: 1, value: 0}
          kinetic: {file: log, line: 1, field: 2, value: 0}
        total: {file: log, line: 1, field: 3, value: 0}
        several: {file: log, line: 1, field: [4, 5], value: [0, 0]}
        table: {file: log, reference_file: table}
    """

    @pytest.fixture(autouse=True)
    def files(self, ws):
        ws.mock({"log": "1 2 3 4 5\n"})
        ws.input("table", "0 0 0 0 0\n")
        ws.matches(self.MATCHES)

    @pytest.mark.parametrize(
        ("patterns", "expected"),
        [
            (["total"], [1, 0, 3, [0, 0]]),
            (["Energies"], [1, 2, 0, [0, 0]]),
            (["Energies > tot*"], [1, 0, 0, [0, 0]]),
            (["several[1]", "kinetic"], [0, 2, 0, [0, 5]]),
            (["several"], [0, 0, 0, [4, 5]]),
            (["*al*"], [1, 0, 3, [4, 5]]),
        ],
    )
    def test_patterns(self, ws, patterns, expected):
        options = [option for pattern in patterns for option in ("--match", pattern)]
        assert ws.update("-r", *options).rc == ExitCode.TEST_FAILURE
        matches = ws.load_matches()
        energies = matches["Energies"]
        values = [match["value"] for match in (energies["total"], energies["kinetic"], matches["total"])]
        assert [*values, matches["several"]["value"]] == expected
        assert (ws.root / "table").read_text() == "0 0 0 0 0\n"

    def test_path_of_a_group(self, ws):
        matches = [
            f"{name}: {{B: {{m: {{file: log, line: 1, field: {i}, value: 0}}}}}}" for i, name in [(1, "A"), (2, "C")]
        ]
        ws.matches("\n".join(matches))
        ws.update("-r", "--match", "A > B")
        matches = ws.load_matches()
        assert [matches[name]["B"]["m"]["value"] for name in "AC"] == [1, 0]

    def test_shared_reference(self, ws):
        """A match that is not selected keeps the reference with which it passes."""
        ws.matches("G1: {field: 1, m: &x {file: log, line: 1, value: 1}}\nG2: {field: 2, m: *x}")
        before = ws.test_file.read_text()
        result = ws.update("-r", "--match", "G2")
        assert "The matches sharing the reference of 'm' give different values" in result.log
        assert ws.test_file.read_text() == before

    def test_reference_file(self, ws):
        before = ws.test_file.read_text()
        ws.update("-r", "--match", "table")
        assert (ws.root / "table").read_text() == "1 2 3 4 5\n"
        assert ws.test_file.read_text() == before

    def test_tolerance(self, ws):
        ws.update("-t", "--match", "kinetic")
        energies = ws.load_matches()["Energies"]
        assert ("tol" in energies["total"], energies["kinetic"]["tol"]) == (False, 2)

    def test_unknown_name(self, ws):
        result = ws.update("-r", "--match", "totl", "-i", "input*")
        assert result.rc == ExitCode.USAGE
        assert "No input matches 'input*' and has a match called 'totl'" in result.log

        # Only an error if no test file has it
        other = ws.config("Name: Other\nExecutable: mock.py\nInputs: {input.txt: }\n", "other.yaml")
        files = [str(ws.test_file), str(other)]
        result = ws._call(update_main, [*files, "-r", "-D", str(ws.bin), "--match", "table"])
        assert result.rc == ExitCode.TEST_FAILURE
        assert re.findall(r"\[(.*?)\]", result.out.partition("Test files:")[2]) == ["FAIL", "SKIP"]
