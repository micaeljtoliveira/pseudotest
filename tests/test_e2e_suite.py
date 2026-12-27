"""End-to-end tests of the selection of inputs, of the runs of several test files, of plugins and of JUnit reports."""

import xml.etree.ElementTree as ET

import pytest

from pseudotest import main
from pseudotest.exceptions import ExitCode
from pseudotest.matchers import RESERVED_KEYS

THREE_INPUTS = """
    Name: Three inputs
    Executable: mock.py
    Matches:
      energy: {file: results.txt, grep: Energy, field: 2, value: -42.5}
    Inputs:
      water_1.in:
      water_2.in: {Enabled: false}
      methane.in:
"""

PLUGIN = """
from dataclasses import dataclass
from pseudotest import register_match_handler


@dataclass
class Text:
    content: str


def count_lines(work_dir, params):
    return str(len(Text((work_dir / params["file"]).read_text()).content.splitlines())), "line_count"


register_match_handler(
    lambda params: "line_count" in params, count_lines, keys={"line_count"}, reference_keys={"line_count"}
)
"""


@pytest.fixture
def three_inputs(ws):
    ws.mock()
    for name in ("water_1.in", "water_2.in", "methane.in"):
        ws.input(name)
    ws.config(THREE_INPUTS)


@pytest.mark.usefixtures("three_inputs")
class TestSelection:
    def test_disabled_input(self, ws):
        result = ws.run("-r", str(ws.report))
        assert result.rc == ExitCode.OK
        assert "Input disabled: skipping input" in result.out
        assert "Total matches     :     2" in result.out
        assert ws.load_report()["Inputs"]["water_2.in"] == {"Enabled": False}

    @pytest.mark.parametrize(
        ("options", "selected"),
        [
            (["-i", "water_1.in"], ["water_1.in"]),
            (["--input", "water*"], ["water_1.in", "water_2.in"]),
            (["-i", "*1.in", "-i", "meth*"], ["water_1.in", "methane.in"]),
        ],
    )
    def test_patterns(self, ws, options, selected):
        assert ws.run(*options, "-r", str(ws.report)).rc == ExitCode.OK
        assert list(ws.load_report()["Inputs"]) == selected

    def test_no_input_selected(self, ws):
        result = ws.run("-i", "ammonia*")
        assert result.rc == ExitCode.USAGE
        assert "No input matches 'ammonia*'" in result.log

    def test_update(self, ws):
        ws.config(THREE_INPUTS.replace("-42.5", "-40.0"))
        result = ws.update("-r", "-i", "ammonia")
        assert (result.rc, "No input matches" in result.log) == (ExitCode.USAGE, True)
        ws.update("-r", "-i", "methane.in")
        assert ws.load_config()["Matches"]["energy"]["value"] == -42.5


class TestSeveralFiles:
    def files(self, ws):
        """Return the paths of a test that passes, one that fails and one that is not valid."""
        matches = "Matches: {{energy: {{file: results.txt, grep: Energy, field: 2, value: {}}}}}"
        text = "Name: {}\nExecutable: mock.py\nInputs:\n  input.txt:\n" + f"    {matches}\n"
        return [
            str(ws.config(text.format("Good", "-42.5"), "good.yaml")),
            str(ws.config(text.format("Bad", "-42"), "bad.yaml")),
            str(ws.config("Name: Invalid\nInput: {}\n", "invalid.yaml")),
        ]

    @pytest.mark.parametrize(
        ("selected", "rc", "failed"),
        [([0, 0], ExitCode.OK, 0), ([1, 0], ExitCode.TEST_FAILURE, 1), ([2, 1, 0], ExitCode.USAGE, 2)],
    )
    def test_exit_code_is_the_worst(self, ws, selected, rc, failed):
        ws.mock()
        files = self.files(ws)
        result = ws._call(main, [*(files[i] for i in selected), "-D", str(ws.bin)])
        assert result.rc == rc
        # An error in a file does not stop the others
        assert "***** Good *****" in result.out
        assert f"Total test files  : {len(selected):5}" in result.out
        assert f"Failed test files : {failed:5}" in result.out

    def test_no_summary_for_a_single_file(self, ws):
        ws.mock()
        self.files(ws)
        assert "test files" not in ws.run(test_file=ws.root / "good.yaml").out

    def test_pattern_selecting_the_inputs_of_one_file(self, ws):
        ws.mock()
        ws.input("other.in")
        ws.config("Name: Other\nExecutable: mock.py\nInputs:\n  other.in:\n", "other.yaml")
        files = [self.files(ws)[0], str(ws.root / "other.yaml")]
        assert ws._call(main, [*files, "-D", str(ws.bin), "-i", "other*"]).rc == ExitCode.OK
        assert ws._call(main, [*files, "-D", str(ws.bin), "-i", "missing"]).rc == ExitCode.USAGE

    def test_junit(self, ws):
        ws.mock()
        ws.executable("#!/bin/sh\nexit 3\n", "fails")
        ws.input("off.in")
        ws.config(
            """
            Name: Mixed
            Executable: mock.py
            Inputs:
              input.txt:
                Matches:
                  group:
                    file: results.txt
                    grep: "Energy\\e"
                    missing: {field: 2, value: -42.5}
                    wrong: {grep: Energy, field: 2, value: -42.0}
                  forces: {file: results.txt, grep: force, field: 3, value: 1.2345e-03}
              ./input.txt: {Executable: fails}
              off.in: {Enabled: false}
            """,
            "mixed.yaml",
        )
        ws.config("Name: Off\nEnabled: false\n", "off.yaml")
        junit = ws.root / "junit.xml"
        files = [str(ws.root / "mixed.yaml"), str(ws.root / "off.yaml"), self.files(ws)[2]]
        assert ws._call(main, [*files, "-D", str(ws.bin), "--junit", str(junit)]).rc == ExitCode.USAGE

        suites = ET.parse(junit).getroot()
        assert [suite.get("name") for suite in suites] == files
        counts = [[suite.get(key) for key in ("tests", "failures", "errors", "skipped")] for suite in suites]
        assert counts == [["6", "3", "0", "1"], ["1", "0", "0", "1"], ["1", "0", "1", "0"]]

        cases = {(case.get("classname").removeprefix(files[0]), case.get("name")): case for case in suites[0]}
        assert list(cases) == [
            (".input.txt", "Execution"),
            (".input.txt", "group > missing"),
            (".input.txt", "group > wrong"),
            (".input.txt", "forces"),
            ("../input.txt", "Execution"),
            (".off.in", "Execution"),
        ]
        messages = [case[0].get("message") for case in cases.values() if len(case)]
        assert messages == [
            # XML does not allow control characters
            "'Energy\ufffd' not found in 'results.txt'",
            "Values differ: -42.5000 instead of -42.0",
            "failed with exit code 3",
            "Input disabled",
        ]
        assert "Unknown key 'Input'" in suites[2][0][0].get("message")

    def test_junit_that_cannot_be_written(self, ws):
        ws.mock()
        self.files(ws)
        result = ws.run("--junit", str(ws.root / "missing" / "junit.xml"), test_file=ws.root / "good.yaml")
        assert result.rc == ExitCode.RUNTIME
        assert "Cannot write" in result.log


class TestPlugins:
    def test_plugin(self, ws):
        ws.mock()
        (ws.root / "my_matches.py").write_text(PLUGIN)
        match = "lines: {file: results.txt, line_count: 5}"
        text = f"Name: T\nExecutable: mock.py\nPLUGINS\nInputs:\n  input.txt:\n    Matches:\n      {match}\n"
        ws.config(text.replace("PLUGINS", "Plugins: [my_matches.py]"))
        assert ws.run("-r", str(ws.report)).rc == ExitCode.TEST_FAILURE
        assert ws.load_report()["Inputs"]["input.txt"]["Matches"]["lines"]["line_count"] == 6

        ws.update("-r")
        assert ws.load_matches()["lines"]["line_count"] == 6
        assert ws.run().rc == ExitCode.OK

        # The match types of a test file are not those of the next ones
        assert "line_count" not in RESERVED_KEYS
        ws.config(text.replace("PLUGINS", ""))
        assert "Unknown match parameter 'line_count'" in ws.run().log

    @pytest.mark.parametrize(
        ("name", "content", "message"),
        [
            ("missing.py", None, "Plugin not found"),
            ("plugin.txt", "", "is not a Python file"),
            ("plugin.py", "import no_such_module", "ModuleNotFoundError: No module named 'no_such_module'"),
        ],
    )
    def test_invalid(self, ws, name, content, message):
        ws.mock()
        if content is not None:
            (ws.root / name).write_text(content)
        ws.config(f"Name: T\nExecutable: mock.py\nPlugins: [{name}]\nInputs:\n  input.txt:\n")
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert message in result.log
