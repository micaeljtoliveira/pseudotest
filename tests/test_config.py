"""Unit tests for pseudotest.config."""

from collections import ChainMap
from contextlib import nullcontext
from pathlib import Path

import pytest

from pseudotest.config import TestConfig, broadcast_params, check_writable, write_file
from pseudotest.exceptions import CliError, ExitCode, UsageError


class TestConfigErrors:
    def test_missing_test_file(self):
        tc = TestConfig()
        with pytest.raises(UsageError, match="Test file not found"):
            tc.load(Path("/tmp/surely_does_not_exist_12345.yaml"))

    def test_invalid_yaml(self, tmp_path):
        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text(":\n  - :\n    :\n  bad: [unbalanced")
        tc = TestConfig()
        with pytest.raises(UsageError, match="Failed to load test file"):
            tc.load(bad_yaml)

    def test_broadcast_mismatched_lengths(self):
        params = ChainMap({"a": [1, 2, 3], "b": [4, 5]})
        with pytest.raises(UsageError, match="same length"):
            broadcast_params(params)

    def test_broadcast_empty_lists(self):
        with pytest.raises(UsageError, match="cannot be empty"):
            broadcast_params(ChainMap({"a": [], "b": []}))


class TestLoadValidation:
    @pytest.mark.parametrize(
        ("content", "message"),
        [
            ("", "must contain a mapping"),
            ("- a\n- b\n", "must contain a mapping"),
            ("Executable: a.x\nInputs: {}\n", "has no 'Name'"),
            ("Name: t\nInputs: [a.inp]\n", "'Inputs' of test file .* must be a mapping"),
            ("Name: t\nExecutible: a.x\n", "Unknown key 'Executible'"),
            ("Name: t\nEnabled: no\n", "'Enabled' of test file .* must be true or false"),
        ],
    )
    def test_invalid_test_file(self, tmp_path, content, message):
        test_file = tmp_path / "test.yaml"
        test_file.write_text(content)
        with pytest.raises(UsageError, match=message):
            TestConfig().load(test_file)

    @pytest.mark.parametrize(
        ("content", "message"),
        [
            ("Name: t\n", "no 'Inputs'"),
            ("Name: t\nInputs: {}\n", "no 'Inputs'"),
            ("Name: t\nInputs:\n  1:\n", "The name of input '1' must be a string"),
            # A default placed under Inputs would be run as an input
            ("Name: t\nInputs:\n  ExpectedFailure: true\n  a.inp: {}\n", "input 'ExpectedFailure' must be a mapping"),
        ],
    )
    def test_invalid_inputs(self, tmp_path, content, message):
        test_file = tmp_path / "test.yaml"
        test_file.write_text(content)
        tc = TestConfig()
        tc.load(test_file)
        with pytest.raises(UsageError, match=message):
            tc.validate()

    @pytest.mark.parametrize(
        ("parameter", "message"),
        [
            ("Matchs: {}", "Unknown key 'Matchs' in input 'a.inp'"),
            ("Plugins: [a.py]", "Unknown key 'Plugins' in input 'a.inp'"),
            ("ExpectedFailure: 0", "'ExpectedFailure' of input 'a.inp' must be true, false or an exit code"),
            ("Timeout: 0", "'Timeout' of input 'a.inp' must be a positive number"),
            ("Arguments: --fast", "'Arguments' of input 'a.inp' must be a list"),
            ("Arguments: [1.5]", "'Arguments' of input 'a.inp' must be a list of strings or integers"),
            ("Environment: {A: 1.5}", "'Environment' of input 'a.inp' must be a mapping of variables"),
            ("Environment: {A=B: c}", "'Environment' of input 'a.inp' must be a mapping of variables"),
            ("ExpectedFailure: no", "'ExpectedFailure' of input 'a.inp' must be true, false or"),
            ("ExtraFiles:", "'ExtraFiles' of input 'a.inp' must be a list"),
            ("ExtraFiles: a.dat", "'ExtraFiles' of input 'a.inp' must be a list"),
            ("RenameTo: sub/inp", "'RenameTo' of input 'a.inp' must be a file name"),
            ("Processors: 0", "'Processors' of input 'a.inp' must be a positive integer"),
            ("Executable: 5", "'Executable' of input 'a.inp' must be the name of a file"),
            ("InputMethod: foobar", "must be one of argument, stdin, rename, none"),
            ("InputMethod: rename", "has no 'RenameTo'"),
            ("{InputMethod: none, File: a.txt}", "'File' of input 'a.inp' has no effect with InputMethod 'none'"),
            ("DependsOn: [b.inp]", "'DependsOn' of input 'a.inp': no input 'b.inp' comes before it"),
            ("DependsOn: [a.inp]", "'DependsOn' of input 'a.inp': no input 'a.inp' comes before it"),
            ("DependsOn: b.inp", "'DependsOn' of input 'a.inp' must be a list of names of inputs"),
            ("RequiresEnvironment: [=a]", "'RequiresEnvironment' of input 'a.inp' must be a list of environment"),
            ("Labels: [fast]", "Unknown key 'Labels' in input 'a.inp'"),
        ],
    )
    def test_invalid_input_parameter(self, tmp_path, parameter, message):
        test_file = tmp_path / "test.yaml"
        test_file.write_text(f"Name: t\nInputs:\n  a.inp:\n    {parameter}\n")
        test_config = TestConfig()
        test_config.load(test_file)
        with pytest.raises(UsageError, match=message):
            test_config.validate()

    def test_input_without_parameters_uses_top_level_scope(self, tmp_path):
        test_file = tmp_path / "test.yaml"
        test_file.write_text("Name: t\nExecutable: a.x\nInputs:\n  a.inp:\n")
        tc = TestConfig()
        tc.load(test_file)
        tc.validate()
        assert tc.input_scope("a.inp")["Executable"] == "a.x"


class TestBroadcast:
    def test_lists_broadcast_and_scalars_repeat(self):
        params = ChainMap({"value": [1, 2]}, {"file": "out.txt"})
        assert [dict(p) for p in broadcast_params(params)] == [
            {"value": 1, "file": "out.txt"},
            {"value": 2, "file": "out.txt"},
        ]


FOUR_SPACES = """\
# Licence
---
# The test
Name: t
Inputs:
    a.inp:
        ExtraFiles:
            - a.dat    # data
            - b.dat
        Matches:
            energy:
                value: 1.0   # reference
"""


class TestSave:
    @pytest.mark.parametrize(
        "text",
        [
            FOUR_SPACES,
            "# Licence\n\nName: t\nInputs:\n  a.inp:\n    ExtraFiles:\n    - a.dat\n",
            "Name: t\nExtraFiles:\n  - a.dat\nInputs:\n  a.inp:\n    Executable: x\n",
            "Name: t\nExtraFiles: [a.dat]\nInputs: {a.inp: {Executable: x}}\n",
            "x-anchor: &e a.x\nName: t\nInputs:\n  a.inp:\n    Executable: *e\n",
            # Long flow sequences are not wrapped
            f"Name: t\nInputs:\n  a.inp:\n    ExtraFiles: [{', '.join(f'file_{i}.dat' for i in range(20))}]\n",
            # Merged keys have no position in the file
            "x-d: &d\n  ExtraFiles:\n    - a.dat\nName: t\nInputs:\n  a.inp:\n    <<: *d\n    Executable: x\n",
            "Name: t\nInputs:\n    a.inp: &a\n        ExtraFiles:\n        - a.dat\n    b.inp:\n        <<: *a\n",
            "x-i: &i\n  a.inp: {Executable: x}\nName: t\nInputs:\n  <<: *i\n",
            "# Licence\n%YAML 1.2\n--- # Tests\nName: t\nInputs:\n  a.inp:\n    Executable: x\n",
            "Name: t\nEnabled: false\n",
        ],
        ids=[
            *("four-spaces", "flat-list", "indented-list", "flow-style", "anchor", "long-list", "merged-list"),
            *("merged-input", "merged-inputs", "directive", "no-inputs"),
        ],
    )
    def test_layout_is_kept(self, tmp_path, text):
        test_file = tmp_path / "test.yaml"
        test_file.write_text(text)
        test_config = TestConfig()
        test_config.load(test_file)
        test_config.save(test_file)
        assert test_file.read_text() == text

    def test_file_that_cannot_be_written(self, tmp_path):
        with pytest.raises(CliError, match="Cannot write .*: No such file or directory") as error:
            write_file(tmp_path / "missing" / "file", "text")
        assert error.value.exit_code == ExitCode.RUNTIME


@pytest.mark.parametrize(
    "text",
    [
        b"Name: t\nArguments: [007, -007, +5, -0, 0x1F, +0x1f, 0xaB, +1_0, 0o17, 0b11, &a +12, *a, &b 3, 12]\n",
        b"Name: t\r\nx-text: |\r\n  a\r\n  b\r\n",
        b"\xef\xbb\xbf# title\n---\nName: t\n",
        b"Name: t\n...\n# after the end\n",
        b"Name: t\n... # end",
        b"Name: t\n# before\n\n...\n# after\n",
        b"Name: t\nx-a: |+\n  a\n\n",
        b"Name: t\nx-a: |+\n  a\n\n...\n",
        b"Name: t\nx-a:\n- |\n  a\n\n  # text\n...\n",
    ],
    ids=[
        *("integers", "CRLF", "byte order mark", "end", "end without newline"),
        *("comments around the end", "text without end", "text with end", "text like a comment"),
    ],
)
def test_bytes_kept(tmp_path, text):
    file = tmp_path / "test.yaml"
    file.write_bytes(text)
    config = TestConfig()
    config.load(file)
    assert config.changes(file) == ""
    config.save(file)
    assert file.read_bytes() == text


def test_mixed_line_endings(tmp_path):
    """They are not kept, which the preview shows."""
    file = tmp_path / "test.yaml"
    file.write_bytes(b"Name: t\r\nLabels: [a]\n")
    config = TestConfig()
    config.load(file)
    assert "-Name: t\r\n+Name: t\n" in config.changes(file)


def test_text_of_the_integers(tmp_path):
    """The arguments of the executable are passed as they are written."""
    file = tmp_path / "test.yaml"
    file.write_text("Name: t\nArguments: [007, 0x10, 1_000, +5, 0o17, 12]\n")
    config = TestConfig()
    config.load(file)
    arguments = config.data["Arguments"]
    assert arguments == [7, 16, 1000, 5, 15, 12]
    assert [getattr(n, "text", str(n)) for n in arguments] == ["007", "0x10", "1_000", "+5", "0o17", "12"]


@pytest.mark.parametrize("problem", ["Permission denied", None])
def test_permission_is_checked(tmp_path, monkeypatch, problem):
    """Root can write everywhere, so the answer of the system is replaced."""
    monkeypatch.setattr("os.access", lambda *args: problem is None)
    with pytest.raises(CliError, match=problem) if problem else nullcontext():
        check_writable(tmp_path / "file")


def test_path_that_cannot_be_checked(tmp_path, monkeypatch):
    def fail(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "is_dir", fail)
    with pytest.raises(CliError, match="Cannot write .*: Permission denied"):
        check_writable(tmp_path / "file")


def test_long_name(tmp_path):
    file = tmp_path / ("a" * 250)
    file.write_text("old")
    write_file(file, "new")
    assert file.read_text() == "new"
