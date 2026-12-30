"""Unit tests of the commands run at the same time."""

import sys

import pytest

from pseudotest.workers import _Processes, run_commands


def test_outcomes_are_in_order():
    outcomes = []
    commands = [[sys.executable, "-c", f"import time; time.sleep({t}); print({t})"] for t in (0.2, 0)]
    run_commands(commands, 2, lambda index, process: outcomes.append((index, process.stdout)))
    assert outcomes == [(0, "0.2\n"), (1, "0\n")]


def test_last_command(tmp_path):
    """Those that are running end, but no other one is started."""
    commands = [["sleep", "0.3"], ["true"], *[["touch", str(tmp_path / "file")]] * 3]
    outcomes = []
    run_commands(commands, 2, lambda index, process: outcomes.append(index), lambda index: index == 1)
    assert outcomes == [0, 1]
    assert list(tmp_path.iterdir()) == []


def test_sizes(tmp_path):
    """The sum of the sizes is limited, and a command that is too large runs alone."""
    code = """if True:
        import sys, pathlib, time
        file = pathlib.Path(sys.argv[1])
        file.touch()
        time.sleep(0.2)
        print(len(list(file.parent.iterdir())))
        file.unlink()
    """
    sizes = [1, 2, 1, 9, 1]
    commands = [[sys.executable, "-c", code, str(tmp_path / str(index))] for index in range(len(sizes))]
    outputs = []
    run_commands(commands, 5, lambda index, process: outputs.append(process.stdout), size=sizes.__getitem__, limit=3)
    assert outputs[3] == "1\n"
    assert max(outputs) <= "2\n"


def test_interruption(tmp_path):
    """The command that is running is stopped, and the next one is not started."""
    last = tmp_path / "last"

    def interrupt(index, process):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_commands([["true"], ["sleep", "30"], ["touch", str(last)]], 1, interrupt)
    assert not last.exists()


def test_nothing_is_started_once_stopped(tmp_path):
    processes = _Processes()
    processes.stop()
    assert processes.run(0, ["touch", str(tmp_path / "file")]) is None
    assert list(tmp_path.iterdir()) == []
