"""Keys of the test files and parameters of the matches, with the values they accept.

Everything in a test file is checked against these tables before the first input runs, so that a mistake is not
ignored: a check that is silently skipped would make a test pass.
"""

import re
from collections import ChainMap
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pseudotest.comparator import is_boolean, is_number
from pseudotest.exceptions import UsageError

# Prefix of the keys that are ignored, e.g. to define YAML anchors
IGNORED_PREFIX = "x-"

INPUT_METHODS = ("argument", "stdin", "rename", "none")
AGGREGATES = ("sum", "min", "max")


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


def _is_system_text(value: Any) -> bool:
    """Whether a text can be passed to the operating system, e.g. as the name of a file."""
    return _is_text(value) and "\0" not in value


def _is_word(value: Any) -> bool:
    return _is_system_text(value) or _is_integer(value)


def is_regex(value: Any) -> bool:
    """Whether *value* is a regular expression that Python can use."""
    try:
        return _is_text(value) and bool(re.compile(value))
    except (re.error, OverflowError, RecursionError):
        return False


def is_module_name(plugin: str, directory: Path) -> bool:
    """Whether an entry of 'Plugins' is an installed module, and not a file relative to *directory*."""
    is_name = all(part.isidentifier() for part in plugin.split("."))
    return is_name and not plugin.endswith(".py") and not (directory / plugin).is_file()


def _is_environment(value: Any) -> bool:
    return isinstance(value, Mapping) and all(
        _is_system_text(name) and name and "=" not in name and _is_word(text) for name, text in value.items()
    )


def _is_variable(value: Any) -> bool:
    """Whether *value* is the name of an environment variable, which can be followed by ``=`` and its value."""
    return _is_system_text(value) and value.partition("=")[0] != ""


BOOLEAN = Kind("true or false ('yes' and 'no' are text in YAML 1.2)", is_boolean)
TEXT = Kind("a string (write a number in quotes)", _is_text)
PATH = Kind("the name of a file (write a number in quotes)", lambda v: _is_system_text(v) and v != "")
DIRECTORY = Kind("the name of a directory (write a number in quotes)", _is_system_text)
FILE_NAME = Kind(
    "a file name, without a directory", lambda v: _is_system_text(v) and v == Path(v).name and v not in ("", "..")
)
FILE_NAMES = Kind("a list of file names", lambda v: isinstance(v, list) and all(map(_is_system_text, v)))
LABELS = Kind("a list of strings", lambda v: isinstance(v, list) and all(map(_is_text, v)))
INPUT_NAMES = Kind("a list of names of inputs", lambda v: isinstance(v, list) and all(map(_is_text, v)))
VARIABLES = Kind(
    "a list of environment variables, 'NAME' or 'NAME=value'",
    lambda v: isinstance(v, list) and all(map(_is_variable, v)),
)
INTEGER = Kind("an integer", _is_integer)
CHARACTERS = Kind("a string of characters, in quotes, e.g. '#!'", _is_text)
NUMBER_OF_LINES = Kind("an integer, 0 or larger", lambda v: _is_integer(v) and v >= 0)
WORDS = Kind(
    "a list of strings or integers (write other numbers in quotes)",
    lambda v: isinstance(v, list) and all(map(_is_word, v)),
)
ENVIRONMENT = Kind(
    "a mapping of variables to strings or integers (write other values in quotes)",
    _is_environment,
)
REGEX = Kind("a valid regular expression", is_regex)
POSITIVE_NUMBER = Kind("a positive number", lambda v: _is_number(v) and v > 0)
OCCURRENCE = Kind(
    "an integer other than 0: 1 is the first occurrence and -1 the last one", lambda v: _is_integer(v) and v != 0
)
FAILURE = Kind(
    "true, false or an exit code other than 0 ('yes' and 'no' are text in YAML 1.2)",
    lambda v: is_boolean(v) or (_is_integer(v) and v != 0),
)
FIELD = Kind("an integer other than 0: 1 is the first field and -1 the last one", lambda v: _is_integer(v) and v != 0)
POSITIVE_INTEGER = Kind("a positive integer", lambda v: _is_integer(v) and v > 0)
COUNT = Kind("a number, 0 or larger", lambda v: _is_number(v) and v >= 0)
# An empty tolerance cancels an inherited one
TOLERANCE = Kind("a number, 0 or larger, e.g. 1e-4", lambda v: v is None or (_is_number(v) and v >= 0))
VALUE = Kind("a number or a string", lambda v: v is not None and not isinstance(v, Mapping | list))
FIELD_TOLERANCES = Kind(
    "a mapping of field numbers to tolerances, e.g. '{2: 1e-4}'",
    lambda v: isinstance(v, Mapping)
    and all(FIELD.accepts(f) and t is not None and TOLERANCE.accepts(t) for f, t in v.items()),
)
# An empty reason cancels an inherited one
KNOWN_FAILURE = Kind(
    "a string saying why it fails (write a number in quotes)", lambda v: v is None or (_is_text(v) and v.strip() != "")
)
INPUTS = Kind("a mapping of input files to their parameters", lambda v: isinstance(v, Mapping))
MATCHES = Kind("a mapping of matches", lambda v: v is None or isinstance(v, Mapping))
INPUT_METHOD = Kind(f"one of {', '.join(INPUT_METHODS)}", lambda v: v in INPUT_METHODS)

AGGREGATE = Kind(f"one of {', '.join(AGGREGATES)}", lambda v: v in AGGREGATES)

# Keys of an input, which can also be set at the top level as a default for every input
_SHARED_KEYS = {
    "Enabled": BOOLEAN,
    "RequiresEnvironment": VARIABLES,
    "Executable": PATH,
    "Arguments": WORDS,
    "Environment": ENVIRONMENT,
    "InputMethod": INPUT_METHOD,
    "RenameTo": FILE_NAME,
    "ExtraFiles": FILE_NAMES,
    "Processors": POSITIVE_INTEGER,
    "Timeout": POSITIVE_NUMBER,
    "ExpectedFailure": FAILURE,
    "Matches": MATCHES,
}

INPUT_KEYS = {"File": PATH, "DependsOn": INPUT_NAMES, "KnownFailure": KNOWN_FAILURE, **_SHARED_KEYS}

TOP_LEVEL_KEYS = {
    "Name": VALUE,
    "Defaults": PATH,
    "Labels": LABELS,
    "Plugins": FILE_NAMES,
    "Inputs": INPUTS,
    **_SHARED_KEYS,
}

# Keys of the file that a test file takes its other keys from
TEST_FILE_KEYS = ("Name", "Inputs", "Matches")
DEFAULT_KEYS = {key: kind for key, kind in TOP_LEVEL_KEYS.items() if key not in TEST_FILE_KEYS}

# Parameters of the built-in match types
MATCH_PARAMETERS = {
    "file": PATH,
    "directory": DIRECTORY,
    "reference_file": PATH,
    "grep": TEXT,
    "regex": REGEX,
    "occurrence": OCCURRENCE,
    "line": INTEGER,
    "lines": POSITIVE_INTEGER,
    "field": FIELD,
    "column": POSITIVE_INTEGER,
    "field_re": FIELD,
    "field_im": FIELD,
    "aggregate": AGGREGATE,
    "comment": CHARACTERS,
    "skip_lines": NUMBER_OF_LINES,
    "field_tol": FIELD_TOLERANCES,
    "value": VALUE,
    "count": COUNT,
    "size": COUNT,
    "count_files": COUNT,
    "file_is_present": PATH,
    "file_is_missing": PATH,
    "tol": TOLERANCE,
    "rtol": TOLERANCE,
    "protected": BOOLEAN,
    "known_failure": KNOWN_FAILURE,
    "from_previous": BOOLEAN,
    "match": VALUE,
}

# Those whose value is a mapping, which is a match otherwise
MAPPING_PARAMETERS = {"field_tol"}

# Ways of extracting a value from a line, of which a match has exactly one
_EXTRACTIONS = {"field": "field", "column": "column", "field_re": "field_re/field_im", "field_im": "field_re/field_im"}

# Ways of selecting a line by its text, of which a match has at most one
_PATTERNS = {"grep", "regex"}

# Places where a match looks, of which it has at least one
_LOCATIONS = {"file", "directory"}

# Parameters selecting what is checked, and those used with each reference other than 'value', which can use them all
_SELECTIONS = {"file", "directory", "grep", "regex", "occurrence", "line", *_EXTRACTIONS, "aggregate", "from_previous"}
# Those that 'value' alone cannot use either
_TABLE_FORMAT = {"comment", "skip_lines"}
_SELECTIONS |= _TABLE_FORMAT | {"field_tol", "lines"}
# Those finding a table inside a file
_TABLE_LOCATION = {*_PATTERNS, "occurrence", "line", "lines"}
_USED_PARAMETERS = {
    "count": {"file", "grep", "regex", "from_previous"},
    "size": {"file", "from_previous"},
    "reference_file": {"file", "field", "from_previous", "field_tol", *_TABLE_FORMAT, *_TABLE_LOCATION},
    "count_files": {"directory"},
    "file_is_present": {"directory", "from_previous"},
    "file_is_missing": {"directory"},
    # Of all the lines of the table, whose reference is 'value'
    "aggregate": {"file", "field", "aggregate", "from_previous", *_TABLE_FORMAT, *_TABLE_LOCATION},
}

_CONTENT_REFERENCES = {"value", "count", "size", "reference_file"}
_DIRECTORY_REFERENCES = {"file_is_present", "file_is_missing", "count_files"}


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


def drop_overridden(params: ChainMap[str, Any], own_keys: Collection[str]) -> ChainMap[str, Any]:
    """Return the parameters of a match without the inherited ones that its own parameters replace.

    Args:
        params: Parameters of the match, including the inherited ones
        own_keys: Parameters written in the match itself
    """
    overridden: set[str] = set()
    for alternatives in (_LOCATIONS, _PATTERNS):
        if alternatives.intersection(own_keys):
            overridden |= alternatives
    # The group of a regular expression is the value, unless the match extracts it in another way or finds a table
    own_group = (
        "regex" in own_keys
        and {*_EXTRACTIONS, "line", "lines", "comment"}.isdisjoint(own_keys)
        and is_regex(params["regex"])
        and re.compile(params["regex"]).groups > 0
    )
    is_table = "reference_file" in params or "aggregate" in own_keys
    if (own_group and not is_table) or set(_EXTRACTIONS).intersection(own_keys):
        overridden |= set(_EXTRACTIONS)
    # A single line, or the text of a group, is another way to select the value
    selects_line = own_group or ("line" in own_keys and not _PATTERNS.intersection(params))
    if selects_line or (_SELECTIONS | _CONTENT_REFERENCES).difference(
        _USED_PARAMETERS["aggregate"], ["value"]
    ).intersection(own_keys):
        overridden.add("aggregate")
    if not _PATTERNS.intersection(params):
        # Without a text to search for, there is only one line to select
        overridden.add("occurrence")
    elif is_table or "aggregate" in params.keys() - overridden:
        # The table is found by its text
        overridden.add("skip_lines")
    if "field" in params:
        # There is only one tolerance to choose
        overridden.add("field_tol")
    overridden.difference_update(own_keys)
    if overridden.isdisjoint(params):
        return params
    return ChainMap({key: value for key, value in params.items() if key not in overridden})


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
    if not {"reference_file", "aggregate"}.isdisjoint(params):
        _check_table_location(params, path, own_keys)
    needed = {
        "field_tol": ["reference_file"],
        **dict.fromkeys([*_TABLE_FORMAT, "lines"], ["reference_file", "aggregate"]),
    }
    for key, references in needed.items():
        if key in own_keys and params.keys().isdisjoint(references):
            raise UsageError(f"Match '{path}': '{key}' has no effect without {' or '.join(map(repr, references))}")
    if "field" in params and "field_tol" in own_keys:
        raise UsageError(f"Match '{path}': 'field_tol' has no effect with 'field': use 'tol'")


def _check_table_location(params: ChainMap[str, Any], path: str, own_keys: Collection[str]) -> None:
    """Check the parameters finding the table of a match in its file."""
    if _PATTERNS.isdisjoint(params):
        for key in ("line", "lines"):
            if key in own_keys:
                raise UsageError(f"Match '{path}': '{key}' of a table has no effect without 'grep' or 'regex'")
    elif "skip_lines" in own_keys:
        raise UsageError(f"Match '{path}': 'skip_lines' has no effect with 'grep' or 'regex': use 'line'")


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
            yield "'directory' requires 'file_is_present', 'file_is_missing' or 'count_files'"
    elif "aggregate" in params and references in ([], ["value"]):
        yield from _aggregate_problems(params)
    elif "size" not in params:
        yield from _pattern_problems(params)
        yield from _value_problems(params) if not {"count", "reference_file"}.intersection(params) else ()


def _aggregate_problems(params: ChainMap[str, Any]) -> Iterator[str]:
    """Yield the problems of the parameters computing a value from a field of all the lines of a table."""
    yield from _pattern_problems(params)
    if "field" not in params:
        yield "'aggregate' requires a 'field'"
    if not is_number(params.get("value")):
        yield "'aggregate' requires a 'value' that is a number"


def _pattern_problems(params: ChainMap[str, Any]) -> Iterator[str]:
    """Yield the problems of the parameters searching a file."""
    has_pattern = not _PATTERNS.isdisjoint(params)
    if "grep" in params and "regex" in params:
        yield "'grep' and 'regex' cannot be used by the same match"
    if "count" in params and not has_pattern:
        yield "'count' requires 'grep' or 'regex'"
    if "occurrence" in params and not has_pattern:
        yield "'occurrence' requires 'grep' or 'regex'"


def _value_problems(params: ChainMap[str, Any]) -> Iterator[str]:
    """Yield the problems of the parameters extracting a value from a file."""
    has_pattern = not _PATTERNS.isdisjoint(params)
    if "value" not in params:
        yield "a reference is missing: 'value', 'count', 'size' or 'reference_file'"
    if not has_pattern and "line" not in params:
        yield "'value' requires 'grep', 'regex' or 'line'"
    if not has_pattern and params.get("line") == 0:
        yield "'line' is 1-based: use a positive number, or a negative one to count from the end"

    extractions = {_EXTRACTIONS[key] for key in params if key in _EXTRACTIONS}
    # A group of the expression can hold the value
    if not extractions and "regex" in params:
        if re.compile(params["regex"]).groups == 0:
            yield "'regex' needs a group containing the value, or a 'field' or 'column'"
        if "line" in params:
            yield "'line' requires a 'field' or 'column', as the value is in the line matched by 'regex'"
    elif len(extractions) != 1:
        yield "'value' requires exactly one of 'field', 'column', and 'field_re' with 'field_im'"
    if ("field_re" in params) != ("field_im" in params):
        yield "'field_re' and 'field_im' must be given together"
