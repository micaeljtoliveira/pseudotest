"""End-to-end tests of the tolerance factor, of the processors used by the jobs, and of the directories of failures."""

import os
import re
from pathlib import Path

import pytest

from pseudotest import UsageError, main
from pseudotest import suite as suite_module
from pseudotest.exceptions import ExitCode, ExtractionError
from pseudotest.executor import FailedDirectory
from pseudotest.matchers import register_match_handler


class TestToleranceFactor:
    MATCHES = """
        abs: {file: log, line: 1, field: 1, value: 1.0, tol: 0.1}
        rel: {file: log, line: 1, field: 2, value: 2.0, rtol: 0.05}
        table: {file: table, reference_file: reference, field_tol: {1: 0.1}, tol: 0.05}
    """

    @pytest.fixture(autouse=True)
    def files(self, ws):
        # 0.1 * 3 is larger than 0.3 in double precision, but not the difference
        ws.mock({"log": "1.30 2.30\n", "table": "1.30 2.15\n"})
        ws.input("reference", "1.00 2.00\n")
        ws.matches(self.MATCHES)

    @pytest.mark.parametrize(("factor", "failed"), [("1", 3), ("2.9", 3), ("3", 0)])
    def test_all_the_tolerances(self, ws, factor, failed):
        result = ws.run("--tolerance-factor", factor, "-r", str(ws.report))
        assert f"Failed matches    : {failed:5}" in result.out
        report = ws.load_report()
        assert report.get("Tolerance factor", 1) == float(factor)
        # As in the test file
        assert report["Inputs"]["input.txt"]["Matches"]["abs"]["tol"] == 0.1

    def test_tolerance_shown(self, ws):
        assert re.search(r"Tolerance +: 0\.2\b", ws.run("--tolerance-factor", "2").out)

    def test_registered_type(self, ws, restore_match_registry):
        def handler(work_dir, params):
            raise ExtractionError(f"tol is {params['tol']}", "value")

        register_match_handler(lambda params: "kind" in params, handler, keys={"kind", "value"})
        ws.matches("a: {kind: x, value: 1, tol: 0.1}")
        assert "tol is 0.3" in ws.run("--tolerance-factor", "3").out

    def test_cancelled_tolerance(self, ws):
        ws.matches("group: {tol: 0.1, a: {file: log, line: 1, field: 1, value: 1.3, tol: null}}")
        assert ws.run("--tolerance-factor", "3").rc == ExitCode.OK


class TestMaxProcessors:
    @pytest.fixture
    def sizes(self, monkeypatch):
        """Record the options of the workers instead of running them."""
        calls = []
        monkeypatch.setattr(suite_module, "run_commands", lambda *args: calls.append(args[-2:]))
        return calls

    def run(self, ws, *options):
        config = "Name: T\nExecutable: mock.py\nLabels: [{}]\n{}\nInputs: {}\n"
        inputs = "{a.in: {Processors: 4}, b.in: {Processors: 8, Enabled: false}, c.in: {Processors: 3}, d.in: }"
        for name, label, top in [("a", "x", "Processors: 2"), ("b", "y", ""), ("c", "x", "Enabled: false")]:
            ws.config(config.format(label, top, inputs), f"{name}.yaml")
        ws.config("Name: Bad\nInputs: 1\n", "d.yaml")
        files = [str(ws.root / f"{name}.yaml") for name in "abcd"]
        ws._call(main, [*files, "-D", str(ws.bin), "-j", "2", *options])

    def test_sizes(self, ws, sizes, monkeypatch):
        monkeypatch.setenv("MPIEXEC", "mpirun")
        self.run(ws, "--max-processors", "16")
        self.run(ws, "--max-processors", "16", "--label", "x", "-i", "[bcd].in")
        self.run(ws)
        assert sizes == [([4, 4, 1, 1], 16), ([3, 1, 1, 1], 16), ([1, 1, 1, 1], float("inf"))]

    def test_without_launcher(self, ws, sizes, monkeypatch):
        monkeypatch.delenv("MPIEXEC", raising=False)
        self.run(ws, "--max-processors", "16")
        assert sizes == [([1, 1, 1, 1], 16)]


class TestPreserveFailed:
    MATCH = "e: {file: results.txt, grep: Energy, field: 2, value: -42.5}"

    @pytest.fixture(autouse=True)
    def current_directory(self, ws, monkeypatch):
        ws.mock()
        monkeypatch.chdir(ws.root)

    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_failures_only(self, ws, jobs):
        ws.matches(self.MATCH)
        ws.input("a/input.txt")
        text = "Name: T\nExecutable: {}\nInputs: {{input.txt: }}\n"
        ws.mock({"d/file": ""}, name="fails", exit_code=1)
        ws.config(text.format("fails"), "a/bad.yaml")
        # Left by an earlier run
        ws.input("kept/a/bad.yaml/old")
        ws.input("kept/other")
        options = ["-D", str(ws.bin), "--preserve-failed", "kept", "-j", jobs]
        result = ws._call(main, ["test.yaml", "./a/bad.yaml", *options])
        assert "Working directory of the failure: kept/a/bad.yaml" in result.out
        files = {path.relative_to("kept").as_posix() for path in Path("kept").rglob("*") if path.is_file()}
        assert files == {"other", "a/bad.yaml/d/file", "a/bad.yaml/stdout", "a/bad.yaml/stderr"}
        assert list(ws.work_root.iterdir()) == []

    def test_comparison(self, ws):
        (ws.root / "new").mkdir()
        ws.mock({"f": "2"}, name="../new/mock.py")
        ws.matches(self.MATCH)
        assert ws.compare("--preserve-failed", str(ws.root / "kept"), test_file=Path("test.yaml")).rc == 1
        assert (ws.root / "kept" / "test.yaml" / "candidate" / "f").read_text() == "2"

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("a/t.yaml", "a/t.yaml"),
            ("../t.yaml", "__/t.yaml"),
            ("{root}/b/t.yaml", "b/t.yaml"),
            ("/x/t.yaml", "x/t.yaml"),
        ],
    )
    def test_place(self, ws, path, expected):
        place = FailedDirectory(ws.root / "kept", Path(path.format(root=ws.root)))
        assert place.path == ws.root / "kept" / expected

    def test_invalid_directory(self, ws, monkeypatch):
        """The test file itself is never replaced."""
        ws.matches(self.MATCH)
        for directory in (".", "input.txt"):
            result = ws.run("--preserve-failed", directory, test_file=Path("test.yaml"))
            assert result.rc == ExitCode.RUNTIME
            assert "is not a directory" in result.log
        monkeypatch.setattr(os, "access", lambda path, mode: False)
        with pytest.raises(Exception, match="Permission denied") as error:
            FailedDirectory(Path("kept"), Path("test.yaml"))
        assert not isinstance(error.value, UsageError)

    def test_files_that_cannot_be_moved(self, ws, monkeypatch):
        def fail(*args):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("shutil.move", fail)
        ws.matches("e: {file: results.txt, grep: Energy, field: 2, value: 1.0}")
        result = ws.run("--preserve-failed", "kept", test_file=Path("test.yaml"))
        assert result.rc == ExitCode.TEST_FAILURE
        assert "Cannot keep all the files of the working directory in kept/test.yaml" in result.log
