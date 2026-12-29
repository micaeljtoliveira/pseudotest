"""End-to-end tests of ``pseudotest-compare`` with several test files, one after the other or at the same time."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from pseudotest import cli_compare, compare_main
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


def test_directory_without_test_files(ws, suite):
    result = suite(files=[ws.bin])
    assert result.rc == ExitCode.USAGE
    assert f"No YAML file in directory: {ws.bin}" in result.log


@pytest.mark.parametrize("bound", [True, False])
def test_one_job_per_available_processor(suite, monkeypatch, bound):
    """A batch system can bind the command to some of the processors, except on macOS."""
    jobs = []
    monkeypatch.setattr(cli_compare, "run_commands", lambda commands, number, on_end: jobs.append(number))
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
    monkeypatch.setattr(cli_compare, "_WORKER", ["true"])
    files = [ws.root / ("x" * 200) / f"{index}.yaml" for index in range(600)]
    result = suite("-j", "2", files=files)
    assert result.log.count("its process ended with code 0") == len(files)


def test_colors_of_the_workers(suite, monkeypatch):
    monkeypatch.setattr(cli_compare, "Colors", lambda: Colors(enabled=True))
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
    }
    cli_compare.run_worker(path, json.dumps(options), "false", str(tmp_path / "outcome"))
    assert json.loads((tmp_path / "outcome").read_text()) == {"path": path, "exit_code": 0, "inputs": 1}


def test_worker_that_stops(suite, monkeypatch):
    monkeypatch.setattr(cli_compare, "_WORKER", [sys.executable, "-c", "raise SystemExit(7)"])
    result = suite("-j", "2")
    assert result.rc == ExitCode.INTERNAL
    assert result.log.count("its process ended with code 7") == 3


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
