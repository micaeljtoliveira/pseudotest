"""End-to-end tests of the known failures."""

import xml.etree.ElementTree as ET

import pytest

from pseudotest.exceptions import ExitCode

OUTPUT = {"out": "energy 1.0\nforce 2.0\n"}
ENERGY = "file: out, grep: energy, field: 2"
FORCE = "file: out, grep: force, field: 2"


def test_match(ws):
    ws.mock(OUTPUT)
    ws.matches(f"energy: {{{ENERGY}, value: 1.5, known_failure: Issue 1}}\nforce: {{{FORCE}, value: 2.0}}")
    result = ws.run(
        "-r", str(ws.report), "--junit", str(ws.root / "junit.xml"), "--preserve-failed", str(ws.root / "p")
    )
    assert result.rc == ExitCode.OK
    assert "energy                                               [KNOWN]\n" in result.out
    assert "Known failure: Issue 1\n        Calculated value : 1.0" in result.out
    assert "Failed matches    :     0\n  Known failures    :     1\n" in result.out
    assert "any more" not in result.out
    assert not (ws.root / "p").exists()

    matches = ws.load_report()["Inputs"]["input.txt"]["Matches"]
    assert (matches["energy"]["status"], matches["energy"]["known_failure"]) == ("known failure", "Issue 1")
    # It runs again, as the key could have been removed
    assert "Known failures" in ws.run("--failed", str(ws.report)).out

    root = ET.parse(ws.root / "junit.xml").getroot()
    [suite] = root
    assert (suite.get("failures"), suite.get("skipped")) == ("0", "1")
    message = "Known failure: Issue 1 (Values differ: 1.0 instead of 1.5)"
    assert root.find(".//skipped").get("message") == message

    assert ws.run("-q").out == ""


def test_match_that_passes(ws):
    ws.mock(OUTPUT)
    ws.matches(f"energy: {{{ENERGY}, value: 1.0, known_failure: Issue 1}}")
    message = "Known failure that does not fail any more: Issue 1 ('energy' of 'input.txt')\n"
    result = ws.run("-r", str(ws.report))
    assert result.rc == ExitCode.OK
    assert message in result.out
    assert ws.load_report()["Inputs"]["input.txt"]["Matches"]["energy"]["status"] == "pass"
    assert ws.run("-q").out == f"***** Test *****\n{message}"


@pytest.mark.parametrize(
    ("energy", "force", "extra", "rc", "message"),
    [
        (1.0, 2.0, "", ExitCode.OK, True),
        (1.5, 2.0, "", ExitCode.OK, False),
        (1.5, 2.5, "", ExitCode.OK, False),
        # Not known to fail for this match
        (1.0, 2.5, ", known_failure: null", ExitCode.TEST_FAILURE, True),
        # For another reason
        (1.0, 2.5, ", known_failure: Issue 2", ExitCode.OK, True),
    ],
)
@pytest.mark.parametrize("group", ["all: {", "Matches"])
def test_group(ws, energy, force, extra, rc, message, group):
    ws.mock(OUTPUT)
    matches = f"energy: {{{ENERGY}, value: {energy}}}, force: {{{FORCE}, value: {force}{extra}}}"
    if group == "Matches":
        ws.config(
            f"Name: T\nExecutable: mock.py\nInputs: {{input.txt: }}\nMatches: {{known_failure: Issue 1, {matches}}}\n"
        )
    else:
        ws.matches(f"all: {{known_failure: Issue 1, {matches}}}")
    result = ws.run()
    assert result.rc == rc
    name = "Matches" if group == "Matches" else "all"
    assert (f"Known failure that does not fail any more: Issue 1 ('{name}' of 'input.txt')" in result.out) == message


def test_elements(ws):
    ws.mock(OUTPUT)
    keys = "file: out, match: [a, b], grep: [energy, force], field: 2, known_failure: [Issue 1, null]"
    ws.matches(f"all: {{{keys}, value: [1.5, 2.0]}}")
    assert ws.run().rc == ExitCode.OK
    ws.matches(f"all: {{{keys}, value: [1.0, 2.5]}}")
    result = ws.run()
    assert result.rc == ExitCode.TEST_FAILURE
    assert "Known failure that does not fail any more: Issue 1 ('a' of 'input.txt')" in result.out


INPUTS = """\
Name: T
Executable: mock.py
Inputs:
  a:
    File: input.txt
    KnownFailure: Issue 1
    Matches: {energy: {file: out, grep: energy, field: 2, value: 1.0}}
  b: {File: input.txt, DependsOn: [a]}
  c: {File: input.txt}
"""


def test_execution(ws):
    ws.executable("#!/bin/sh\necho wrong >&2\n[ -e done ]; code=$?; touch done; exit $code\n")
    ws.config(INPUTS)
    result = ws.run("-x", "-r", str(ws.report), "--junit", str(ws.root / "junit.xml"))
    assert result.rc == ExitCode.OK
    assert "[KNOWN]\n    Known failure: Issue 1" in result.out
    assert "wrong" in result.out
    assert "Input 'a', which it needs, failed" in result.out
    assert "Failed executions :     0" in result.out
    entry = ws.load_report()["Inputs"]["a"]
    assert (entry["Execution"], entry["KnownFailure"]) == ("known failure", "Issue 1")
    assert "Matches" not in entry
    assert ws.load_report()["Inputs"]["c"]["Execution"] == "pass"
    skipped = ET.parse(ws.root / "junit.xml").getroot().find(".//skipped")
    assert skipped.get("message").startswith("Known failure: Issue 1 (")
    ws.config(INPUTS.partition("  b:")[0].replace("mock.py", "fails"))
    ws.mock(name="fails", exit_code=1)
    assert ws.run("-q").out == ""


@pytest.mark.parametrize("value", [1.0, 1.5])
def test_matches_of_an_input(ws, value):
    ws.mock(OUTPUT)
    ws.config(INPUTS.replace("value: 1.0", f"value: {value}"))
    result = ws.run()
    assert result.rc == ExitCode.OK
    assert ("Known failure that does not fail any more: Issue 1 ('a')" in result.out) == (value == 1.0)
    assert ("[KNOWN]" in result.out) == (value != 1.0)


@pytest.mark.parametrize("mode", ["-t", "-r", "-R"])
def test_update(ws, mode):
    ws.mock(OUTPUT | {"table": "3 4\n"})
    ws.input("ref", "1 2\n")
    test_file = ws.matches(
        f"energy: {{{ENERGY}, value: 1.5, known_failure: Issue 1}}\n"
        "table: {file: table, reference_file: ref, known_failure: Issue 2}"
    )
    text = test_file.read_text()
    assert ws.update(mode).rc == ExitCode.OK
    assert test_file.read_text() == text
    assert (ws.root / "ref").read_text() == "1 2\n"


@pytest.mark.parametrize("reason", ["''", "true", "12", "' '"])
def test_invalid_reasons(ws, reason):
    ws.mock(OUTPUT)
    ws.matches(f"energy: {{{ENERGY}, value: 1.5, known_failure: {reason}}}")
    assert "'known_failure' must be a string saying why it fails" in ws.run().log
    ws.config(INPUTS.replace("KnownFailure: Issue 1", f"KnownFailure: {reason}"))
    assert "'KnownFailure' of input 'a' must be a string saying why it fails" in ws.run().log


@pytest.mark.parametrize("anchor", [False, True])
@pytest.mark.parametrize("value", [1.0, 1.5])
def test_shared_match(ws, value, anchor):
    """The key can only be removed once the match passes for all the inputs."""
    ws.executable('#!/bin/sh\ncp "$1" out\n')
    ws.input("a", "energy 1.0\n")
    ws.input("b", f"energy {value}\n")
    match = f"{{{ENERGY}, value: 1.0, known_failure: Issue 1}}"
    inputs = f"{{a: {{Matches: {{x: &x {match}}}}}, b: {{Matches: {{y: {{<<: *x}}}}}}}}"
    if not anchor:
        inputs = f"{{a: , b: }}\nMatches: {{x: {match}}}"
    ws.config(f"Name: T\nExecutable: mock.py\nInputs: {inputs}\n")
    result = ws.run()
    assert result.rc == ExitCode.OK, result.log
    names = "('x' of 'a'; 'y' of 'b')" if anchor else "('x' of 'a', 'b')"
    assert (f"Known failure that does not fail any more: Issue 1 {names}" in result.out) == (value == 1.0)
    assert ("any more" in result.out) == (value == 1.0)


@pytest.mark.parametrize("order", [1, -1])
def test_shared_reference_file(ws, order):
    ws.mock({"table": "3 4\n"})
    ws.input("ref", "1 2\n")
    matches = ["a: {file: table, reference_file: ref, known_failure: Issue 1}", "b: {file: table, reference_file: ref}"]
    ws.matches("\n".join(matches[::order]))
    result = ws.update("-r")
    assert "Not replacing the reference file" in result.log
    assert "as a known failure uses it" in result.log
    assert (ws.root / "ref").read_text() == "1 2\n"
