"""Known failures of a test file, to tell which of them do not fail any more."""

from collections.abc import Mapping, Sequence
from typing import Any

from pseudotest.config import merged_mappings, own_keys
from pseudotest.results import InputResult, MatchResult


class KnownFailures:
    """Results of what is known to fail, by the place in the test file that says so.

    Several inputs can share a match, whose key can only be removed once it passes for all of them.
    """

    def __init__(self) -> None:
        # Names of what is known to fail, with its inputs, by the identity of the mapping with the key and the reason
        self._names: dict[tuple[int, str], dict[str, list[str]]] = {}
        self._failing: set[tuple[int, str]] = set()

    def add(
        self,
        name: str,
        scope: Mapping[str, Any],
        results: Sequence[InputResult | MatchResult],
        input_name: str | None = None,
    ) -> None:
        """Add the results of an input, a group or a match.

        Args:
            name: Its name
            scope: Its mapping in the test file
            results: Its results, of which only those with the reason of the mapping count
            input_name: Name of the input, if this is not the input itself
        """
        key = "KnownFailure" if input_name is None else "known_failure"
        reasons = scope.get(key)
        for reason in dict.fromkeys(reasons if isinstance(reasons, list) else [reasons]):
            known = [result for result in results if result.known_failure == reason]
            if not reason or not known:
                continue
            # The elements of a match can have different reasons
            names = [result.name for result in known] if isinstance(reasons, list) else [name]
            holder = next(mapping for mapping in (scope, *merged_mappings(scope)) if key in own_keys(mapping))
            place = (id(holder), reason)
            for own_name in names:
                inputs = self._names.setdefault(place, {}).setdefault(own_name, [])
                inputs += [input_name] if input_name is not None else []
            if any(result.status != "pass" for result in known):
                self._failing.add(place)

    def messages(self) -> list[str]:
        """Return a message for each of those that passed in all the inputs that ran."""
        return [
            f"Known failure that does not fail any more: {place[1]} "
            f"({'; '.join(_with_inputs(name, inputs) for name, inputs in names.items())})"
            for place, names in self._names.items()
            if place not in self._failing
        ]


def _with_inputs(name: str, inputs: list[str]) -> str:
    """Return a name followed by those of its inputs, if there are some."""
    return f"'{name}' of {', '.join(map(repr, inputs))}" if inputs else f"'{name}'"
