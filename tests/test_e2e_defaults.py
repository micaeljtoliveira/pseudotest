"""End-to-end tests of the files of 'Defaults'."""

import shutil

import pytest

from pseudotest.cli_run import main
from pseudotest.exceptions import ExitCode

PLUGIN = """\
from pseudotest import register_match_handler
register_match_handler(lambda p: "letters" in p, lambda d, p: (len((d / p["file"]).read_text()), "letters"),
                       keys={"letters"}, reference_keys={"letters"})
"""
TEST = """\
Name: T
Defaults: ../shared/defaults.yaml
Inputs:
  input.txt:
    Matches: {basis: {file: basis, letters: 5}, order: {file: out, grep: b, count: 1}}
"""


@pytest.fixture
def suite(ws):
    """A test in the directory 'tests', whose defaults are in the directory 'shared', with a name that is a pattern."""
    ws.executable('#!/bin/sh\necho "$1 $LEVEL" > out; cat basis > copy; cp copy basis\n')
    ws.input("tests/input.txt")
    ws.input("shared/plug.py", PLUGIN)
    ws.input("shared/basis", "abcd\n")
    ws.input(
        "shared/defaults.yaml",
        "Defaults: more/more.yaml\nExecutable: mock.py\nPlugins: [plug.py]\nExtraFiles: [basis]\nLabels: [slow]\n",
    )
    ws.input("shared/more/more.yaml", "Arguments: [b]\nEnvironment: {LEVEL: 2}\nLabels: [fast]\nx-a: 1\n")
    return ws.config(TEST, "tests/test.yaml")


def test_defaults(ws, suite):
    result = ws.run("--label", "slow", "-r", str(ws.report), test_file=suite)
    assert result.rc == ExitCode.OK, result.out + result.log
    assert ws.load_report()["Executable"] == "mock.py"
    assert "slow" in ws.run("--list", test_file=suite).out
    # The labels of the test file replace all of the default ones, which replace those of their own defaults
    assert ws.run("--label", "fast", test_file=suite).rc == ExitCode.USAGE
    shutil.copytree(ws.bin, ws.root / "new")
    assert ws.compare(test_file=suite).rc == ExitCode.OK


def test_directory(ws, suite):
    result = ws._call(main, [str(ws.root), "-D", str(ws.bin)])
    assert result.rc == ExitCode.OK
    assert "Skipping" not in result.log


def test_own_keys(ws, suite):
    ws.input("tests/basis", "abcde\n")
    ws.config(TEST.replace("letters: 5", "letters: 6") + "ExtraFiles: [basis]\nEnabled: true\n", "tests/test.yaml")
    assert ws.run(test_file=suite).rc == ExitCode.OK
    ws.input("shared/more/more.yaml", "Enabled: false\nArguments: [b]\n")
    assert ws.run(test_file=suite).rc == ExitCode.OK
    ws.config(TEST, "tests/test.yaml")
    assert "Test disabled" in ws.run(test_file=suite).out


def test_update(ws, suite):
    """The defaults are not written to the test file."""
    ws.config(TEST.replace("count: 1", "count: 3"), "tests/test.yaml")
    ws.update("-r", test_file=suite)
    assert suite.read_text() == TEST


@pytest.mark.parametrize(
    "content", ["{Executable: m}\n", "\ufeffExecutable: m\n", '"Executable": m\n', "&a Executable: m\nx-b:\n- c\n"]
)
def test_styles(ws, suite, content):
    ws.input("other/other.yaml", content)
    assert "Skipping" not in ws._call(main, [str(ws.root), "-D", str(ws.bin)]).log


@pytest.mark.parametrize("text", ["Executable: m\n  Name: A\n", "Executable: m\nTimeout: 5\n Inputs: {a: }\n"])
def test_broken_test_file(ws, suite, text):
    """It is not taken for a file of defaults."""
    ws.config(text, "tests/broken.yaml")
    result = ws._call(main, [str(ws.root), "-D", str(ws.bin), "-q"])
    assert result.rc == ExitCode.USAGE
    assert "broken.yaml: Failed to load test file" in result.log


def test_broken_defaults(ws, suite):
    ws.input("other/other.yaml", "Executable: [\n")
    result = ws._call(main, [str(ws.root), "-D", str(ws.bin)])
    assert result.rc == ExitCode.OK
    assert "other.yaml, which is not a test file" in result.log


def test_patterns_in_the_name_of_the_directory(ws, suite):
    (ws.root / "shared").rename(ws.root / "[ab]")
    ws.input(
        "[ab]/defaults.yaml", "Executable: mock.py\nPlugins: [plug.py]\nExtraFiles: ['bas*', 'c[1]']\nArguments: [b]\n"
    )
    ws.input("[ab]/c[1]")
    ws.config(TEST.replace("../shared", "../[ab]"), "tests/test.yaml")
    result = ws.run(test_file=suite)
    assert result.rc == ExitCode.OK, result.out + result.log


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "Defaults file not found"),
        ("- a\n", "must contain a mapping of test parameters"),
        ("Name: A\n", "'Name' can only be in a test file, and not in the defaults file"),
        ("Matches: {}\n", "'Matches' can only be in a test file"),
        ("Timout: 1\n", "Unknown key 'Timout' in defaults file"),
        ("File: a\n", "Unknown key 'File' in defaults file"),
        ("Timeout: -1\n", "'Timeout' of defaults file"),
        ("Defaults: ../tests/test.yaml\n", "which uses them"),
        ("Defaults: defaults.yaml\n", "which uses them"),
    ],
)
def test_invalid(ws, suite, content, message):
    file = ws.root / "shared" / "defaults.yaml"
    if content is None:
        file.unlink()
    else:
        file.write_text(content)
    result = ws.run(test_file=suite)
    assert result.rc == ExitCode.USAGE
    assert message in result.log
