"""Unit tests for pseudotest.cli_run and pseudotest.__init__."""

import logging
import os
import runpy
import signal
import sys
from contextlib import nullcontext
from unittest.mock import patch

import pytest

import pseudotest
import pseudotest.cli_run
from pseudotest.cli_common import handle_errors, setup_logging
from pseudotest.exceptions import ExitCode, UsageError


class TestMain:
    def test_arguments_passed_to_runner(self):
        """pseudotest.main() is the pseudotest command."""
        with patch.object(pseudotest.cli_run, "PseudoTestRunner") as runner_class:
            runner_class.return_value.run.return_value.exit_code = ExitCode.OK
            args = ["test.yaml", "-D", "bin", "--preserve", "--timeout", "5", "--report", "report.yaml"]
            assert pseudotest.main(args) == ExitCode.OK
        runner_class.return_value.run.assert_called_once_with(
            "test.yaml",
            "bin",
            preserve_workdir=True,
            timeout=5,
            report_file="report.yaml",
            update_mode=None,
            update_output=None,
            inputs=[],
            check_only=False,
            labels=[],
            dry_run=False,
            excluded_labels=[],
            passed_inputs=[],
            fail_fast=False,
            matches=[],
            tolerance_factor=1,
            preserve_failed=None,
        )

    def test_short_options(self):
        with patch.object(pseudotest.cli_run, "PseudoTestRunner") as runner_class:
            runner_class.return_value.run.return_value.exit_code = ExitCode.OK
            assert pseudotest.main(["test.yaml", "-p", "-t", "5", "-r", "report.yaml"]) == ExitCode.OK
        kwargs = runner_class.return_value.run.call_args.kwargs
        assert (kwargs["preserve_workdir"], kwargs["timeout"], kwargs["report_file"]) == (True, 5, "report.yaml")

    def test_defaults(self):
        with patch.object(pseudotest.cli_run, "PseudoTestRunner") as runner_class:
            runner_class.return_value.run.return_value.exit_code = ExitCode.TEST_FAILURE
            assert pseudotest.main(["test.yaml"]) == ExitCode.TEST_FAILURE
        runner_class.return_value.run.assert_called_once_with(
            "test.yaml",
            None,
            preserve_workdir=False,
            timeout=600,
            report_file=None,
            update_mode=None,
            update_output=None,
            inputs=[],
            check_only=False,
            labels=[],
            dry_run=False,
            excluded_labels=[],
            passed_inputs=[],
            fail_fast=False,
            matches=[],
            tolerance_factor=1,
            preserve_failed=None,
        )


class TestSetupLogging:
    @pytest.mark.parametrize(
        ("verbosity", "level"), [(0, logging.WARNING), (1, logging.INFO), (2, logging.DEBUG), (3, logging.DEBUG)]
    )
    def test_level(self, verbosity, level):
        with patch.object(logging, "basicConfig") as basic_config:
            setup_logging(verbosity)
        assert basic_config.call_args.kwargs["level"] == level


class TestHandleErrors:
    """Exceptions raised while running the tests are turned into exit codes."""

    def test_usage_error_returns_its_exit_code(self, caplog):
        def run():
            raise UsageError("Test file not found: missing.yaml")

        assert handle_errors(run, verbosity_level=0) == ExitCode.USAGE
        assert "Test file not found: missing.yaml" in caplog.text

    def test_unexpected_error_is_internal(self, caplog, capsys):
        def run():
            raise KeyError("boom")

        assert handle_errors(run, verbosity_level=0) == ExitCode.INTERNAL
        assert "internal error" in caplog.text
        assert "use -vv" in caplog.text
        assert "Traceback" not in capsys.readouterr().err

    def test_traceback_shown_with_vv(self, capsys):
        def run():
            raise KeyError("boom")

        assert handle_errors(run, verbosity_level=2) == ExitCode.INTERNAL
        assert "Traceback" in capsys.readouterr().err

    @pytest.mark.parametrize(("handler", "stopped"), [(signal.SIG_DFL, True), (signal.SIG_IGN, False)])
    def test_request_to_end(self, handler, stopped):
        """The command ends with the code of the signal, unless the signal is ignored, e.g. by nohup."""
        previous = signal.signal(signal.SIGHUP, handler)
        try:
            with pytest.raises(SystemExit) if stopped else nullcontext() as exit_info:
                assert handle_errors(lambda: signal.raise_signal(signal.SIGHUP) or 0, 0) == ExitCode.OK
            assert not stopped or exit_info.value.code == 128 + signal.SIGHUP
            assert signal.getsignal(signal.SIGHUP) == handler
        finally:
            signal.signal(signal.SIGHUP, previous)

    def test_output_that_nobody_reads(self, monkeypatch, caplog):
        """The command ends without a message, with the code of the signal that ends the other commands."""
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end, "w") as stdout:
            monkeypatch.setattr(sys, "stdout", stdout)
            with pytest.raises(SystemExit) as exit_info:
                handle_errors(lambda: print("text", flush=True) or 0, 0)
        assert (exit_info.value.code, caplog.text) == (128 + signal.SIGPIPE, "")

    def test_main_reports_missing_test_file(self, tmp_path, caplog):
        assert pseudotest.main([str(tmp_path / "missing.yaml")]) == ExitCode.USAGE
        assert "Test file not found" in caplog.text


def test_python_m_pseudotest(tmp_path, monkeypatch):
    """python -m pseudotest runs the pseudotest command."""
    monkeypatch.setattr(sys, "argv", ["pseudotest", str(tmp_path / "missing.yaml")])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("pseudotest", run_name="__main__")
    assert exit_info.value.code == ExitCode.USAGE


@pytest.mark.parametrize(
    ("entry_point", "prog"), [(pseudotest.main, "pseudotest"), (pseudotest.update_main, "pseudotest-update")]
)
def test_version(entry_point, prog, capsys):
    with pytest.raises(SystemExit) as exit_info:
        entry_point(["--version"])
    assert exit_info.value.code == ExitCode.OK
    assert capsys.readouterr().out == f"{prog} {pseudotest.__version__}\n"


def test_public_api():
    """The public API is exported by the package."""
    for name in [
        "PseudoTestRunner",
        "RunSummary",
        "InputResult",
        "MatchResult",
        "UpdateMode",
        "register_match_handler",
        "ExtractionError",
        "UsageError",
    ]:
        assert name in pseudotest.__all__
        assert hasattr(pseudotest, name)


class TestInterruption:
    def test_one_line(self, caplog):
        def interrupt():
            raise KeyboardInterrupt

        with pytest.raises(SystemExit) as exit_info:
            handle_errors(interrupt, 0)
        assert exit_info.value.code == 130
        assert [record.message for record in caplog.records] == ["Interrupted"]

    def test_unexpected_exit(self, caplog):
        """Nothing else calls sys.exit, except for the predicate of a plugin."""
        assert handle_errors(lambda: sys.exit(0), 0) == ExitCode.INTERNAL
        assert "unexpected exit with code 0" in caplog.text


def test_junit_path_is_checked_first(tmp_path, caplog):
    with patch.object(pseudotest.cli_run, "PseudoTestRunner") as runner_class:
        assert pseudotest.main(["test.yaml", "--junit", str(tmp_path)]) == ExitCode.RUNTIME
    runner_class.assert_not_called()
    assert "Is a directory" in caplog.text
