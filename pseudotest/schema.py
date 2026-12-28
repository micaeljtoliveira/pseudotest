"""Keys of the test files and parameters of the matches, with the values they accept.

Everything in a test file is checked against these tables before the first input runs, so that a mistake is not
ignored: a check that is silently skipped would make a test pass.
"""

from collections import ChainMap
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pseudotest.comparator import is_boolean
from pseudotest.exceptions import UsageError

# Prefix of the keys that are ignored, e.g. to define YAML anchors
IGNORED_PREFIX = "x-"

INPUT_METHODS = ("argument", "stdin", "rename")


@dataclass(frozen=True)
class Kind:
    """Type of a value: its description, for the error messages, and the function that checks it."""

    description: str
    accepts: Callable[[Any], bool]


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not is_boolean(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not is_boolean(value)


def _is_text(value: Any) -> bool:
    return isinstance(value, str)


BOOLEAN = Kind("true or false ('yes' and 'no' are text in YAML 1.2)", is_boolean)
TEXT = Kind("a string (write a number in quotes)", _is_text)
FILE_NAME = Kind(
    "a file name, without a directory", lambda v: _is_text(v) and v == Path(v).name and v not in ("", "..")
)
FILE_NAMES = Kind("a list of strings", lambda v: isinstance(v, list) and all(map(_is_text, v)))
INTEGER = Kind("an integer", _is_integer)
POSITIVE_INTEGER = Kind("a positive integer", lambda v: _is_integer(v) and v > 0)
COUNT = Kind("a number, 0 or larger", lambda v: _is_number(v) and v >= 0)
# An empty tolerance cancels an inherited one
TOLERANCE = Kind("a number, 0 or larger, e.g. 1e-4", lambda v: v is None or (_is_number(v) and v >= 0))
VALUE = Kind("a number or a string", lambda v: v is not None and not isinstance(v, Mapping | list))
INPUTS = Kind("a mapping of input files to their parameters", lambda v: isinstance(v, Mapping))
MATCHES = Kind("a mapping of matches", lambda v: v is None or isinstance(v, Mapping))
INPUT_METHOD = Kind(f"one of {', '.join(INPUT_METHODS)}", lambda v: v in INPUT_METHODS)

# Keys of an input, which can also be set at the top level as a default for every input
INPUT_KEYS = {
    "Executable": TEXT,
    "InputMethod": INPUT_METHOD,
    "RenameTo": FILE_NAME,
    "ExtraFiles": FILE_NAMES,
    "Processors": POSITIVE_INTEGER,
    "ExpectedFailure": BOOLEAN,
    "Matches": MATCHES,
}

TOP_LEVEL_KEYS = {"Name": VALUE, "Enabled": BOOLEAN, "Inputs": INPUTS, **INPUT_KEYS}

# Parameters of the built-in match types
MATCH_PARAMETERS = {
    "file": TEXT,
    "directory": TEXT,
    "grep": TEXT,
    "line": INTEGER,
    "field": POSITIVE_INTEGER,
    "column": POSITIVE_INTEGER,
    "field_re": POSITIVE_INTEGER,
    "field_im": POSITIVE_INTEGER,
    "value": VALUE,
    "count": COUNT,
    "size": COUNT,
    "count_files": COUNT,
    "file_is_present": TEXT,
    "tol": TOLERANCE,
    "protected": BOOLEAN,
    "from_previous": BOOLEAN,
    "match": VALUE,
}

# Ways of extracting a value from a line, of which a match has exactly one
_EXTRACTIONS = {"field": "field", "column": "column", "field_re": "field_re/field_im", "field_im": "field_re/field_im"}

# Parameters selecting what is checked, and those used with each reference other than 'value', which can use them all
_SELECTIONS = {"file", "directory", "grep", "line", *_EXTRACTIONS}
_USED_PARAMETERS = {
    "count": {"file", "grep"},
    "size": {"file"},
    "count_files": {"directory"},
    "file_is_present": {"directory"},
}

_CONTENT_REFERENCES = {"value", "count", "size"}
_DIRECTORY_REFERENCES = {"file_is_present", "count_files"}


def check_keys(mapping: Mapping[Any, Any], kinds: Mapping[str, Kind], where: str) -> None:
    """Check the keys of the test file, or of one of its inputs, and their values.

    Raises:
        UsageError: If a key is not in *kinds* or its value is not of the right kind
    """
    for key, value in mapping.items():
        if str(key).startswith(IGNORED_PREFIX):
            continue
        if key not in kinds:
            raise UsageError(f"Unknown key '{key}' in {where}")
        if not kinds[key].accepts(value):
            raise UsageError(f"'{key}' of {where} must be {kinds[key].description}")


def check_match_parameters(params: ChainMap[str, Any], path: str, own_keys: Collection[str] = ()) -> None:
    """Check the parameters of a match of a built-in type, including the inherited ones.

    Args:
        params: Parameters of the match
        path: Location of the match in the test file
        own_keys: Parameters written in the match itself. The inherited ones can be without effect, but not these.

    Raises:
        UsageError: If a parameter is missing, has an invalid value or conflicts with another
    """
    for problem in _match_problems(params):
        raise UsageError(f"Match '{path}': {problem}")
    for reference, used in _USED_PARAMETERS.items():
        for key in own_keys:
            if reference in params and key in _SELECTIONS - used:
                raise UsageError(f"Match '{path}': '{key}' has no effect with '{reference}'")


def _match_problems(params: ChainMap[str, Any]) -> Iterator[str]:
    """Yield the problems of the parameters of a match."""
    for key, value in params.items():
        if key in MATCH_PARAMETERS and not MATCH_PARAMETERS[key].accepts(value):
            yield f"'{key}' must be {MATCH_PARAMETERS[key].description}"

    references = [key for key in params if key in _CONTENT_REFERENCES | _DIRECTORY_REFERENCES]
    if len(references) > 1:
        yield f"'{references[0]}' and '{references[1]}' cannot be checked by the same match"

    if "directory" in params:
        if not _DIRECTORY_REFERENCES.intersection(params):
            yield "'directory' requires either 'file_is_present' or 'count_files'"
    elif "size" not in params:
        yield from _content_problems(params)


def _content_problems(params: ChainMap[str, Any]) -> Iterator[str]:
    """Yield the problems of the parameters of a match of the content of a file."""
    if "count" in params:
        if "grep" not in params:
            yield "'count' requires 'grep'"
        return
    if "value" not in params:
        yield "a reference is missing: 'value', 'count' or 'size'"
    if "grep" not in params and "line" not in params:
        yield "'value' requires either 'grep' or 'line'"
    if "grep" not in params and params.get("line") == 0:
        yield "'line' is 1-based: use a positive number, or a negative one to count from the end"

    extractions = {_EXTRACTIONS[key] for key in params if key in _EXTRACTIONS}
    if len(extractions) != 1:
        yield "'value' requires exactly one of 'field', 'column', and 'field_re' with 'field_im'"
    if ("field_re" in params) != ("field_im" in params):
        yield "'field_re' and 'field_im' must be given together"
