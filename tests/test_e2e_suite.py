"""End-to-end tests of the selection of inputs, of the runs of several test files, of plugins and of JUnit reports."""

import logging
import re
import shutil
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import ChainMap
from contextlib import nullcontext
from functools import partial, wraps
from pathlib import Path

import pytest

import pseudotest
from pseudotest import PseudoTestRunner, UsageError, main, update_main
from pseudotest.exceptions import ExitCode, Interrupted
from pseudotest.matchers import match, register_match_handler, reserved_keys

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
        assert ws.load_report()["Inputs"]["water_2.in"] == {"Enabled": False, "reason": "Input disabled"}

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

    @pytest.mark.parametrize(
        ("options", "selected"),
        [(["--label", "fast"], "ab"), (["--label", "mpi", "--label", "slow"], "bc"), (["--label=mpi", "-i=3.in"], "b")],
    )
    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_labels(self, ws, options, selected, jobs):
        ws.input("3.in")
        files = [
            ws.config(f"Name: {name}\nExecutable: mock.py\n{labels}Inputs:\n  3.in:\n", f"{name}.yaml")
            for name, labels in {
                **{"a": "Labels: [fast]\n", "b": "Labels: [fast, mpi]\n", "c": "Labels: [slow]\n", "d": ""}
            }.items()
        ]
        result = ws._call(main, [*map(str, files), "-D", str(ws.bin), "-j", jobs, *options])
        assert result.rc == ExitCode.OK
        assert result.out.count("No input selected") == 4 - len(selected)
        for name in "abcd":
            block = result.out.partition(f"***** {name} *****")[2].partition("*****")[0]
            assert ("Test Summary" in block) == (name in selected)

    def test_unknown_label(self, ws):
        result = ws.run("--label", "fast", "--label", "b", "-i", "x")
        assert result.rc == ExitCode.USAGE
        assert "No input matches 'x' and is in a test file with the label 'fast' or 'b'" in result.log

        result = ws.run("-i", "ammonia*")
        assert result.rc == ExitCode.USAGE
        assert "No input matches 'ammonia*'" in result.log

    def test_no_input_selected_with_the_python_api(self, ws):
        with pytest.raises(UsageError, match="No input matches 'ammonia'"):
            PseudoTestRunner().run(str(ws.test_file), str(ws.bin), False, 10, inputs=["ammonia"])

    def test_name_with_brackets(self, ws):
        for name in ("a[1].in", "a1.in"):
            ws.input(name)
        ws.config("Name: T\nExecutable: mock.py\nInputs:\n  'a[1].in':\n  a1.in:\n")
        assert ws.run("-i", "a[1].in", "-r", str(ws.report)).rc == ExitCode.OK
        assert list(ws.load_report()["Inputs"]) == ["a[1].in"]

    @pytest.mark.parametrize(
        ("options", "rc"),
        [([], ExitCode.USAGE), (["-i", "water*"], ExitCode.OK), (["-i", "methane.in"], ExitCode.USAGE)],
    )
    def test_reference_files_of_the_inputs_to_run(self, ws, options, rc):
        """Like the other files of an input, its reference files are only needed if it runs."""
        table = "Matches: {table: {file: results.txt, reference_file: missing.dat}}"
        text = THREE_INPUTS.replace("{Enabled: false}", f"{{Enabled: false, {table}}}")
        ws.config(text.replace("methane.in:", f"methane.in: {{{table}}}"))
        assert ws.run(*options).rc == rc

    def test_update(self, ws):
        ws.config(THREE_INPUTS.replace("-42.5", "-40.0"))
        output = ws.root / "new.yaml"
        result = ws.update("-r", "-i", "ammonia", "-o", str(output), "--report", str(ws.report))
        assert (result.rc, "No input matches" in result.log) == (ExitCode.USAGE, True)
        assert not output.exists()
        assert not ws.report.exists()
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
            str(ws.config(text.format("Also good", "-42.5"), "also_good.yaml")),
        ]

    @pytest.mark.parametrize(
        ("selected", "rc", "failed"),
        [([0, 3], ExitCode.OK, 0), ([1, 0], ExitCode.TEST_FAILURE, 1), ([2, 1, 0], ExitCode.USAGE, 2)],
    )
    def test_exit_code_is_the_worst(self, ws, selected, rc, failed):
        ws.mock()
        files = self.files(ws)
        result = ws._call(main, [*(files[i] for i in selected), "-D", str(ws.bin)])
        assert result.rc == rc
        assert (f"{files[2]}: Unknown key 'Input'" in result.log) == (2 in selected)
        # An error in a file does not stop the others
        assert "***** Good *****" in result.out
        assert f"Total test files  : {len(selected):5}" in result.out
        assert f"Failed test files : {failed:5}" in result.out

    @pytest.mark.parametrize("command", [main, update_main])
    def test_jobs(self, ws, command):
        """The outcome is the same as one after the other, with everything in the order of the files."""
        ws.mock()
        files = self.files(ws)
        junit = ws.root / "junit.xml"
        outcomes = []
        for jobs in ("1", "4"):
            args = ["-R", "--report"] if command is update_main else ["-r"]
            args += [str(ws.report), "--junit", str(junit), "-D", str(ws.bin), "-j", jobs]
            self.files(ws)
            # An error that is only found when the test runs, as pseudotest-update checks the top level of all the files
            ws.config("Name: Invalid\nInputs: {input.txt: {Matchs: {}}}\n", "invalid.yaml")
            result = ws._call(command, [*files, *args])
            assert result.rc == ExitCode.USAGE
            updated = [Path(file).read_text() for file in files]
            texts = [result.out, ws.report.read_text(), junit.read_text(), *updated]
            outcomes.append([re.sub(r"\d+\.\d+(e-\d+)?s?\b|pseudotest_\w+", "", text) for text in texts])
            assert ("-42.5" in updated[1]) == (command is update_main)
            ws.report.unlink()
        assert outcomes[0] == outcomes[1]

    @pytest.mark.parametrize("argument", ["60", "report.yaml"])
    def test_nothing_is_updated_if_an_argument_is_not_a_test_file(self, ws, argument, monkeypatch):
        """The options -t and -r of pseudotest have a value, which could be given to pseudotest-update by mistake."""
        ws.mock()
        monkeypatch.chdir(ws.root)
        ws.config("bad.yaml: {Name: Bad}\n", "report.yaml")
        bad = Path(self.files(ws)[1])
        text = bad.read_text()
        result = ws._call(update_main, ["-D", str(ws.bin), "-r", argument, str(bad)])
        assert (result.rc, result.out, argument in result.log) == (ExitCode.USAGE, "", True)
        assert bad.read_text() == text

    def test_workers_use_the_same_package(self, ws):
        """A source tree is not always the installed version."""
        source = ws.root / "source"
        shutil.copytree(Path(pseudotest.__file__).parent, source / "pseudotest")
        ws.config("import pseudotest\n\nprint(pseudotest.__file__)\n", "plugin.py")
        text = "Name: T\nPlugins: [plugin.py]\nExecutable: mock.py\nInputs: {input.txt: }\n"
        files = [ws.config(text, name) for name in ("a.yaml", "b.yaml")]
        command = [sys.executable, "-m", "pseudotest", *files, "-D", ws.bin, "--check", "-j", "2"]
        output = subprocess.run(command, cwd=source, capture_output=True, text=True, check=True).stdout
        assert output.count(str(source / "pseudotest")) == 2

    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_skipped_test_files(self, ws, jobs):
        """They are not shown as if they had passed."""
        ws.mock()
        good, *_ = self.files(ws)
        off = str(ws.config("Name: Off\nEnabled: false\n", "off.yaml"))
        other = str(ws.config("Name: Other\nInputs: {other: }\n", "other.yaml"))
        result = ws._call(main, [good, off, other, "-D", str(ws.bin), "-i", "input*", "-j", jobs])
        summary = [" ".join(line.split()) for line in result.out.partition("\nTest files:\n")[2].splitlines()]
        assert summary[:3] == [f"{good} [ OK ]", f"{off} [SKIP]", f"{other} [SKIP]"]
        assert summary[3:] == ["Total test files : 3", "Skipped test files: 2", "Failed test files : 0"]
        assert result.rc == ExitCode.OK

    def test_updated_file_needs_a_single_test_file(self, ws, capsys):
        for files in (self.files(ws), [str(ws.root)]):
            with pytest.raises(SystemExit) as exit_info:
                update_main([*files, "-r", "-o", str(ws.root / "new.yaml")])
            assert exit_info.value.code == ExitCode.USAGE
            assert "--output needs a single test file" in capsys.readouterr().err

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
        # A disabled test file does not make up for the inputs that were not found
        files.append(str(ws.config("Name: Off\nEnabled: false\n", "off.yaml")))
        junit = ws.root / "junit.xml"
        result = ws._call(main, [*files, "-D", str(ws.bin), "-i", "missing", "--junit", str(junit)])
        assert result.rc == ExitCode.USAGE
        assert "Failed test files :     2" in result.out
        assert [suite.get("errors") for suite in ET.parse(junit).getroot()] == ["1", "1", "0"]

    def test_junit_of_a_file_without_selected_inputs(self, ws):
        ws.mock()
        ws.input("other.in")
        ws.config("Name: Other\nExecutable: mock.py\nInputs:\n  other.in:\n", "other.yaml")
        junit = ws.root / "junit.xml"
        files = [self.files(ws)[0], str(ws.root / "other.yaml")]
        assert ws._call(main, [*files, "-D", str(ws.bin), "-i", "other*", "--junit", str(junit)]).rc == ExitCode.OK
        assert [suite.get("skipped") for suite in ET.parse(junit).getroot()] == ["1", "0"]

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


class TestCheck:
    """The --check option."""

    CONFIG = "Name: T\nExecutable: missing\nInputs:\n  input.txt:\n    Matches:\n      a: {file: f, KEYS}\n"

    def test_valid(self, ws):
        """The program does not have to be built."""
        ws.config(self.CONFIG.replace("KEYS", "size: 1"))
        result = ws.run("--check")
        assert (result.rc, result.out) == (ExitCode.OK, "***** T *****\nThe test file is valid\n")
        assert list(ws.work_root.iterdir()) == []

    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("KEYS", "siz: 1", "Unknown match parameter 'siz'"),
            ("KEYS", "reference_file: table", "Reference file not found"),
            ("input.txt", "other.txt", "Input file not found"),
            ("Executable: missing\n", "", "No 'Executable' defined"),
        ],
    )
    def test_mistake(self, ws, old, new, message):
        ws.config(self.CONFIG.replace(old, new).replace("KEYS", "size: 1"))
        result = ws.run("--check")
        assert result.rc == ExitCode.USAGE
        assert message in result.log

    @pytest.mark.parametrize(("pattern", "rc"), [("input*", ExitCode.OK), ("water*", ExitCode.USAGE)])
    def test_selected_inputs(self, ws, pattern, rc):
        """A test file without any of the selected inputs is not a mistake if another one has some."""
        ws.input("other.in")
        ws.config("Name: Other\nExecutable: missing\nInputs:\n  other.in:\n", "other.yaml")
        ws.config(self.CONFIG.replace("KEYS", "size: 1"))
        files = [str(ws.test_file), str(ws.root / "other.yaml")]
        assert ws._call(main, [*files, "--check", "-i", pattern]).rc == rc

    @pytest.mark.parametrize("option", ["--report", "--junit"])
    def test_no_report(self, ws, capsys, option):
        with pytest.raises(SystemExit) as exit_info:
            ws.run("--check", option, "report")
        assert exit_info.value.code == ExitCode.USAGE
        assert "--check cannot be used with a report" in capsys.readouterr().err


class TestPlugins:
    def test_plugin(self, ws):
        ws.mock()
        (ws.root / "my_matches.py").write_text(PLUGIN)
        match = "n_lines: {file: results.txt, line_count: 5}"
        text = f"Name: T\nExecutable: mock.py\nPLUGINS\nInputs:\n  input.txt:\n    Matches:\n      {match}\n"
        ws.config(text.replace("PLUGINS", "Plugins: [my_matches.py]"))
        assert ws.run("-r", str(ws.report)).rc == ExitCode.TEST_FAILURE
        assert ws.load_report()["Inputs"]["input.txt"]["Matches"]["n_lines"]["line_count"] == 6

        ws.update("-r")
        assert ws.load_matches()["n_lines"]["line_count"] == 6
        assert ws.run().rc == ExitCode.OK

        # The match types of a test file are not those of the next ones
        assert "line_count" not in reserved_keys()
        ws.config(text.replace("PLUGINS", ""))
        assert "Unknown match parameter 'line_count'" in ws.run().log

    @pytest.mark.parametrize(
        ("name", "content", "message"),
        [
            ("missing.py", None, "Plugin not found"),
            ("plugin.txt", "", "is not a Python file"),
            ("plugin.py", "import sys; sys.exit(0)", "SystemExit: 0"),
            ("no_such_module.matches", None, "Failed to import plugin 'no_such_module.matches': ModuleNotFoundError"),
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

    @pytest.mark.parametrize("directory", ["", "package"])
    def test_imported_modules(self, ws, monkeypatch, directory):
        """What a module registers when it is imported is found again by the next test files."""
        ws.mock()
        installed = ws.root / "installed"
        monkeypatch.syspath_prepend(installed)
        (installed / directory).mkdir(parents=True)
        (installed / directory / "shared_matches.py").write_text(PLUGIN)
        module = "shared_matches"
        if directory:
            (installed / directory / "__init__.py").write_text("from . import shared_matches\n")
            module = directory
        (ws.root / "plug.py").write_text(f"import {module}\n")
        match = "n_lines: {file: results.txt, line_count: 6}"
        text = f"Name: T\nExecutable: mock.py\nPlugins: [plug.py]\nInputs:\n  input.txt:\n    Matches: {{{match}}}\n"
        files = [str(ws.config(text, name)) for name in ("a.yaml", "b.yaml")]
        assert ws._call(main, [*files, "-D", str(ws.bin)]).rc == ExitCode.OK
        assert not {"shared_matches", "package"}.intersection(sys.modules)

    def test_file_without_extension(self, ws):
        ws.mock()
        ws.input("my_matches.py", PLUGIN)
        ws.config("Name: T\nExecutable: mock.py\nPlugins: [my_matches]\nInputs:\n  input.txt:\n")
        assert "No module named 'my_matches'. The file is 'my_matches.py'" in ws.run().log

    @pytest.mark.parametrize("jobs", ["1", "2"])
    @pytest.mark.parametrize("content", [PLUGIN, "from . import other\n"])
    def test_module(self, ws, monkeypatch, content, jobs):
        """An installed module is a plugin of each of the test files that name it, and only of them."""
        ws.mock()
        package = ws.root / "installed" / "package"
        monkeypatch.syspath_prepend(package.parent)
        monkeypatch.setenv("PYTHONPATH", str(package.parent))
        ws.input("installed/package/__init__.py", "")
        ws.input("installed/package/matches.py", content)
        ws.input("installed/package/other.py", PLUGIN)
        text = (
            "Name: T\nExecutable: mock.py\nPlugins: [package.matches]\nInputs:\n  input.txt:\n"
            "    Matches: {number: {file: results.txt, line_count: 6}}\n"
        )
        files = [str(ws.config(text, name)) for name in ("a.yaml", "b.yaml")]
        assert ws._call(main, [*files, "-D", str(ws.bin), "-j", jobs]).rc == ExitCode.OK
        assert not any(name.startswith("package") for name in sys.modules)
        ws.config(text.replace("Plugins: [package.matches]\n", ""))
        assert "Unknown match parameter 'line_count'" in ws.run().log

    def test_interrupted_import(self, ws, monkeypatch):
        ws.mock()
        monkeypatch.syspath_prepend(ws.root)
        ws.input("installed_matches.py", "from pseudotest.exceptions import Interrupted\nraise Interrupted(143)\n")
        ws.config("Name: T\nExecutable: mock.py\nPlugins: [installed_matches]\nInputs:\n  input.txt:\n")
        with pytest.raises(Interrupted):
            ws.run()

    def test_files_next_to_the_plugin(self, ws):
        """Two directories can have different files with the same name."""
        ws.mock()
        path = list(sys.path)
        for directory, number in [("a", 6), ("b", 7)]:
            ws.input(f"{directory}/input.txt")
            ws.input(f"{directory}/helper/__init__.py", f"NUMBER = {number}\n")
            plugin = PLUGIN.replace("return str(len(", "return str(helper.NUMBER or len(")
            ws.input(f"{directory}/plug.py", f"import helper\n{plugin}")
            match = f"n_lines: {{file: results.txt, line_count: {number}}}"
            ws.config(
                f"Name: T\nExecutable: mock.py\nPlugins: [plug.py]\nInputs:\n  input.txt:\n    Matches: {{{match}}}\n",
                f"{directory}/test.yaml",
            )
        files = [str(ws.root / directory / "test.yaml") for directory in ("a", "b")]
        assert ws._call(main, [*files, "-D", str(ws.bin)]).rc == ExitCode.OK
        assert sys.path == path

    WITH_PLUGIN = "Name: T\nExecutable: mock.py\nPlugins: [plug.py]\nInputs:\n  input.txt:\n    Matches:\n"

    def test_interrupted(self, ws):
        """A request to end the command is not an error of the plugin."""
        ws.mock()
        (ws.root / "plug.py").write_text("import signal\nsignal.raise_signal(signal.SIGTERM)\n")
        ws.config("Name: T\nExecutable: mock.py\nPlugins: [plug.py]\nInputs:\n  input.txt:\n")
        with pytest.raises(SystemExit) as exit_info:
            ws.run()
        assert exit_info.value.code == 128 + signal.SIGTERM

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            ("raise SystemExit(0)", "SystemExit: 0"),
            ("raise KeyError('nokey')", "KeyError: 'nokey'"),
            ("return None", "TypeError: "),
            ("return 1, 'unknown'", "KeyError: 'unknown'"),
        ],
    )
    def test_error_in_a_handler(self, ws, caplog, body, reason):
        """The other matches are evaluated."""
        caplog.set_level(logging.DEBUG)
        ws.mock()
        (ws.root / "plug.py").write_text(PLUGIN.replace("    return str(", f"    {body}\n    return str("))
        ws.config(
            self.WITH_PLUGIN
            + "      n_lines: {file: results.txt, line_count: 6}\n      ok: {file: results.txt, size: 1}\n"
        )
        result = ws.run("-r", str(ws.report))
        assert result.rc == ExitCode.TEST_FAILURE
        assert "Total matches     :     2" in result.out
        lines = ws.load_report()["Inputs"]["input.txt"]["Matches"]["n_lines"]
        assert lines["reference"] == 6
        assert lines["reason"].startswith(f"Error in the handler registered by 'plug': {reason}")
        assert "Traceback" in result.log

    @pytest.mark.parametrize("error", ["CliError('m')", "Interrupted(143)"])
    def test_errors_that_end_the_command(self, ws, error):
        ws.mock()
        imports = "    from pseudotest.exceptions import CliError, Interrupted\n"
        (ws.root / "plug.py").write_text(
            PLUGIN.replace("    return str(", f"{imports}    raise {error}\n    return str(")
        )
        ws.config(self.WITH_PLUGIN + "      n_lines: {file: results.txt, line_count: 6}\n")
        with pytest.raises(SystemExit) if "Interrupted" in error else nullcontext():
            assert ws.run().rc == ExitCode.RUNTIME

    def test_error_in_a_predicate(self, ws):
        ws.mock()
        (ws.root / "plug.py").write_text(PLUGIN.replace('"line_count" in params', "1 / 0"))
        ws.config(self.WITH_PLUGIN + "      n_lines: {file: results.txt, line_count: 6}\n")
        result = ws.run()
        assert result.rc == ExitCode.USAGE
        assert "a predicate registered by 'plug' raised ZeroDivisionError: division by zero" in result.log

    @pytest.mark.parametrize(("parameter", "rc"), [("field: 3", ExitCode.USAGE), ("tol: 1", ExitCode.TEST_FAILURE)])
    def test_parameter_that_the_plugin_does_not_use(self, ws, parameter, rc):
        ws.mock()
        (ws.root / "plug.py").write_text(PLUGIN)
        ws.config(self.WITH_PLUGIN + f"      n_lines: {{file: results.txt, line_count: 1, {parameter}}}\n")
        result = ws.run()
        assert result.rc == rc
        assert ("'field' has no effect, as it is not one of the 'keys'" in result.log) is (rc == ExitCode.USAGE)

    @pytest.mark.parametrize(
        ("returned", "value", "tol", "report"),
        [
            ("-42.5", -42.50001, 1e-4, -42.5),
            ("6", 6, 1e-4, 6),
            ("Fraction(1, 2)", 0.5, 1e-9, 0.5),
            ("Decimal('0.5')", 0.5, 1e-9, 0.5),
            ("None or True", "true", 0, True),
        ],
    )
    def test_numbers_are_exact(self, ws, returned, value, tol, report):
        """A number of few digits, e.g. read from a binary file, does not have a low precision."""
        ws.mock()
        plugin = PLUGIN.replace("    return str(", f"    return {returned}, 'line_count'\n    return str(")
        (ws.root / "plug.py").write_text(f"from decimal import Decimal\nfrom fractions import Fraction\n{plugin}")
        ws.config(self.WITH_PLUGIN + f"      n_lines: {{file: results.txt, line_count: {value}, tol: {tol}}}\n")
        assert ws.run("-r", str(ws.report)).rc == ExitCode.OK
        assert ws.load_report()["Inputs"]["input.txt"]["Matches"]["n_lines"]["line_count"] == report

    def test_directory_of_the_test_file(self, ws):
        """A handler can compare an output with a reference file."""
        ws.mock()
        ws.input("ref.txt", "a\nb\nc\nd\ne\nf\n")
        plugin = PLUGIN.replace("count_lines(work_dir, params)", "count_lines(work_dir, params, *, test_dir)")
        plugin = plugin.replace("work_dir / params", "test_dir / params")
        (ws.root / "plug.py").write_text(plugin)
        ws.config(self.WITH_PLUGIN + "      n_lines: {file: ref.txt, line_count: 6}\n")
        assert ws.run().rc == ExitCode.OK

    @pytest.mark.parametrize(
        "handler",
        [
            lambda work_dir, params, test_dir=1: (test_dir, "x"),
            lambda test_dir, params: (params["x"], "x"),
            partial(lambda work_dir, params, test_dir: (test_dir, "x"), test_dir=1),
            wraps(lambda work_dir, params, test_dir: None)(lambda *args: (1, "x")),
        ],
    )
    def test_handler_that_does_not_need_the_directory(self, restore_match_registry, tmp_path, handler):
        register_match_handler(lambda params: "x" in params, handler, keys={"x"}, reference_keys={"x"})
        assert match("m", ChainMap({"x": 1}), tmp_path).passed

    def test_handler_that_changes_the_parameters(self, ws, restore_match_registry):
        """The inputs share them."""

        def handler(work_dir, params):
            params["x"] += 1
            return params["x"], "value"

        register_match_handler(lambda params: "x" in params, handler, keys={"x"}, reference_keys={"value"})
        ws.mock()
        inputs = "Inputs: {a: {File: input.txt}, b: {File: input.txt}}"
        ws.config(f"Name: T\nExecutable: mock.py\nMatches: {{m: {{x: [1, 2], value: [2, 3]}}}}\n{inputs}\n")
        assert ws.run().rc == ExitCode.OK

    def test_handler_without_signature(self, restore_match_registry, tmp_path):
        register_match_handler(lambda params: "x" in params, max, keys={"x"})
        result = match("m", ChainMap({"x": 1}), tmp_path)
        assert "Error in the handler registered by" in result.reason


class TestOutput:
    CONFIG = """
        Name: T
        Executable: mock.py
        Inputs:
          input.txt:
            Matches:
              good: {file: results.txt, grep: Energy, field: 2, value: -42.5}
              group:
                good: {file: results.txt, grep: Energy, field: 2, value: -42.5}
                bad: {file: results.txt, grep: Energy, field: 2, value: VALUE}
          ./input.txt: {Executable: EXECUTABLE}
        """

    def test_quiet(self, ws):
        ws.mock()
        ws.mock(name="fails", exit_code=2, stdout="Oops")
        ws.config(self.CONFIG.replace("VALUE", "-42.5").replace("EXECUTABLE", "mock.py"))
        assert ws.run("-q") == (ExitCode.OK, "", "")
        ws.config(self.CONFIG.replace("VALUE", "-42").replace("EXECUTABLE", "fails"))
        lines = [" ".join(line.split()) for line in ws.run("--quiet").out.splitlines()]
        assert lines == [
            *("***** T *****", "input.txt:", "Matches:", "group", "bad [FAIL]", "-" * 45),
            *("Calculated value : -42.5000", "Reference value : -42", "Difference : 0.5", "Deviation [%] : 1.190476"),
            *("-" * 45, "./input.txt:", "", "=== ./input.txt: failed with exit code 2 ==="),
            *("", "=== STDOUT from ./input.txt ===", "Oops", "=== End STDOUT ==="),
            *("", "=== STDERR from ./input.txt is empty ===", "Execution [FAIL]"),
            *("Test Summary:", "Failed executions : 1", "Total matches : 3", "Failed matches : 1"),
        ]

    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_quiet_with_several_files(self, ws, jobs):
        ws.mock()
        ws.mock({"out": ""}, name="fails", exit_code=2)
        good = ws.config(self.CONFIG.replace("VALUE", "-42.5").replace("EXECUTABLE", "mock.py"), "good.yaml")
        off = ws.config("Name: Off\nEnabled: false\n", "off.yaml")
        args = ["-q", "-j", jobs, "-D", str(ws.bin)]
        assert ws._call(main, [str(good), str(off), *args]) == (ExitCode.OK, "", "")
        ws.config(self.CONFIG.replace("VALUE", "-42.5").replace("EXECUTABLE", "fails"))
        out = ws._call(main, [str(good), str(ws.test_file), *args]).out
        summary = [" ".join(line.split()) for line in out.partition("\nTest files:\n")[2].splitlines()]
        assert summary == [
            f"{ws.test_file} [FAIL]",
            "Total test files : 2",
            "Skipped test files: 0",
            "Failed test files : 1",
        ]

    def test_preserved_directory_shown(self, ws):
        ws.mock()
        ws.matches("a: {file: results.txt, line: 1, field: 2, value: -42.5}")
        assert re.fullmatch(r"\*+ Test \*+\nUsing workdir: .*\n", ws.run("-q", "-p").out)

    @pytest.mark.parametrize(("option", "colors"), [("always", True), ("never", False), ("auto", False)])
    def test_color(self, ws, option, colors):
        ws.mock()
        ws.matches("a: {file: results.txt, line: 1, field: 2, value: -42.5}")
        assert ("\033[32m OK" in ws.run("--color", option).out) == colors

    def test_outputs_of_failed_executions(self, ws):
        ws.executable("#!/bin/sh\nyes 123456789 | head -c 200000; printf 'E\\033\\377' >&2; exit 3\n")
        ws.executable("#!/bin/sh\nrm stdout stderr; mkdir stderr; exit 3\n", "fails")
        ws.config("Name: T\nExecutable: mock.py\nInputs:\n  input.txt:\n  ./input.txt: {Executable: fails}\n")
        junit = ws.root / "junit.xml"
        result = ws.run("--junit", str(junit), "-r", str(ws.report))
        assert result.rc == ExitCode.TEST_FAILURE
        assert "STDOUT from ./input.txt does not exist" in result.out
        assert "STDERR from ./input.txt" not in result.out
        cases = ET.parse(junit).getroot()[0]
        assert [child.tag for child in cases[0]] == ["failure", "system-out", "system-err"]
        assert cases[0][1].text == "... (only the end)\n" + "123456789\n" * 10000
        assert cases[0][2].text == "E\ufffd\ufffd"
        assert [child.tag for child in cases[1]] == ["failure"]
        inputs = ws.load_report()["Inputs"]
        assert [entry["reason"] for entry in inputs.values()] == ["failed with exit code 3"] * 2


class TestNamedInputs:
    def test_same_file_with_other_settings(self, ws):
        ws.executable("#!/bin/sh\ncat $2 > out-$1; ls > files-$1\n")
        ws.config("""
            Name: T
            Executable: mock.py
            Inputs:
              one:
                File: input.txt
                Arguments: ["1"]
                Matches: {a: {file: files-1, grep: input.txt, count: 1}}
              two:
                File: ./input.txt
                Arguments: ["2"]
                Matches: {a: {file: out-2, line: 1, field: 1, value: placeholder}}
            """)
        assert ws.run().rc == ExitCode.OK
        assert "Input file not found" not in ws.run("--check").log

    def test_no_input_file(self, ws):
        ws.executable("#!/bin/sh\necho $#; cat; ls\n")
        matches = "a: {file: stdout, line: [1, 2, -1], field: 1, value: [1, stderr, stdout]}"
        ws.config(f"""
            Name: T
            Executable: mock.py
            InputMethod: none
            Arguments: [x]
            Matches: {{{matches}}}
            Inputs:
              anything:
            """)
        assert ws.run().rc == ExitCode.OK
        (ws.root / "new").mkdir()
        (ws.root / "new" / "mock.py").write_bytes((ws.bin / "mock.py").read_bytes())
        (ws.root / "new" / "mock.py").chmod(0o755)
        assert ws.compare("--streams").rc == ExitCode.OK


class TestConditions:
    CONFIG = """
        Name: T
        Executable: mock.py
        Inputs:
          scf: {File: input.txt, Executable: EXECUTABLE}
          free: {File: input.txt}
          bands: {File: input.txt, DependsOn: [scf]}
          dos: {File: input.txt, DependsOn: [free, bands]}
        """

    @pytest.fixture(autouse=True)
    def programs(self, ws):
        ws.mock()
        ws.mock(name="fails", exit_code=1)
        (ws.root / "new").mkdir()
        ws.mock(name="../new/mock.py")
        ws.mock(name="../new/fails", exit_code=1)

    def test_needed_input_that_failed(self, ws):
        ws.config(self.CONFIG.replace("EXECUTABLE", "fails"))
        junit = ws.root / "junit.xml"
        result = ws.run("-r", str(ws.report), "--junit", str(junit))
        assert result.rc == ExitCode.TEST_FAILURE
        assert "Failed executions :     1" in result.out
        inputs = ws.load_report()["Inputs"]
        reasons = ["Input 'scf', which it needs, failed", "Input 'bands', which it needs, was skipped"]
        assert [inputs[name] for name in ("bands", "dos")] == [{"Execution": "skip", "reason": r} for r in reasons]
        assert inputs["free"]["Execution"] == "pass"
        skipped = ET.parse(junit).getroot().iter("skipped")
        assert [element.get("message") for element in skipped] == reasons
        assert "bands: Input 'scf', which it needs, failed with the baseline: skipping input" in ws.compare().out

    @pytest.mark.parametrize("build", ["bin", "new"])
    def test_builds_where_only_one_fails(self, ws, build):
        """The inputs that need another one run with both builds, unless it fails with the baseline."""
        ws.config(self.CONFIG.replace("EXECUTABLE", "scf.py"))
        ws.mock(name="scf.py", exit_code=build == "bin")
        ws.mock(name="../new/scf.py", exit_code=build == "new")
        result = ws.compare("-r", str(ws.report))
        assert result.rc == ExitCode.TEST_FAILURE
        skipped = "bands: Input 'scf', which it needs, failed with the baseline: skipping input"
        assert (skipped in result.out) == (build == "bin")
        inputs = ["scf", "free"] if build == "bin" else ["scf", "free", "bands", "dos"]
        assert list(ws.load_report()["Inputs"]) == inputs

    def test_needed_inputs_are_not_updated(self, ws):
        ws.mock({"t": "1"})
        old = "{File: input.txt, Matches: {a: {file: t, line: 1, field: 1, value: 5}}}"
        ws.config(f"""
            Name: T
            Executable: mock.py
            Inputs:
              scf: {old}
              bands: {old.replace("}}}", "}}, DependsOn: [scf]}")}
            """)
        ws.update("-R", "-i", "bands")
        inputs = ws.load_config()["Inputs"]
        assert [inputs[name]["Matches"]["a"]["value"] for name in ("scf", "bands")] == [5, 1]

    def test_label_of_a_disabled_test(self, ws, monkeypatch):
        monkeypatch.delenv("X", raising=False)
        text = self.CONFIG.replace("EXECUTABLE", "mock.py").replace("Inputs:", "Labels: [LABEL]\n        Inputs:")
        disabled = text.replace("LABEL", "hdf5").replace("Inputs:", "RequiresEnvironment: [X]\n        Inputs:")
        files = [str(ws.config(disabled, name="a.yaml")), str(ws.config(text, name="b.yaml"))]
        junit = ws.root / "junit.xml"
        result = ws._call(main, [*files, "-D", str(ws.bin), "--label", "hdf5", "--junit", str(junit)])
        assert result.rc == ExitCode.OK
        skipped = [element.get("message") for element in ET.parse(junit).getroot().iter("skipped")]
        assert skipped == ["Test disabled, as the environment variable X is not set", "No input selected"]

    def test_needed_inputs_are_selected(self, ws):
        ws.config(self.CONFIG.replace("EXECUTABLE", "mock.py"))
        ws.run("-r", str(ws.report), "-i", "bands")
        assert list(ws.load_report()["Inputs"]) == ["scf", "bands"]
        ws.run("-r", str(ws.report), "-i", "dos")
        assert list(ws.load_report()["Inputs"]) == ["scf", "free", "bands", "dos"]

    @pytest.mark.parametrize(
        ("condition", "value", "enabled"),
        [("X", None, False), ("X", "", False), ("X", "a", True), ("X=b", "a", False), ("X=b=c", "b=c", True)],
    )
    def test_environment(self, ws, monkeypatch, condition, value, enabled):
        monkeypatch.delenv("X", raising=False)
        if value is not None:
            monkeypatch.setenv("X", value)
        requires = f"RequiresEnvironment: [HOME, {condition}]"
        text = self.CONFIG.replace("EXECUTABLE", "mock.py")
        ws.config(text.replace("Executable: mock.py}", f"Executable: mock.py, {requires}}}"))
        assert ws.run("-r", str(ws.report)).rc == ExitCode.OK
        entry = ws.load_report()["Inputs"]["scf"]
        # The other inputs do not run either, without being failures
        assert ("Execution" in entry) == enabled
        assert (ws.load_report()["Inputs"]["bands"]["Execution"] == "pass") == enabled
        ws.config(text.replace("Inputs:", f"{requires}\n        Inputs:"))
        out = ws.run("-r", str(ws.report)).out
        expected = "set" if "=" not in condition else "'b'"
        message = f"Test disabled, as the environment variable X is not {expected}: skipping test"
        assert (message in out) != enabled
        assert ws.load_report()["Enabled"] == enabled
        assert (message in ws.compare().out) != enabled


class TestNewMatchTypes:
    TABLE = "# t E\n0 1.0 (2.5,\n1, -2.5 (3,\n\n2 0.25 (-1e0,\n"

    @pytest.mark.parametrize(
        ("keys", "calculated"),
        [
            ("aggregate: sum, field: 2", "-1.25"),
            ("aggregate: min, field: 2", "-2.5"),
            ("aggregate: max, field: 2", "1.0"),
            ("aggregate: sum, field: 1", "3"),
            ("aggregate: max, field: -2", "3"),
        ],
    )
    def test_aggregate(self, ws, keys, calculated):
        ws.mock({"t": self.TABLE})
        ws.matches(f"a: {{file: t, {keys}, value: {calculated}}}")
        assert ws.run("-r", str(ws.report)).rc == ExitCode.OK
        [match_report] = ws.load_report()["Inputs"]["input.txt"]["Matches"].values()
        assert str(match_report["value"]) == calculated

    def test_fortran_reference(self, ws):
        ws.mock({"t": self.TABLE})
        ws.matches("a: {file: t, aggregate: max, field: 2, value: 1.0D+00}")
        assert ws.run().rc == ExitCode.OK

    def test_precision_of_a_sum(self, ws):
        """It is that of the value with the fewest digits."""
        ws.mock({"t": "1.001\n1.0\n"})
        ws.matches("a: {file: t, aggregate: sum, field: 1, value: 2.0, tol: 0.01}")
        assert "Effective precision : 0.1" in ws.run().out
        ws.matches("a: {file: t, aggregate: sum, field: 1, value: 2.0, tol: 0.1}")
        assert ws.run().rc == ExitCode.OK

    @pytest.mark.parametrize(
        ("table", "function", "text"),
        [
            ("a 1\n2 3\n", "sum", "Field 1 of line 1 of 't' is not a number: 'a'"),
            ("1\n", "min", "No field 2 in line 1 of 't'"),
            ("# 1\n", "sum", "No values in 't'"),
            ("0 1\n0 NaN\n", "min", "Calculated value : NaN"),
            ("0 inf\n0 -inf\n", "sum", "Calculated value : NaN"),
            ("0 1e1000000\n0 1e2\n", "sum", "0E+1000000"),
        ],
    )
    def test_aggregate_that_fails(self, ws, table, function, text):
        ws.mock({"t": table})
        ws.matches(f"a: {{file: t, aggregate: {function}, field: {1 if 'Field 1' in text else 2}, value: 0}}")
        result = ws.run()
        assert result.rc == ExitCode.TEST_FAILURE
        assert text in result.out

    def test_aggregate_and_inherited_parameters(self, ws):
        ws.mock({"t": "x 1\nx 2\n"})
        children = "all: {value: 3}, n_lines: {grep: x, count: 2}, first: {line: 1, value: 1}"
        ws.matches(f"total: {{file: t, aggregate: sum, field: 2, {children}}}")
        assert ws.run().rc == ExitCode.OK
        ws.matches("a: {file: t, aggregate: sum, field: 2, value: 3, line: 1}")
        assert "'line' of a table has no effect without 'grep' or 'regex'" in ws.run().log

    def test_missing_file(self, ws):
        ws.executable("#!/bin/sh\nmkdir d; touch d/core; ln -s nowhere d/link\n")
        ws.matches("a: {directory: [d, d, d, e], file_is_missing: [core, link, x, core]}")
        result = ws.run("-r", str(ws.report))
        matches = ws.load_report()["Inputs"]["input.txt"]["Matches"]
        assert [entry["status"] for entry in matches.values()] == ["fail", "fail", "pass", "pass"]
        assert "'core' found in 'd'" in result.out
        ws.update("-R")
        assert ws.load_matches()["a"]["file_is_missing"] == ["core", "link", "x", "core"]
        ws.matches("a: {directory: d, file_is_missing: x, from_previous: true}")
        assert "'from_previous' has no effect with 'file_is_missing'" in ws.run().log

    def test_last_field_of_a_table(self, ws):
        ws.mock({"t": "9 1.0\n9 2.0\n"})
        ws.input("ref", "0 1.0\n0 2.0\n")
        ws.matches("a: {file: t, reference_file: ref, field: -1}")
        assert ws.run().rc == ExitCode.OK
        ws.matches("a: {file: t, reference_file: ref, field: -3}")
        assert "No field -3 in line 1, which has 2" in ws.run().out
