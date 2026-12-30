"""End-to-end tests of ``pseudotest-compare`` with several test files, one after the other or at the same time."""

import json
import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pseudotest import compare_main
from pseudotest import suite as suite_module
from pseudotest.exceptions import ExitCode
from pseudotest.formatting import Colors

EACH_WAY = pytest.mark.parametrize("jobs", ["1", "2"])


@pytest.fixture
def suite(ws):
    """Write a directory of test files and return a function comparing two builds on it.

    The builds agree on ``a/same.yaml`` and ``c.yml``, not on ``b.yaml``.
    """
    (ws.root / "new").mkdir()
    for name, new in (("same.py", "1"), ("other.py", "2")):
        ws.mock({"f": "1"}, name=name)
        ws.mock({"f": new}, name=f"../new/{name}")
    directory = ws.root / "suite"
    (directory / "a").mkdir(parents=True)
    for path, executable in (("a/same", "same.py"), ("b", "other.py"), ("c", "same.py")):
        name = path.rpartition("/")[2]
        ws.input(f"suite/{path}.in")
        extension = "yml" if name == "c" else "yaml"
        ws.config(f"Name: {name}\nExecutable: {executable}\nInputs:\n  {name}.in:\n", f"suite/{path}.{extension}")

    def compare(*args, files=(directory,)):
        builds = ["-b", str(ws.bin), "-c", str(ws.root / "new")]
        return ws._call(compare_main, [*map(str, files), *builds, *args])

    return compare


# Several documents, which a test file cannot have
REPORT = "a.yaml: {Name: A, Inputs: }\n---\nb.yaml: {Name: B, Inputs: }\n"


@EACH_WAY
def test_directory(ws, suite, jobs):
    result = suite("-j", jobs, "-r", str(ws.report))
    assert result.rc == ExitCode.TEST_FAILURE
    names = ["a/same.yaml", "b.yaml", "c.yml"]
    paths = [str(ws.root / "suite" / name) for name in names]
    assert [path for document in ws.load_report_documents() for path in document] == paths
    # The outputs are in the order of the test files too, and are not mixed
    positions = [result.out.index(f"***** {name} *****") for name in ("same", "b", "c")]
    assert positions == sorted(positions)
    assert "f:1: first of 1 different lines" in result.out
    summary = result.out.partition("Test files:\n")[2]
    assert [line.split()[0] for line in summary.splitlines()[:3]] == paths
    assert "Total test files  :     3" in summary
    assert "Failed test files :     1" in summary
    assert list(ws.work_root.iterdir()) == []


@EACH_WAY
def test_errors_do_not_stop_the_others(ws, suite, jobs):
    files = [ws.root / "missing.yaml", ws.root / "suite" / "c.yml"]
    result = suite("-j", jobs, files=files)
    assert result.rc == ExitCode.USAGE
    assert "***** c *****" in result.out
    assert "Failed test files :     1" in result.out


def test_messages_of_the_workers(ws, suite, capsys):
    files = [ws.root / "missing.yaml", ws.root / "suite" / "c.yml"]
    compare_main([*map(str, files), "-b", str(ws.bin), "-c", str(ws.root / "new"), "-j", "2"])
    assert f"ERROR: {files[0]}: Test file not found: {files[0]}\n" in capsys.readouterr().err


@EACH_WAY
def test_selected_inputs(ws, suite, jobs):
    result = suite("-j", jobs, "-i", "c*")
    assert result.rc == ExitCode.OK
    assert result.out.count("No input selected: skipping test") == 2
    result = suite("-j", jobs, "-i", "d*", "-i", "e")
    assert result.rc == ExitCode.USAGE
    assert "No input matches 'd*' or 'e'" in result.log


def test_file_given_twice(ws, suite):
    assert "Total test files  :     3" in suite(files=[ws.root / "suite", ws.root / "suite" / "b.yaml"]).out


def test_file_given_with_two_paths(ws, suite, monkeypatch):
    monkeypatch.chdir(ws.root)
    result = suite("-r", "report.yaml", files=["./suite/b.yaml", "suite"])
    assert "Total test files  :     3" in result.out
    assert [path for document in ws.load_report_documents() for path in document][0] == "suite/b.yaml"


def test_other_files_of_a_directory(ws, suite):
    """Only the files that are meant as test files are run, with their mistakes."""
    hidden = [".hidden.yaml", ".git/test.yaml", "a/.b/c/test.yaml"]
    others = ["masks.yaml", "list.yml", "empty.yaml", "nested.yaml", "report.yaml", "typo.yaml"]
    for name in hidden:
        ws.input(f"suite/{name}", "Name: Hidden\n")
    for name, content in zip(
        others, ["masks: []\n", "- Name\n", "", "a: {Name: b}\n", REPORT, "Executable: x\nTimout: 1\n"], strict=True
    ):
        ws.input(f"suite/{name}", content)
    for name, content in [
        ("no_name.yaml", "Executable: x\nInputs: {a: }\n"),
        (
            "defaults.yaml",
            "---\n# Shared\nExecutable: x\nx-energy: &e\n  tol: 1\nLabels:\n- a\nEnvironment: {\n  A: b\n}\n",
        ),
        ("quotes.yaml", '"Inputs": {}\n'),
        ("bad.yaml", "Name: [\n"),
        ("flow.yaml", "{Name: A}\n"),
    ]:
        ws.input(f"suite/{name}", content)
    (ws.root / "suite" / "latin.yaml").write_bytes(b"x: \xe9\n")
    result = suite()
    names = ["a/same.yaml", "b.yaml", "bad.yaml", "c.yml", "flow.yaml", "latin.yaml", "no_name.yaml", "quotes.yaml"]
    listed = result.out.partition("\nTest files:\n")[2].splitlines()[: len(names) + 1]
    assert [Path(line.split()[0]).relative_to(ws.root / "suite").as_posix() for line in listed[:-1]] == names
    assert listed[-1].split() == ["Total", "test", "files", ":", "8"]
    assert result.rc == ExitCode.USAGE
    for name in others:
        assert f"Skipping {ws.root / 'suite' / name}, which is not a test file" in result.log
    assert result.log.count("Skipping") == len(others)

    masks = ws.root / "suite" / "masks.yaml"
    for files in ([ws.root / "suite", masks], [masks, ws.root / "suite"]):
        log = suite(files=files).log
        assert f"Skipping {masks}" not in log
        assert f"{masks}: Test file {masks} has no" in log


def test_hidden_directory_given(ws):
    """Only the names under the directory count."""
    ws.mock()
    ws.input(".ci/input.txt")
    ws.config("Name: T\nExecutable: mock.py\nInputs: {input.txt: }\n", ".ci/test.yaml")
    assert ws.run(test_file=ws.root / ".ci").rc == ExitCode.OK


def test_directory_without_test_files(ws, suite):
    result = suite(files=[ws.bin])
    assert result.rc == ExitCode.USAGE
    assert f"No test file in directory: {ws.bin}" in result.log


@pytest.mark.parametrize("bound", [True, False])
def test_one_job_per_available_processor(suite, monkeypatch, bound):
    """A batch system can bind the command to some of the processors, except on macOS."""
    jobs = []
    monkeypatch.setattr(suite_module, "run_commands", lambda commands, number, *options: jobs.append(number))
    monkeypatch.setattr(os, "cpu_count", lambda: 5)
    if bound:
        monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {2, 7}, raising=False)
    else:
        monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    suite("-j", "0")
    assert jobs == [2 if bound else 5]


@EACH_WAY
def test_report_that_cannot_be_written(ws, suite, jobs):
    """It is an error before anything runs, as the results would be lost."""
    result = suite("-j", jobs, "-r", str(ws.root / "missing" / "report.yaml"))
    assert result.rc == ExitCode.RUNTIME
    assert "Cannot write" in result.log
    assert result.out == ""


def test_many_files(ws, suite, monkeypatch):
    """The list of the test files is longer than what a system accepts as an argument."""
    monkeypatch.setattr(suite_module, "_WORKER", ["true"])
    files = [ws.root / ("x" * 200) / f"{index}.yaml" for index in range(600)]
    result = suite("-j", "2", files=files)
    assert result.log.count("its process ended with code 0") == len(files)


def test_colors_of_the_workers(suite, monkeypatch):
    monkeypatch.setattr(suite_module, "Colors", lambda enabled: Colors(enabled=True))
    assert suite("-j", "2").out.count("[\033[32m OK \033[0m]") == 4


@pytest.mark.parametrize("jobs", ["-1", "x"])
def test_invalid_jobs(suite, capsys, jobs):
    with pytest.raises(SystemExit) as exit_info:
        suite(f"-j{jobs}")
    assert exit_info.value.code == ExitCode.USAGE
    assert f"'{jobs}' is not a positive integer or 0" in capsys.readouterr().err


def test_worker(ws, suite, tmp_path):
    """The program of a worker, which the other tests only run in another process."""
    path = str(ws.root / "suite" / "c.yml")
    options = {
        "baseline": str(ws.bin),
        "candidate": str(ws.root / "new"),
        "masks": None,
        "preserve": False,
        "timeout": 10,
        "report": None,
        "inputs": [],
        "streams": False,
        "verbose": 0,
        "timeout_factor": 1,
        "junit": None,
        "quiet": False,
        "labels": [],
        "excluded_labels": [],
        "fail_fast": False,
        "preserve_failed": None,
    }
    (tmp_path / "options").write_text(json.dumps(options))
    files = [str(tmp_path / name) for name in ("options", "outcome")]
    suite_module.run_worker("pseudotest.cli_compare:compare_builds", path, files[0], "false", files[1])
    outcome = json.loads((tmp_path / "outcome").read_text())
    assert outcome.pop("durations")["c.in"] > 0
    expected = {"exit_code": 0, "inputs": 1, "error": None, "suite": None, "skipped": False}
    expected["skip_reason"] = None
    assert outcome == {"path": path, **expected}


@EACH_WAY
def test_fail_fast(ws, suite, jobs):
    result = suite("-x", "-j", jobs, "--junit", str(ws.root / "junit.xml"), "--durations", "9")
    assert result.rc == ExitCode.TEST_FAILURE
    # The two processes start with the first two test files
    if jobs == "1":
        assert result.out.count("[SKIP]") == 1
        assert result.out.count("c.in") == 0
        assert ET.parse(ws.root / "junit.xml").find(".//skipped").get("message") == "Stopped after a failure"
    assert "b.yaml: b.in" in result.out.partition("Slowest inputs:")[2]


def test_fail_fast_inside_a_test_file(ws, suite):
    ws.input("d.in")
    path = ws.config("Name: D\nExecutable: other.py\nInputs:\n  d.in:\n  input.txt:\n", "d.yaml")
    result = suite("--fail-fast", files=[path])
    assert "input.txt: Stopped after a failure: skipping input" in result.out
    assert "Total inputs       :     1" in result.out


def test_worker_that_stops(suite, monkeypatch):
    monkeypatch.setattr(suite_module, "_WORKER", [sys.executable, "-c", "raise SystemExit(7)"])
    result = suite("-j", "2")
    assert result.rc == ExitCode.INTERNAL
    assert result.log.count("its process ended with code 7") == 3


@EACH_WAY
def test_junit(ws, suite, jobs):
    ws.executable("#!/bin/sh\nexit 1\n", "fails")
    ws.executable("#!/bin/sh\nexit 1\n", "../new/fails")
    ws.config("Name: D\nExecutable: fails\nInputs:\n  ../input.txt:\n", "suite/d.yaml")
    ws.config("Name: E\nEnabled: false\n", "suite/e.yaml")
    junit = ws.root / "junit.xml"
    assert suite("-j", jobs, "--junit", str(junit)).rc == ExitCode.TEST_FAILURE
    suites = ET.parse(junit).getroot()
    counts = [[suite.get(key) for key in ("tests", "failures", "skipped")] for suite in suites]
    assert counts == [["1", "0", "0"], ["1", "1", "0"], ["1", "0", "0"], ["2", "1", "0"], ["1", "0", "1"]]
    case = suites[1][0]
    assert case.get("classname") == f"{ws.root}/suite/b.yaml.b.in"
    assert float(case.get("time")) > 0
    assert case[0].get("message") == "f:1: first of 1 different lines"
    assert case[0].text.splitlines()[1:] == ["  baseline  : '1'", "  candidate : '2'"]
    assert "No input ran successfully" in suites[3][1][0].get("message")


def test_timeout_factor(ws, suite):
    ws.mock({"f": "1"}, name="same.py", sleep=30)
    result = suite("--timeout-factor", "0.001", files=[ws.root / "suite" / "c.yml"])
    assert "baseline timed out after 0.6 s" in result.out


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_request_to_end_stops_the_workers(ws, number):
    """The executables that are running are stopped, and the other test files are not run."""
    (ws.root / "new").mkdir()
    for directory in ("", "../new/"):
        ws.executable("#!/bin/sh\necho $$ > ../../$$.pid\nexec sleep 30\n", f"{directory}mock.py")
    for index in range(4):
        ws.config("Name: T\nExecutable: mock.py\nInputs:\n  input.txt:\n", f"suite{index}.yaml")
    command = [sys.executable, "-c", "import sys; from pseudotest import compare_main; sys.exit(compare_main())"]
    files = [str(ws.root / f"suite{index}.yaml") for index in range(4)]
    process = subprocess.Popen(
        [*command, *files, "-b", str(ws.bin), "-c", str(ws.root / "new"), "-j", "2"],
        env=os.environ | {"TMPDIR": str(ws.work_root)},
        stdout=subprocess.DEVNULL,
    )

    def pids():
        return [text for file in ws.work_root.glob("*.pid") if (text := file.read_text())]

    while len(pids()) < 2:
        time.sleep(0.02)
    process.send_signal(number)
    assert process.wait(20) == 128 + number
    assert len(pids()) == 2
    assert [path for path in ws.work_root.iterdir() if path.suffix != ".pid"] == []
    for pid in pids():
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)


def test_quiet(ws, suite):
    """A warning is shown with the name of its input."""
    ws.executable("#!/bin/sh\nexit 1\n", "fails")
    ws.executable("#!/bin/sh\nexit 1\n", "../new/fails")
    ws.config("Name: D\nExecutable: same.py\nInputs:\n  c.in:\n  a/same.in: {Executable: fails}\n", "suite/d.yaml")
    files = [ws.root / "suite" / name for name in ("c.yml", "d.yaml")]
    result = suite("-q", files=files)
    assert result.rc == ExitCode.OK
    assert [" ".join(line.split()) for line in result.out.splitlines()] == [
        *("***** D *****", "a/same.in [ OK ]"),
        "Warning: unexpectedly failed (exit code 1) with both builds",
    ]
    assert "Different inputs : 1" in " ".join(suite("-q").out.split())
