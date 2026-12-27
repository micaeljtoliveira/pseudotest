"""Test configuration loading and parameter broadcasting for pseudotest."""

import io
import re
from collections import ChainMap
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML, RoundTripConstructor, RoundTripRepresenter
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarfloat import ScalarFloat

from pseudotest.exceptions import CliError, UsageError
from pseudotest.schema import INPUT_KEYS, TOP_LEVEL_KEYS, check_keys


class _Constructor(RoundTripConstructor):
    """Constructor keeping the text of the numbers in their attribute ``text``"""

    def construct_number(self, node: Any) -> Any:
        """Return a number, or a plain float for inf and nan"""
        number = self.construct_yaml_float(node)
        if isinstance(number, ScalarFloat):
            number.text = node.value  # type: ignore[attr-defined]
        return number


class _Representer(RoundTripRepresenter):
    """Representer writing the numbers as they were read, as ruamel.yaml writes ``0.00E+00`` as ``0.00E+03``"""

    def represent_number(self, number: Any) -> Any:
        """Return the node of a number"""
        return self.represent_scalar("tag:yaml.org,2002:float", number.text, anchor=number.yaml_anchor(any=True))


_Constructor.add_constructor("tag:yaml.org,2002:float", _Constructor.construct_number)
_Representer.add_representer(ScalarFloat, _Representer.represent_number)


def _make_yaml() -> YAML:
    """Return a YAML reader and writer that keeps the format of the test files"""
    result = YAML()
    result.Constructor = _Constructor
    result.Representer = _Representer
    result.preserve_quotes = True
    # Keep long flow sequences on one line when an updated config is written back
    result.width = 4096
    return result


yaml = _make_yaml()


def broadcast_params(params: ChainMap[str, Any]) -> list[ChainMap[str, Any]]:
    """Broadcast parameters containing lists to multiple parameter sets"""
    lengths = {len(value) for value in params.values() if isinstance(value, list)}
    if not lengths:
        return [params]
    if len(lengths) > 1:
        raise UsageError("All parameter lists must have the same length")
    if lengths == {0}:
        raise UsageError("Parameter lists cannot be empty")

    return [
        ChainMap({key: value[i] if isinstance(value, list) else value for key, value in params.items()})
        for i in range(lengths.pop())
    ]


class TestConfig:
    """Class to load and store test configuration from YAML file"""

    # Not a test class, although its name matches pytest's discovery pattern
    __test__ = False

    def __init__(self):
        """Initialize a new TestConfig instance"""
        self.data: dict[str, Any] = {}
        self._text = ""

    def load(self, file: Path):
        """Load configuration from a YAML file

        Raises:
            UsageError: If the file is missing, is not valid YAML, or its top-level keys are not valid
        """

        # Load YAML test file
        if not file.is_file():
            raise UsageError(f"Test file not found: {file}")
        try:
            self._text = file.read_text(encoding="utf-8")
            data = yaml.load(self._text)
        except Exception as e:
            raise UsageError(f"Failed to load test file {file}: {e}") from e

        if not isinstance(data, dict):
            raise UsageError(f"Test file {file} must contain a mapping of test parameters")
        if "Name" not in data:
            raise UsageError(f"Test file {file} has no 'Name'")
        check_keys(data, TOP_LEVEL_KEYS, f"test file {file}")
        self.data = data

    def validate(self):
        """Check the structure of the inputs of an enabled test

        Raises:
            UsageError: If 'Inputs' is missing or empty, or an input or one of its parameters is not valid
        """
        inputs = self.data.get("Inputs")
        if not inputs:
            raise UsageError("The test has no 'Inputs'")
        for input_name, input_cfg in inputs.items():
            if not isinstance(input_name, str):
                raise UsageError(f"The name of input '{input_name}' must be a string: write it in quotes")
            # An input without parameters (written 'input.txt:') is allowed
            if input_cfg is not None and not isinstance(input_cfg, Mapping):
                raise UsageError(f"Parameters of input '{input_name}' must be a mapping, got {input_cfg!r}")
            check_keys(input_cfg or {}, INPUT_KEYS, f"input '{input_name}'")
            scope = self.input_scope(input_name)
            if scope.get("InputMethod") == "rename" and "RenameTo" not in scope:
                raise UsageError(f"Input '{input_name}' uses InputMethod 'rename' but has no 'RenameTo'")

    def input_scope(self, input_name: str) -> ChainMap[str, Any]:
        """Get input scope from loaded data"""

        input_cfg = self.data["Inputs"].get(input_name) or {}

        return ChainMap(input_cfg, self.data)

    def save(self, file: Path) -> None:
        """Write the configuration to a YAML file, with the comments and the indentation of the loaded one

        Raises:
            CliError: If the file cannot be written
        """
        writer = _make_yaml()
        first_input = next(iter(self.data["Inputs"]))
        mapping, sequence_offset = self.data["Inputs"].lc.key(first_input)[1], _sequence_offset(self.data)
        if not self.data["Inputs"].fa.flow_style() and mapping > 0:
            writer.indent(mapping=mapping)
        writer.indent(sequence=sequence_offset + 2, offset=sequence_offset)

        # Written in memory first, so that an error does not leave an incomplete file
        out = io.StringIO()
        writer.dump(self.data, out)
        write_file(file, _document_start(self._text) + out.getvalue())


def write_file(file: Path, text: str, mode: str = "w") -> None:
    """Write *text* to a file, or append it with the mode ``"a"``

    Raises:
        CliError: If the file cannot be written
    """
    try:
        with file.open(mode, encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        raise CliError(f"Cannot write {file}: {e.strerror}") from e


def _document_start(text: str) -> str:
    """Return the ``---`` line at the start of a YAML file and the comments above it, which ruamel.yaml drops"""
    found = re.match(r"(?:[ \t]*(?:#.*)?\n)*---[ \t]*\n", text)
    return found.group() if found else ""


def _sequence_offset(node: Any) -> int:
    """Return the indentation of the dashes of the first list written on several lines, from the key of the list"""
    if isinstance(node, CommentedMap):
        for key, value in node.items():
            if isinstance(value, CommentedSeq) and value and value.lc.data and not value.fa.flow_style():
                return max(value.lc.item(0)[1] - 2 - node.lc.key(key)[1], 0)
            if offset := _sequence_offset(value):
                return offset
    return 0
