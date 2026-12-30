"""Tree of the matches of an input, as described in the test file.

A match containing other matches (mappings under names that are not match parameters) is a group, whose parameters are
inherited by its children. Any other match is a leaf, which must only contain match parameters.
"""

from collections import ChainMap, Counter
from collections.abc import Iterator, Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pseudotest.config import broadcast_params, own_keys
from pseudotest.exceptions import UsageError
from pseudotest.matchers import check_parameters, check_tolerances, read_table, reserved_keys
from pseudotest.schema import MAPPING_PARAMETERS
from pseudotest.tables import TableFormat, has_values


@dataclass
class MatchLeaf:
    """A match to evaluate, once per element if some of its parameters are lists.

    Attributes:
        name: Name of the match
        definition: Its mapping in the test file, without the inherited parameters
        elements: Name and parameters, including the inherited ones, of each evaluation
        nested: Whether the report has the elements under the name of the match, as another match uses their names
    """

    name: str
    definition: MutableMapping[str, Any]
    elements: list[tuple[str, ChainMap[str, Any]]]
    nested: bool = False

    @property
    def report_names(self) -> list[str]:
        """Names under which the match appears in the report."""
        return [self.name] if self.nested else [name for name, _ in self.elements]


@dataclass
class MatchGroup:
    """A group of matches.

    Attributes:
        name: Name of the group
        definition: Its mapping in the test file, without the inherited parameters
        children: Groups and matches that it contains
    """

    name: str
    definition: MutableMapping[str, Any]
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
    parameter_names = reserved_keys()
    params = {key: value for key, value in scope.items() if key in parameter_names}
    for key, value in params.items():
        if isinstance(value, Mapping) and key not in MAPPING_PARAMETERS:
            raise UsageError(f"Match '{path} > {key}' is named after a match parameter; choose another name")

    nodes = [
        _parse_match(str(name), definition, params, path)
        for name, definition in scope.items()
        if name not in parameter_names
    ]
    if params and not nodes:
        raise UsageError(f"'{path}' has match parameters, e.g. '{next(iter(params))}', but no named match")

    if _find_duplicate(nodes):
        # Matches can inherit the same names for their elements
        for node in nodes:
            if isinstance(node, MatchLeaf):
                node.nested = True
    if duplicate := _find_duplicate(nodes):
        raise UsageError(f"Several matches of '{path}' are named '{duplicate}'")
    return nodes


def leaves(
    nodes: list[MatchGroup | MatchLeaf], scopes: tuple[Mapping[str, Any], ...] = ()
) -> Iterator[tuple[MatchLeaf, tuple[Mapping[str, Any], ...]]]:
    """Yield every match of a tree, with the mappings holding its parameters: its own one and those of its groups."""
    for node in nodes:
        if isinstance(node, MatchGroup):
            yield from leaves(node.children, (node.definition, *scopes))
        else:
            yield node, (node.definition, *scopes)


def named_leaves(
    nodes: list[MatchGroup | MatchLeaf], groups: tuple[str, ...] = ()
) -> Iterator[tuple[MatchLeaf, tuple[str, ...]]]:
    """Yield every match of a tree, with the names of its groups, from the outermost one."""
    for node in nodes:
        if isinstance(node, MatchGroup):
            yield from named_leaves(node.children, (*groups, node.name))
        else:
            yield node, groups


def _find_duplicate(nodes: list[MatchGroup | MatchLeaf]) -> str | None:
    """Return a name that appears several times in the report, if any."""
    names = Counter(name for node in nodes for name in node.report_names)
    return next((name for name, count in names.items() if count > 1), None)


def _parse_match(name: str, definition: Any, inherited: dict[str, Any], scope_path: str) -> MatchGroup | MatchLeaf:
    """Return the match or the group called *name* in the scope at *scope_path*."""
    path = f"{scope_path} > {name}"
    if definition is None:
        raise UsageError(f"Match '{path}' has no parameters")
    if not isinstance(definition, MutableMapping):
        raise UsageError(f"Unknown match parameter '{name}' in '{scope_path}'")

    combined = ChainMap(definition, inherited)
    parameter_names = reserved_keys()
    if any(key not in parameter_names and isinstance(value, Mapping) for key, value in definition.items()):
        return MatchGroup(name, definition, parse_matches(combined, path))

    unknown_keys = [key for key in definition if key not in parameter_names]
    if unknown_keys:
        raise UsageError(f"Unknown match parameter '{unknown_keys[0]}' in '{path}'")
    if "match" in combined and not isinstance(combined["match"], list):
        raise UsageError(f"Match '{path}': 'match' must be the list of the names of the elements")

    names = own_keys(definition)
    elements: list[tuple[str, ChainMap[str, Any]]] = []
    try:
        param_sets = broadcast_params(combined)
    except UsageError as e:
        raise UsageError(f"Match '{path}': {e}") from e
    for i, all_params in enumerate(param_sets):
        params = check_parameters(all_params, path, names)
        # Elements are named by the 'match' list, or by their index if there are several
        element_name = str(params["match"]) if "match" in params else name if len(param_sets) == 1 else f"{name}[{i}]"
        if any(element_name == other for other, _ in elements):
            raise UsageError(f"Several elements of the match '{path}' are named '{element_name}'")
        elements.append((element_name, params))
    check_tolerances([params for _, params in elements], path, names)
    return MatchLeaf(name, definition, elements)


def check_reference_files(nodes: list[MatchGroup | MatchLeaf], test_dir: Path) -> None:
    """Check that the reference files of a tree of matches are in the directory of the test file, with values.

    Raises:
        UsageError: If a file is missing, cannot be read, or has nothing to compare
    """
    for node in nodes:
        if isinstance(node, MatchGroup):
            check_reference_files(node.children, test_dir)
            continue
        for _, params in node.elements:
            if "reference_file" not in params:
                continue
            file = test_dir / params["reference_file"]
            try:
                if not file.is_file():
                    raise UsageError(f"Reference file not found: {file}")
                if not has_values(read_table(file), TableFormat.of(params)):
                    raise UsageError(f"Reference file has no values: {file}")
            except OSError as e:
                raise UsageError(f"Cannot read {file}: {e.strerror}") from e
