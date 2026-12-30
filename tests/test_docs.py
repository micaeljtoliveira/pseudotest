"""Checks of the YAML examples of the documentation.

Every ``yaml`` code block of the README and of the manual must be valid YAML and use only known keys, so that the
examples cannot drift from the code, as happened with ``matches:`` instead of ``match:``.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from pseudotest.config import yaml
from pseudotest.matchers import reserved_keys
from pseudotest.results import InputResult, MatchResult, RunSummary
from pseudotest.schema import INPUT_KEYS, MAPPING_PARAMETERS, MATCH_PARAMETERS, TOP_LEVEL_KEYS

ROOT = Path(__file__).resolve().parents[1]
# The developer guide is left out, as its example of a new match type uses a key that is not registered
DOCUMENTS = [ROOT / "README.md", *sorted(p for p in (ROOT / "docs").glob("*.md") if p.name != "developer-guide.md")]

_YAML_BLOCK = re.compile(r"^```yaml\n(.*?)^```", re.MULTILINE | re.DOTALL)


# A fence on its own line, with the language of the block at its start
_FENCE = re.compile(r"^ *```\w*$")


def _yaml_blocks() -> Iterator[Any]:
    """Yield one test parameter per YAML block, identified by its document and line."""
    for document in DOCUMENTS:
        text = document.read_text()
        for block in _YAML_BLOCK.finditer(text):
            line = text.count("\n", 0, block.start()) + 1
            yield pytest.param(block.group(1), id=f"{document.relative_to(ROOT)}:{line}")


def _unknown_keys(node: Any) -> Iterator[str]:
    """Yield the keys of *node*, at any depth, that are neither test-file keys nor match parameters.

    Keys holding a mapping are inputs, match groups or matches, whose names are free, as are those of the environment
    variables.
    """
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key == "Environment" or key in MAPPING_PARAMETERS:
                continue
            if isinstance(value, Mapping):
                yield from _unknown_keys(value)
            elif key not in TOP_LEVEL_KEYS | INPUT_KEYS and key not in reserved_keys():
                yield key


@pytest.mark.parametrize("block", list(_yaml_blocks()))
def test_yaml_example(block):
    data = yaml.load(block)

    # Report examples are keyed by the test file and use their own keys
    if isinstance(data, Mapping) and any(str(key).endswith(".yaml") for key in data):
        return

    # Plugins register their own parameters
    if "Plugins" not in data:
        assert list(_unknown_keys(data)) == []


@pytest.mark.parametrize("document", [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))], ids=lambda p: p.name)
def test_code_blocks_are_closed(document):
    fences = [line for line in document.read_text().splitlines() if "```" in line]
    assert [line for line in fences if not _FENCE.match(line)] == []
    assert all(line.strip() == "```" for line in fences[1::2])
    assert len(fences) % 2 == 0


def test_example_of_relative_tolerance(ws):
    """The reference values must be reliable with the tolerances of the example."""
    text = (ROOT / "docs" / "user-guide.md").read_text()
    [block] = [block for block in _YAML_BLOCK.findall(text) if "rtol: 1e-3 " in block]
    values = re.search(r"value: \[(.*)\]", block)
    ws.mock({"results.txt": f"Forces: {values.group(1)}\n"})
    ws.matches(block)
    assert ws.run().rc == 0


def test_names_of_the_parameters():
    """The reference promises that a name with a capital, a space or a digit is never a parameter."""
    assert [name for name in reserved_keys() | set(MATCH_PARAMETERS) if not re.fullmatch("[a-z_]+", name)] == []


@pytest.mark.parametrize("result", [RunSummary, InputResult, MatchResult])
def test_attributes_of_the_results(result):
    """The attributes that are not in the reference are internal, and must be known to be."""
    text = (ROOT / "docs" / "reference.md").read_text().partition("`run()` returns a `RunSummary`")[2]
    rows = [line for line in text.partition("###")[0].splitlines() if line.startswith("|")]
    if result is RunSummary:
        text = " ".join(row.split("|")[1] for row in rows)
    else:
        text = next(row for row in rows if f"| `{result.__name__}` of each" in row)
    names = {field.name for field in fields(result)} | {k for k, v in vars(result).items() if isinstance(v, property)}
    internal = {"params"} if result is MatchResult else set()
    assert {name for name in names if f"`{name}`" not in text} == internal
