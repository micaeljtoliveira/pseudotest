"""Tree of the matches of an input, as described in the test file.

A match containing other matches (mappings under names that are not match parameters) is a group, whose parameters are
inherited by its children. Any other match is a leaf, which must only contain match parameters.
"""

from collections import ChainMap
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

from pseudotest.config import broadcast_params
from pseudotest.exceptions import UsageError
from pseudotest.matchers import RESERVED_KEYS, check_parameters


@dataclass
class MatchLeaf:
    """A match to evaluate, once per element if some of its parameters are lists.

    Attributes:
        name: Name of the match
        definition: Its mapping in the test file, without the inherited parameters
        elements: Name and parameters, including the inherited ones, of each evaluation
    """

    name: str
    definition: MutableMapping[str, Any]
    elements: list[tuple[str, ChainMap[str, Any]]]

    @property
    def report_names(self) -> list[str]:
        """Names under which the match appears in the report."""
        return [name for name, _ in self.elements]


@dataclass
class MatchGroup:
    """A group of matches."""

    name: str
    children: list["MatchGroup | MatchLeaf"]

    @property
    def report_names(self) -> list[str]:
        """Name under which the group appears in the report."""
        return [self.name]


def parse_matches(scope: Mapping[str, Any], path: str) -> list[MatchGroup | MatchLeaf]:
    """Return the matches of *scope*, the value of a 'Matches' key or a group with its inherited parameters.

    Args:
        scope: Mapping of match parameters and matches
        path: Location of *scope* in the test file, for the error messages

    Raises:
        UsageError: If a match is not valid, or if there are parameters but no match to use them
    """
    params = {key: value for key, value in scope.items() if key in RESERVED_KEYS}
    for key, value in params.items():
        if isinstance(value, Mapping):
            raise UsageError(f"Match '{path} > {key}' is named after a match parameter; choose another name")

    nodes = [
        _parse_match(str(name), definition, params, path)
        for name, definition in scope.items()
        if name not in RESERVED_KEYS
    ]
    if params and not nodes:
        raise UsageError(f"'{path}' has match parameters, e.g. '{next(iter(params))}', but no named match")

    names = [name for node in nodes for name in node.report_names]
    if duplicates := [name for name in names if names.count(name) > 1]:
        raise UsageError(f"Several matches of '{path}' are named '{duplicates[0]}'")
    return nodes


def _parse_match(name: str, definition: Any, inherited: dict[str, Any], scope_path: str) -> MatchGroup | MatchLeaf:
    """Return the match or the group called *name* in the scope at *scope_path*."""
    path = f"{scope_path} > {name}"
    if definition is None:
        raise UsageError(f"Match '{path}' has no parameters")
    if not isinstance(definition, MutableMapping):
        raise UsageError(f"Unknown match parameter '{name}' in '{scope_path}'")

    combined = ChainMap(definition, inherited)
    if any(key not in RESERVED_KEYS and isinstance(value, Mapping) for key, value in definition.items()):
        return MatchGroup(name, parse_matches(combined, path))

    unknown_keys = [key for key in definition if key not in RESERVED_KEYS]
    if unknown_keys:
        raise UsageError(f"Unknown match parameter '{unknown_keys[0]}' in '{path}'")
    if "match" in combined and not isinstance(combined["match"], list):
        raise UsageError(f"Match '{path}': 'match' must be the list of the names of the elements")

    elements = []
    param_sets = broadcast_params(combined)
    for i, params in enumerate(param_sets):
        check_parameters(params, path)
        # Elements are named by the 'match' list, or by their index if there are several
        element_name = str(params["match"]) if "match" in params else name if len(param_sets) == 1 else f"{name}[{i}]"
        elements.append((element_name, params))
    return MatchLeaf(name, definition, elements)
