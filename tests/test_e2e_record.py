"""End-to-end tests of ``pseudotest-record``: the record of a baseline, and its check."""

import hashlib
import tomllib

import pytest

from pseudotest import record_main
from pseudotest.exceptions import ExitCode

A, B = "a" * 64, "b" * 64
# Digest that YAML reads as a number without quotes
NUMBER = "1" * 64

REPORT = """\
---
t/one.yaml:
  Name: One
  Inputs:
    '01':
      ExpectedFailure: false
      Exit codes: {{baseline: 0, candidate: 1}}
      Outputs:
        out: {a}
        sub/f.dat: {b}
    in.txt:
      ExpectedFailure: 3
      Exit codes: {{baseline: 3, candidate: 3}}
      Outputs: {{}}
---
t/two.yaml:
  Name: Two
  Inputs: {{}}
"""


@pytest.fixture
def record(ws):
    """Run ``pseudotest-record`` in a workspace with a report, ``report.yaml``."""
    ws.report.write_text(REPORT.format(a=A, b=B))

    def run(command, *args, reports=(ws.report,)):
        return ws._call(record_main, [command, str(ws.root / "r.toml"), *map(str, reports), *args])

    return run


def test_write(ws, record):
    assert record("write", "-k", "commit=12ab", "--key", 'image=a"b\\c=é\x7f').rc == ExitCode.OK
    text = (ws.root / "r.toml").read_text(encoding="utf-8")
    assert text.startswith("# Record of the outputs")
    # The hash is part of the format: a change makes all the existing records invalid
    one = hashlib.sha256(f"01\tout\t{A}\n01\tsub/f.dat\t{B}\n".encode()).hexdigest()
    assert tomllib.loads(text) == {
        "commit": "12ab",
        "image": 'a"b\\c=é\x7f',
        "hashes": {"t/one.yaml": one, "t/two.yaml": hashlib.sha256(b"").hexdigest()},
    }


def test_check(ws, record):
    record("write", "-k", "commit=12ab")
    result = record("check", "-k", "commit=12ab")
    assert result.rc == ExitCode.OK
    assert result.out == "2 test files in the record, 0 differences\n"
    # The values that are not given are not checked
    assert record("check").rc == ExitCode.OK


@pytest.mark.parametrize(
    ("old", "new"), [(A, NUMBER.join("''")), ("sub/f.dat", "f.dat"), ("'01'", "'02'")], ids=["digest", "path", "input"]
)
def test_other_outputs(ws, record, old, new):
    record("write")
    ws.report.write_text(ws.report.read_text().replace(old, new))
    result = record("check")
    assert result.rc == ExitCode.TEST_FAILURE
    assert result.out == "t/one.yaml: different outputs\n2 test files in the record, 1 differences\n"


def test_other_test_files_and_values(ws, record):
    record("write", "-k", "image=old")
    ws.report.write_text(ws.report.read_text().replace("two", "three"))
    result = record("check", "-k", "image=new", "-k", "commit=1")
    assert result.rc == ExitCode.TEST_FAILURE
    assert result.out.splitlines() == [
        "image: 'new' instead of 'old'",
        "commit: not in the record",
        "t/three.yaml: in the reports, but not in the record",
        "t/two.yaml: in the record, but not in the reports",
        "2 test files in the record, 4 differences",
    ]


@pytest.mark.parametrize(
    ("exit_code", "message"),
    [("1", "01 unexpectedly ended with exit code 1 with the baseline"), ("", "01 did not complete with the baseline")],
)
def test_baseline_that_failed(ws, record, exit_code, message):
    """Its outputs can be the same as those of a baseline that works."""
    record("write")
    record_file = ws.root / "r.toml"
    ws.report.write_text(ws.report.read_text().replace("baseline: 0", f"baseline: {exit_code}"))
    result = record("check")
    assert result.rc == ExitCode.TEST_FAILURE
    assert result.out == f"t/one.yaml: {message}\n2 test files in the record, 1 differences\n"
    record_file.unlink()
    result = record("write")
    assert result.rc == ExitCode.TEST_FAILURE
    assert result.out == f"t/one.yaml: {message}\nRecord not written: 1 inputs did not end as expected\n"
    assert not record_file.exists()


def test_several_reports(ws, record):
    """The hashes do not depend on how the test files are spread over the reports."""
    record("write")
    parts = [ws.root / "1.yaml", ws.root / "2.yaml"]
    for part, text in zip(parts, ws.report.read_text().split("---\n")[:0:-1], strict=True):
        part.write_text(text)
    assert record("check", reports=parts).rc == ExitCode.OK


@pytest.mark.parametrize(
    ("report", "message"),
    [
        (None, "Failed to load report"),
        ("a: [", "Failed to load report"),
        ("- a", "is not a report of pseudotest-compare"),
        ("", "The reports have no test file"),
        ("t.yaml: 1", "is not one of pseudotest-compare"),
        ("t.yaml: {Inputs: {a: {Matches: {}}}}", "is not one of pseudotest-compare"),
        ("t.yaml: {Inputs: {a: {Outputs: {f: 12}}}}", "is not one of pseudotest-compare"),
        ("t.yaml: {Inputs: {a: {Outputs: {}}}}", "is not one of pseudotest-compare"),
        ("t.yaml: {Inputs: {}}\n---\nt.yaml: {Inputs: {}}", "'t.yaml' is reported twice"),
    ],
)
def test_invalid_report(ws, record, report, message):
    if report is None:
        ws.report.unlink()
    else:
        ws.report.write_text(report)
    result = record("write")
    assert result.rc == ExitCode.USAGE
    assert message in result.log
    assert not (ws.root / "r.toml").exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "Failed to load record"),
        ("a = ", "Failed to load record"),
        ("a = 'b'", "must have a table 'hashes'"),
        ("hashes = 1", "must have a table 'hashes'"),
        ("[hashes]\nt = 'abc'", "must have a table 'hashes'"),
        ("a = 1\n[hashes]", "The value of 'a'"),
    ],
)
def test_invalid_record(ws, record, content, message):
    if content is not None:
        (ws.root / "r.toml").write_text(content)
    result = record("check")
    assert result.rc == ExitCode.USAGE
    assert message in result.log


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (["commit"], "Invalid value 'commit'"),
        (["a b=1"], "Invalid value 'a b=1'"),
        (["hashes=1"], "Invalid value 'hashes=1'"),
        (["a=1", "a=2"], "'a' is given twice"),
    ],
)
def test_invalid_values(record, values, message):
    result = record("write", *(argument for value in values for argument in ("-k", value)))
    assert result.rc == ExitCode.USAGE
    assert message in result.log


def test_record_that_cannot_be_written(ws, record):
    (ws.root / "r.toml").mkdir()
    assert record("write").rc == ExitCode.RUNTIME


def test_report_of_a_comparison(ws, record):
    """Names that YAML would read as something else are the same in the report and in the record."""
    names = ["1.0", "yes", "null", "a b: c", "é"]
    ws.mock(dict.fromkeys(names, "x"))
    ws.mock(dict.fromkeys(names, "x"), name="../new.py").rename(ws.root / "mock.py")
    ws.config("Name: T\nExecutable: mock.py\nInputs:\n  '1e3':\n", name="1.yaml")
    ws.input("1e3")
    ws.report.unlink()
    result = ws.compare("-r", str(ws.report), "-c", str(ws.root), test_file=ws.root / "1.yaml")
    assert result.rc == ExitCode.OK
    record("write")
    digest = hashlib.sha256(b"x").hexdigest()
    lines = sorted(f"1e3\t{name}\t{digest}\n".encode() for name in names)
    hashes = tomllib.loads((ws.root / "r.toml").read_text(encoding="utf-8"))["hashes"]
    assert list(hashes.values()) == [hashlib.sha256(b"".join(lines)).hexdigest()]
