"""Match handlers and extensible dispatch for pseudotest.

This module owns the mapping from match parameters to handler functions and the top-level ``match()`` entry point.
The actual value extraction and comparison live in dedicated modules.

New match types can be added by registering a handler function via ``register_match_handler()``.
"""

import errno
import inspect
import logging
import math
import os
import re
import stat
import sys
from collections import ChainMap
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, localcontext
from functools import cached_property, lru_cache, partial
from numbers import Integral, Real
from operator import itemgetter
from pathlib import Path
from typing import Any

from pseudotest.comparator import (
    DECIMAL,
    ComputedNumber,
    absolute_tolerance,
    compare,
    complex_part,
    get_precision,
    is_number,
    parse_decimal,
    parse_number,
    scale,
)
from pseudotest.exceptions import CliError, ExtractionError, Interrupted, UsageError
from pseudotest.left_files import LeftFiles
from pseudotest.results import MatchResult
from pseudotest.schema import MATCH_PARAMETERS, check_match_parameters, drop_overridden
from pseudotest.tables import Row, TableFormat, find_table_difference, read_rows
from pseudotest.value_extractors import (
    extract_column_from_line,
    extract_field_from_line,
    find_occurrence,
    get_target_line,
    number_cut_by_column,
)

# =============================================================================
# Handler registry
# =============================================================================

MatchPredicate = Callable[[ChainMap[str, Any]], bool]
# (work_dir, params) -> (calculated_value, reference_key), raising ExtractionError when no value can be extracted
# If it requires a parameter called 'test_dir', it is also given the directory of the test file
MatchHandler = Callable[..., tuple[Any, str]]


@dataclass(frozen=True, eq=False)
class MatchType:
    """A way to check the outputs, see :func:`register_match_handler`.

    Attributes:
        predicate: Function telling whether a match is of this type
        handler: Function extracting the calculated value
        keys: Parameters used by the handler, including those of the other sets
        reference_keys: Parameters that can hold the reference value
        internal_keys: Parameters left out of the reports
        non_updatable_keys: Reference parameters that ``pseudotest-update`` does not change
        module: Name of the module that registered the type, or None for a built-in one
    """

    predicate: MatchPredicate
    handler: MatchHandler
    keys: frozenset[str] = frozenset()
    reference_keys: frozenset[str] = frozenset()
    internal_keys: frozenset[str] = frozenset()
    non_updatable_keys: frozenset[str] = frozenset()
    module: str | None = None

    @cached_property
    def needs_test_dir(self) -> bool:
        """Whether the handler requires a ``test_dir``, besides its first two arguments.

        One with a default value, bound by a partial or given by a decorator does not need the one of the test file.
        """
        try:
            parameters = list(inspect.signature(self.handler, follow_wrapped=False).parameters.values())
        except (TypeError, ValueError):
            # Some functions written in C have no signature
            return False
        return any(
            parameter.name == "test_dir"
            and parameter.default is parameter.empty
            and (index > 1 or parameter.kind is parameter.KEYWORD_ONLY)
            for index, parameter in enumerate(parameters)
        )

    @property
    def origin(self) -> str:
        """Name of the plugin or module that registered the type, for the messages."""
        return (self.module or "").removeprefix(PLUGIN_PREFIX)


# Start of the names of the modules made from the files of 'Plugins'
PLUGIN_PREFIX = "pseudotest_plugin_"

# Types registered by users, which are evaluated before the built-in ones
_REGISTERED_TYPES: list[MatchType] = []
_BUILTIN_TYPES: list[MatchType] = []

# Parameters of all the types, of which the last one is internal
_COMMON_KEYS = frozenset({"tol", "rtol", "protected", "known_failure", "from_previous", "match"})
_COMMON_INTERNAL_KEYS = frozenset({"match"})


def _all_types() -> list[MatchType]:
    """Return the match types, in the order of their evaluation."""
    return [*_REGISTERED_TYPES, *_BUILTIN_TYPES]


def reserved_keys() -> frozenset[str]:
    """Return all the match parameters, which cannot be names of matches."""
    return _COMMON_KEYS.union(*(match_type.keys for match_type in _all_types()))


def reference_keys() -> frozenset[str]:
    """Return the parameters that can hold a reference value."""
    return frozenset().union(*(match_type.reference_keys for match_type in _all_types()))


def internal_keys() -> frozenset[str]:
    """Return the parameters left out of the reports."""
    return _COMMON_INTERNAL_KEYS.union(*(match_type.internal_keys for match_type in _all_types()))


def non_updatable_keys() -> frozenset[str]:
    """Return the reference parameters that ``pseudotest-update`` does not change."""
    return frozenset().union(*(match_type.non_updatable_keys for match_type in _all_types()))


def registering_modules() -> set[str]:
    """Return the names of the modules that registered match types."""
    return {match_type.module for match_type in _REGISTERED_TYPES if match_type.module}


def register_match_handler(
    predicate: MatchPredicate,
    handler: MatchHandler,
    *,
    keys: set[str] | None = None,
    reference_keys: set[str] | None = None,
    internal_keys: set[str] | None = None,
    non_updatable_keys: set[str] | None = None,
) -> None:
    """Register a match handler with an explicit selection predicate.

    Handlers are evaluated in registration order, before the built-in ones,
    which handle any match with a ``file`` or a ``directory``; the first
    whose *predicate(params)* returns ``True`` wins.

    Args:
        predicate: A callable ``(params) -> bool`` that returns True when
                   *handler* should process this match.
        handler: A callable ``(work_dir, params) -> (calculated, reference_key)``
                 that extracts the calculated value from the files of the
                 working directory, and returns it with the parameter
                 holding the reference value. The value is the text printed
                 by the program, whose digits give its precision, or a
                 number, which is exact. If the handler has a third
                 parameter called ``test_dir``, without a default value, it
                 receives the directory of the test file. The handler raises
                 :class:`~pseudotest.exceptions.ExtractionError` when no
                 value can be extracted.
        keys: Parameter keys used by this handler, including those of the
              built-in match types, such as ``field``. Any other one is an
              error in a match of this type, except ``file``, ``directory``
              and the parameters of all the types, such as ``tol``.
        reference_keys: Subset of *keys* that hold a reference value.
        internal_keys: Subset of *keys* that are internal and should not
                       appear in reports.
        non_updatable_keys: Subset of *reference_keys* whose values should
                            never be modified by ``pseudotest-update``.
    """
    _REGISTERED_TYPES.append(
        MatchType(
            predicate,
            handler,
            keys=frozenset().union(keys or (), reference_keys or (), internal_keys or (), non_updatable_keys or ()),
            reference_keys=frozenset(reference_keys or ()),
            internal_keys=frozenset(internal_keys or ()),
            non_updatable_keys=frozenset(non_updatable_keys or ()),
            module=sys._getframe(1).f_globals.get("__name__", "unknown"),
        )
    )


@contextmanager
def preserve_registry() -> Iterator[None]:
    """Forget, at the end, the match types registered inside this context."""
    saved = list(_REGISTERED_TYPES)
    try:
        yield
    finally:
        _REGISTERED_TYPES[:] = saved


# =============================================================================
# Built-in match handlers
# =============================================================================


def _cannot_read(name: str, error: OSError, reference_key: str) -> ExtractionError:
    """Return the extraction error of a file or directory *name* that cannot be read."""
    if isinstance(error, FileNotFoundError):
        return ExtractionError(f"'{name}' not found", reference_key)
    return ExtractionError(f"'{name}' cannot be read: {error.strerror}", reference_key)


def _status(path: Path, name: str, reference_key: str, follow_symlinks: bool = True) -> os.stat_result | None:
    """Return the status of the file called *name*, or None if there is none.

    Raises:
        ExtractionError: If it is not known whether there is one, e.g. without the permission to read the directory
    """
    try:
        return path.stat(follow_symlinks=follow_symlinks)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        raise _cannot_read(name, e, reference_key) from e


def handle_directory_matches(work_dir: Path, params: ChainMap[str, Any]) -> tuple[str, str]:
    """Handle directory-based matches.

    Supports three types of directory operations:
    - file_is_present, file_is_missing: Check if a specific file exists in the
      directory, or does not; the calculated value is the name of the file
    - count_files: Count the number of files (excluding subdirectories)

    Args:
        work_dir: Working directory, containing the directory to examine
        params: Match parameters containing 'directory', and 'file_is_present', 'file_is_missing' or 'count_files'

    Returns:
        Tuple of (calculated_value, reference_key)

    Raises:
        ExtractionError: If the file or the directory does not exist, or if the file must not
    """
    directory = params["directory"]
    dirpath = work_dir / directory

    if "file_is_present" in params:
        filename = params["file_is_present"]
        # A file inside a missing directory is not present either
        status = _status(dirpath / filename, f"{directory}/{filename}", "file_is_present")
        if status is None or not stat.S_ISREG(status.st_mode):
            raise ExtractionError(f"'{filename}' not found in '{directory}'", "file_is_present")
        return filename, "file_is_present"

    if "file_is_missing" in params:
        filename = params["file_is_missing"]
        # A broken link is there too
        if _status(dirpath / filename, f"{directory}/{filename}", "file_is_missing", follow_symlinks=False):
            raise ExtractionError(f"'{filename}' found in '{directory}'", "file_is_missing")
        return filename, "file_is_missing"

    try:
        file_count = sum(1 for item in dirpath.iterdir() if item.is_file())
    except OSError as e:
        raise _cannot_read(directory, e, "count_files") from e
    return str(file_count), "count_files"


def handle_file_matches(work_dir: Path, params: ChainMap[str, Any]) -> tuple[str, str]:
    """Handle file-based matches (size).

    Args:
        work_dir: Working directory, containing the file to examine
        params: Match parameters containing 'file', and 'size' for expected file size

    Returns:
        Tuple of (calculated_value, reference_key)

    Raises:
        ExtractionError: If the file does not exist
    """
    try:
        return str((work_dir / params["file"]).stat().st_size), "size"
    except OSError as e:
        raise _cannot_read(params["file"], e, "size") from e


def _pattern(params: Mapping[str, Any]) -> tuple[str, Callable[[str], object]]:
    """Return the text or the regular expression to search for, and the function searching for it in a line."""
    if "regex" in params:
        # Without the end of the line, which '\\s' would match
        search = re.compile(params["regex"]).search
        return params["regex"], lambda line: search(line.removesuffix("\n"))
    text = params["grep"]
    return text, lambda line: text in line


def _find_line(lines: list[str], params: Mapping[str, Any], reference_key: str, offset: int) -> int:
    """Return the index of the line at *offset* from the one selected by 'grep' or 'regex', and 'occurrence'.

    Raises:
        ExtractionError: If the line does not exist
    """
    file = params.get("file")
    pattern, contains = _pattern(params)
    occurrence = params.get("occurrence", 1)
    index = find_occurrence(lines, contains, occurrence)
    if index is None:
        found = sum(1 for line in lines if contains(line))
        detail = f", which has {found}" if found else ""
        what = f"Occurrence {occurrence} of '{pattern}'" if found else f"'{pattern}'"
        raise ExtractionError(f"{what} not found in '{file}'{detail}", reference_key)
    if not 0 <= index + offset < len(lines):
        raise ExtractionError(f"No line {offset:+d} from the line containing '{pattern}' in '{file}'", reference_key)
    return index + offset


def table_range(lines: list[str], params: Mapping[str, Any], reference_key: str = "reference_file") -> range:
    """Return the indices of the lines of the table of a match, which is the whole file without 'grep' or 'regex'.

    Raises:
        ExtractionError: If there is no such table
    """
    if "grep" not in params and "regex" not in params:
        return range(len(lines))
    start = _find_line(lines, params, reference_key, params.get("line", 1))
    if "lines" in params:
        if start + params["lines"] > len(lines):
            raise ExtractionError(
                f"Only {len(lines) - start} lines of the table are in '{params['file']}', instead of {params['lines']}",
                reference_key,
            )
        return range(start, start + params["lines"])
    if not lines[start].strip():
        # With several ones, the next text could be that of another table
        start += 1
    return range(start, next((i for i in range(start, len(lines)) if not lines[i].strip()), len(lines)))


def table_name(params: Mapping[str, Any]) -> str:
    """Return the description of a table, for the messages."""
    pattern = params.get("grep", params.get("regex"))
    return f"'{params['file']}'" if pattern is None else f"the table of '{params['file']}' found by '{pattern}'"


def _table_lines(lines: list[str], params: Mapping[str, Any], reference_key: str) -> list[str]:
    """Return the lines of a file, in which those that are not in the table of a match are empty."""
    table = table_range(lines, params, reference_key)
    # The numbers of the lines are those of the file
    return lines if len(table) == len(lines) else [*[""] * table.start, *lines[table.start : table.stop]]


def _select_line(lines: list[str], params: ChainMap[str, Any], reference_key: str) -> str:
    """Return the line selected by the 'grep', 'regex', 'occurrence' and 'line' parameters.

    Raises:
        ExtractionError: If the line does not exist
    """
    file = params.get("file")
    if "grep" in params or "regex" in params:
        # With a pattern, 'line' is an offset from the line containing it
        return lines[_find_line(lines, params, reference_key, params.get("line", 0))]

    # 1-based from the start, or counted from the end when negative (-1 = last line)
    line_num = params["line"]
    line = get_target_line(lines, line_num - 1 if line_num > 0 else line_num)
    if line is None:
        raise ExtractionError(f"No line {line_num} in '{file}', which has {len(lines)} lines", reference_key)
    return line


def _extract_field(line: str, field: int, reference_key: str) -> str:
    """Return the 1-based *field* of *line*, or raise ExtractionError if it does not exist."""
    value = extract_field_from_line(line, field)
    if value is None:
        raise ExtractionError(f"No field {field} in line '{line.strip()}'", reference_key)
    return value


def _extract_group(line: str, regex: str) -> str:
    """Return the text of the first group of *regex*, which is found in *line*."""
    found = re.search(regex, line.removesuffix("\n"))
    text = found.group(1) if found else None
    if text is None:
        raise ExtractionError(f"The group of '{regex}' is not in line '{line.strip()}'", "value")
    return text.strip()


def _aggregate(rows: list[Row], function: str, field: int, file: str) -> str:
    """Return the sum, or the smallest or largest value, of a field of all the lines of a table."""
    numbers: list[tuple[Decimal, str]] = []
    for row in rows:
        if abs(field) > len(row.fields):
            raise ExtractionError(f"No field {field} in line {row.line} of '{file}'", "value")
        text = complex_part(row.fields[field - 1 if field > 0 else field])
        number = parse_decimal(text)
        if number is None:
            raise ExtractionError(f"Field {field} of line {row.line} of '{file}' is not a number: '{text}'", "value")
        numbers.append((number, text))
    if nan := next((text for number, text in numbers if number.is_nan()), None):
        return nan
    if function != "sum":
        # As it was printed, with its own precision
        return (min if function == "min" else max)(numbers, key=itemgetter(0))[1]
    # The sum of opposite infinities is a nan
    with localcontext(DECIMAL):
        total = sum((number for number, _ in numbers), Decimal(0))
    return ComputedNumber(total, max(get_precision(text) for _, text in numbers))


def handle_content_matches(lines: list[str], params: ChainMap[str, Any]) -> tuple[str, str]:
    """Handle content-based matches.

    Supports pattern searching, line indexing, field extraction, column
    extraction, and complex-number absolute-value calculation.

    Args:
        lines: File content as list of lines
        params: Match parameters containing extraction and reference specs

    Returns:
        Tuple of (calculated_value, reference_key)

    Raises:
        ExtractionError: If the line, field or column does not exist
    """
    if "count" in params:
        _, contains = _pattern(params)
        return str(sum(1 for line in lines if contains(line))), "count"

    if "aggregate" in params:
        rows = read_rows(_table_lines(lines, params, "value"), TableFormat.of(params))
        if not rows:
            raise ExtractionError(f"No values in {table_name(params)}", "value")
        return _aggregate(
            rows,
            params["aggregate"],
            params["field"],
            params["file"],
        ), "value"

    line = _select_line(lines, params, "value")

    # Extract the value based on field, column, or field_re/field_im
    if "field" in params:
        text = _extract_field(line, params["field"], "value")
        return complex_part(text) if parse_number(params.get("value")) is not None else text, "value"

    if "column" in params:
        value = extract_column_from_line(line, params["column"])
        if value is None:
            raise ExtractionError(f"No column {params['column']} in line '{line.rstrip()}'", "value")
        if number := number_cut_by_column(line, params["column"]):
            raise ExtractionError(f"Column {params['column']} is inside the number '{number}'", "value")
        return value, "value"

    if "field_re" not in params:
        return _extract_group(line, params["regex"]), "value"

    real_field = _extract_field(line, params["field_re"], "value")
    imag_field = _extract_field(line, params["field_im"], "value")
    real_part, imag_part = parse_number(complex_part(real_field)), parse_number(complex_part(imag_field))
    if real_part is None or imag_part is None:
        raise ExtractionError(f"'{real_field}' and '{imag_field}' are not both numbers", "value")
    # Unlike the square root of the sum of the squares, hypot does not overflow
    precision = max(get_precision(complex_part(real_field)), get_precision(complex_part(imag_field)))
    magnitude = math.hypot(real_part, imag_part)
    return ComputedNumber(magnitude, precision if math.isfinite(magnitude) else 0.0), "value"


def _read_lines(path: Path, errors: str = "replace") -> list[str]:
    """Return the lines of a file, which are read again only if it changed, as many matches can read the same file.

    Args:
        path: File to read
        errors: What to do with the bytes that are not valid UTF-8, as for :func:`open`

    Raises:
        OSError: If the file cannot be read, or is not a regular one: reading a named pipe could wait for ever
    """
    status = path.stat()
    if not stat.S_ISREG(status.st_mode):
        raise OSError(errno.EINVAL, "not a regular file")
    return _read_version(path, errors, status.st_ino, status.st_ctime_ns, status.st_size)


@lru_cache(maxsize=4)
def _read_version(path: Path, errors: str, *_version: int) -> list[str]:
    """Return the lines of a version of a file, identified by its inode, the date of its last change and its size.

    A program can set the date of the content, but not that of the change of the inode.
    """
    with path.open("r", encoding="utf-8", errors=errors) as f:
        return f.readlines()


def read_table(path: Path) -> list[str]:
    """Return the lines of a table, in which different invalid bytes stay different."""
    return _read_lines(path, "backslashreplace")


def _handle_content_from_file(work_dir: Path, params: ChainMap[str, Any]) -> tuple[str, str]:
    """Read the file of the match and delegate to :func:`handle_content_matches`."""
    reference_key = "count" if "count" in params else "value"
    try:
        lines = _read_lines(work_dir / params["file"])
    except OSError as e:
        raise _cannot_read(params["file"], e, reference_key) from e

    return handle_content_matches(lines, params)


def handle_table_matches(work_dir: Path, params: ChainMap[str, Any], test_dir: Path) -> tuple[str, str]:
    """Compare a file, or one of its fields, with a reference file, value by value.

    Args:
        work_dir: Working directory, containing the file to examine
        params: Match parameters containing 'file', 'reference_file' and, for a single field, 'field'
        test_dir: Directory of the test file, containing the reference file

    Returns:
        Tuple of (calculated_value, reference_key), the calculated value being the name of the reference file

    Raises:
        ExtractionError: If the file cannot be read, or differs from the reference file
    """
    file, reference_file = params["file"], params["reference_file"]
    reference = read_table(test_dir / reference_file)
    try:
        calculated = read_table(work_dir / file)
    except OSError as e:
        raise _cannot_read(file, e, "reference_file") from e

    difference = find_table_difference(
        _table_lines(calculated, params, "reference_file"),
        reference,
        params.get("field"),
        params.get("tol"),
        params.get("rtol"),
        params.get("field_tol"),
        TableFormat.of(params),
    )
    if difference:
        raise ExtractionError(f"'{file}' differs from '{reference_file}': {difference}", "reference_file")
    return reference_file, "reference_file"


# ---------------------------------------------------------------------------
# Register built-in handlers
# ---------------------------------------------------------------------------

# Parameters finding a table inside a file
_TABLE_LOCATION = ("grep", "regex", "occurrence", "line", "lines")

_BUILTIN_TYPES += [
    MatchType(
        predicate=lambda params: "directory" in params,
        handler=handle_directory_matches,
        keys=frozenset({"directory", "count_files", "file_is_present", "file_is_missing"}),
        reference_keys=frozenset({"count_files", "file_is_present", "file_is_missing"}),
        non_updatable_keys=frozenset({"file_is_present", "file_is_missing"}),
    ),
    MatchType(
        predicate=lambda params: "file" in params and "size" in params,
        handler=handle_file_matches,
        keys=frozenset({"file", "size"}),
        reference_keys=frozenset({"size"}),
    ),
    MatchType(
        predicate=lambda params: "file" in params and "reference_file" in params,
        handler=handle_table_matches,
        keys=frozenset({"file", "field", "reference_file", "field_tol", "comment", "skip_lines", *_TABLE_LOCATION}),
        reference_keys=frozenset({"reference_file"}),
        non_updatable_keys=frozenset({"reference_file"}),
    ),
    MatchType(
        predicate=lambda params: "file" in params,
        handler=_handle_content_from_file,
        keys=frozenset(
            {
                *("file", "grep", "regex", "occurrence", "line"),
                *("field", "column", "field_re", "field_im", "aggregate", "value", "count"),
                *("comment", "skip_lines", "lines"),
            }
        ),
        reference_keys=frozenset({"value", "count"}),
    ),
]


# =============================================================================
# Main match entry point
# =============================================================================


def find_match_type(name: str, params: ChainMap[str, Any]) -> MatchType:
    """Return the first match type whose predicate accepts the parameters.

    Raises:
        UsageError: If there is none, or if a registered predicate raises an exception
    """
    for match_type in _all_types():
        try:
            if match_type.predicate(params):
                return match_type
        except Exception as e:
            raise UsageError(
                f"Match '{name}': a predicate registered by '{match_type.origin}' raised {type(e).__name__}: {e}"
            ) from e
    raise UsageError(f"Match '{name}' requires a 'file' or 'directory' parameter")


def is_table_match(name: str, params: ChainMap[str, Any]) -> bool:
    """Whether a match compares a file with a reference file, and is not of a registered type."""
    return find_match_type(name, params).handler is handle_table_matches


def check_parameters(params: ChainMap[str, Any], path: str, own_keys: Collection[str] = ()) -> ChainMap[str, Any]:
    """Check the parameters of a match, before anything is run, and return those to use.

    A registered match type checks the values of its parameters itself, but those it does not use are errors.

    Args:
        params: Parameters of the match, including the inherited ones
        path: Location of the match in the test file, for the error messages
        own_keys: Parameters written in the match itself, which must have an effect

    Returns:
        The parameters without the inherited ones that the match itself replaces, e.g. 'grep' if it has a 'regex'

    Raises:
        UsageError: If no match type accepts the parameters, or they are invalid
    """
    match_type = find_match_type(path, params)
    known_failure = MATCH_PARAMETERS["known_failure"]
    if not known_failure.accepts(params.get("known_failure")):
        raise UsageError(f"Match '{path}': 'known_failure' must be {known_failure.description}")
    if match_type.module is None:
        params = drop_overridden(params, own_keys)
        # A 'file' instead of an inherited 'directory' changes the type
        find_match_type(path, params)
        check_match_parameters(params, path, own_keys)
    elif match_type.keys:
        for key in own_keys:
            if key not in match_type.keys | _COMMON_KEYS | {"file", "directory"}:
                raise UsageError(
                    f"Match '{path}': '{key}' has no effect, as it is not one of the 'keys' of the match type "
                    f"registered by '{match_type.origin}'"
                )
    return params


def check_tolerances(elements: Collection[ChainMap[str, Any]], path: str, own_keys: Collection[str]) -> None:
    """Check that the tolerances written in a match apply to at least one of its *elements*.

    Args:
        elements: Parameters of each element, as returned by :func:`check_parameters`
        path: Location of the match in the test file, for the error messages
        own_keys: Parameters written in the match itself

    Raises:
        UsageError: If a tolerance has no effect
    """
    for key in ("tol", "rtol"):
        users = [params for params in elements if params.get(key) is not None]
        if key in own_keys and users and not any(_has_tolerance(params, path) for params in users):
            raise UsageError(
                f"Match '{path}': '{key}' has no effect, as the reference is not a number (one in quotes is a text)"
            )


def _has_tolerance(params: ChainMap[str, Any], path: str) -> bool:
    """Whether the reference of a match is a number, or that of a registered type, which is not known."""
    if find_match_type(path, params).module is not None:
        return True
    if not {"file_is_present", "file_is_missing"}.isdisjoint(params):
        return False
    return "value" not in params or is_number(params["value"])


def is_left_over(params: ChainMap[str, Any], work_dir: Path, left_files: LeftFiles) -> bool:
    """Whether the match checks a file that the input did not write, without saying so with 'from_previous'."""
    if params.get("from_previous"):
        return False
    if "directory" in params:
        path = work_dir / params["directory"] / params.get("file_is_present", "")
    else:
        path = work_dir / params.get("file", "")
    return path in left_files


def _failed_match(name: str, params: ChainMap[str, Any], reason: str, reference_key: str | None = None) -> MatchResult:
    """Return the result of a match from which no value could be extracted."""
    key = reference_key or next((key for key in params if key in reference_keys()), None)
    return MatchResult(
        name, params, False, reference=params.get(key) if key else None, reference_key=key, reason=reason
    )


def _calculated_text(value: Any) -> str:
    """Return the value extracted by a handler as text. That of a number is exact, as the program did not print it."""
    if isinstance(value, Real | Decimal) and not isinstance(value, bool):
        # The types of numpy are written in another way
        return ComputedNumber(int(value) if isinstance(value, Integral) else float(value))
    return value if isinstance(value, str) else str(value)


def _scaled_tolerances(params: Mapping[str, Any], factor: float) -> dict[str, Any]:
    """Return the tolerances of a match multiplied by a factor."""
    scaled: dict[str, Any] = {key: scale(params[key], factor) for key in ("tol", "rtol") if params.get(key)}
    if "field_tol" in params:
        scaled["field_tol"] = {field: scale(tolerance, factor) for field, tolerance in params["field_tol"].items()}
    return scaled


def match(
    name: str,
    params: ChainMap[str, Any],
    work_dir: Path,
    left_files: LeftFiles | None = None,
    test_dir: Path = Path(),
    tolerance_factor: float = 1,
) -> MatchResult:
    """Evaluate a match: extract its value and compare it against its reference.

    Args:
        name: Name of the match
        params: Configuration parameters (target, match type, expected value, …)
        work_dir: Working directory containing the target files
        left_files: Files that were in the working directory before the input ran
        test_dir: Directory of the test file, containing the reference files
        tolerance_factor: Factor multiplying the tolerances

    Returns:
        The result of the match, which failed when no value could be extracted.

    Raises:
        UsageError: If no handler accepts the parameters
    """
    match_type = find_match_type(name, params)
    scaled = params if tolerance_factor == 1 else params.new_child(_scaled_tolerances(params, tolerance_factor))
    handler = partial(match_type.handler, test_dir=test_dir) if match_type.needs_test_dir else match_type.handler
    try:
        if left_files and is_left_over(params, work_dir, left_files):
            raise ExtractionError(
                "The file was not written by this input, but by a previous one or copied from 'ExtraFiles': "
                "use 'from_previous: true' if this is intended"
            )
        # The parameters are used again for the other inputs, and a registered handler could change them
        own_params = scaled if match_type.module is None else scaled.new_child()
        calculated, reference_key = handler(work_dir, own_params)
        reference_value = params[reference_key]
    except ExtractionError as e:
        return _failed_match(name, params, str(e), e.reference_key)
    except (CliError, Interrupted):
        raise
    except (Exception, SystemExit) as e:
        if match_type.module is None:
            raise
        logging.debug(f"Error in a handler registered by '{match_type.origin}'", exc_info=True)
        reason = f"Error in the handler registered by '{match_type.origin}': {type(e).__name__}: {e}"
        return _failed_match(name, params, reason)

    calculated_value = _calculated_text(calculated)
    tolerance = absolute_tolerance(scaled.get("tol"), scaled.get("rtol"), reference_value)
    comparison = compare(calculated_value, reference_value, tolerance)
    return MatchResult(
        name,
        params,
        comparison.passed,
        calculated_value,
        reference_value,
        reference_key,
        tolerance,
        comparison.difference,
        comparison.precision,
        comparison.reason,
    )
