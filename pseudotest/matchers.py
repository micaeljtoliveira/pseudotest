"""Match handlers and extensible dispatch for pseudotest.

This module owns the mapping from match parameters to handler functions and the top-level ``match()`` entry point.
The actual value extraction and comparison live in dedicated modules.

New match types can be added by registering a handler function via ``register_match_handler()``.
"""

import math
import re
import sys
from collections import ChainMap
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from functools import lru_cache, partial
from itertools import chain
from pathlib import Path
from typing import Any

from pseudotest.comparator import absolute_tolerance, compare, complex_part, parse_number
from pseudotest.exceptions import ExtractionError, UsageError
from pseudotest.left_files import LeftFiles
from pseudotest.results import MatchResult
from pseudotest.schema import check_match_parameters, drop_overridden
from pseudotest.tables import find_table_difference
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
MatchHandler = Callable[[Path, ChainMap[str, Any]], tuple[str, str]]

# Handlers registered by users, which are evaluated before the built-in ones
_MATCH_HANDLERS: list[tuple[MatchPredicate, MatchHandler]] = []
_BUILTIN_MATCH_HANDLERS: list[tuple[MatchPredicate, MatchHandler]] = []

# Names of the modules that registered handlers
REGISTERING_MODULES: set[str] = set()

# Accumulated key sets. These are populated by register_match_handler()
RESERVED_KEYS: set[str] = set()
REFERENCE_KEYS: set[str] = set()
INTERNAL_KEYS: set[str] = set()
NON_UPDATABLE_KEYS: set[str] = set()


def _register_keys(
    keys: set[str] | None = None,
    reference_keys: set[str] | None = None,
    internal_keys: set[str] | None = None,
    non_updatable_keys: set[str] | None = None,
) -> None:
    """Add the keys of a match handler to the key sets, see :func:`register_match_handler`."""
    if keys:
        RESERVED_KEYS.update(keys)
    if reference_keys:
        REFERENCE_KEYS.update(reference_keys)
    if internal_keys:
        INTERNAL_KEYS.update(internal_keys)
        RESERVED_KEYS.update(internal_keys)
    if non_updatable_keys:
        NON_UPDATABLE_KEYS.update(non_updatable_keys)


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
                 holding the reference value. It raises
                 :class:`~pseudotest.exceptions.ExtractionError` when no
                 value can be extracted.
        keys: Parameter keys recognised by this handler
              (added to :data:`RESERVED_KEYS`).
        reference_keys: Subset of *keys* that hold a reference value
                        (added to :data:`REFERENCE_KEYS`).
        internal_keys: Subset of *keys* that are internal and should not
                       appear in reports (added to :data:`INTERNAL_KEYS`).
        non_updatable_keys: Subset of *reference_keys* whose values should
                            never be modified by ``pseudotest-update``
                            (added to :data:`NON_UPDATABLE_KEYS`).
    """
    _MATCH_HANDLERS.append((predicate, handler))
    REGISTERING_MODULES.add(sys._getframe(1).f_globals.get("__name__", ""))
    _register_keys(keys, reference_keys, internal_keys, non_updatable_keys)


@contextmanager
def preserve_registry() -> Iterator[None]:
    """Forget, at the end, the match handlers, their modules and the keys registered inside this context."""
    handlers = list(_MATCH_HANDLERS)
    # Restored in place, as other modules hold references to them
    key_sets = [REGISTERING_MODULES, RESERVED_KEYS, REFERENCE_KEYS, INTERNAL_KEYS, NON_UPDATABLE_KEYS]
    saved = [set(key_set) for key_set in key_sets]
    try:
        yield
    finally:
        _MATCH_HANDLERS[:] = handlers
        for key_set, keys in zip(key_sets, saved, strict=True):
            key_set.intersection_update(keys)


def _register_builtin_handler(predicate: MatchPredicate, handler: MatchHandler, **key_sets: set[str]) -> None:
    """Register a built-in match handler, evaluated after those registered with :func:`register_match_handler`."""
    _BUILTIN_MATCH_HANDLERS.append((predicate, handler))
    _register_keys(**key_sets)


# =============================================================================
# Built-in match handlers
# =============================================================================


def _cannot_read(name: str, error: OSError, reference_key: str) -> ExtractionError:
    """Return the extraction error of a file or directory *name* that cannot be read."""
    if isinstance(error, FileNotFoundError):
        return ExtractionError(f"'{name}' not found", reference_key)
    return ExtractionError(f"'{name}' cannot be read: {error.strerror}", reference_key)


def handle_directory_matches(work_dir: Path, params: ChainMap[str, Any]) -> tuple[str, str]:
    """Handle directory-based matches.

    Supports two types of directory operations:
    - file_is_present: Check if a specific file exists in the directory; the
      calculated value is the name of the file
    - count_files: Count the number of files (excluding subdirectories)

    Args:
        work_dir: Working directory, containing the directory to examine
        params: Match parameters containing 'directory', and either 'file_is_present' or 'count_files'

    Returns:
        Tuple of (calculated_value, reference_key)

    Raises:
        ExtractionError: If the file or the directory does not exist
    """
    directory = params["directory"]
    dirpath = work_dir / directory

    if "file_is_present" in params:
        filename = params["file_is_present"]
        # A file inside a missing directory is not present either
        if not (dirpath / filename).is_file():
            raise ExtractionError(f"'{filename}' not found in '{directory}'", "file_is_present")
        return filename, "file_is_present"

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


def _pattern(params: ChainMap[str, Any]) -> tuple[str, Callable[[str], object]]:
    """Return the text or the regular expression to search for, and the function searching for it in a line."""
    if "regex" in params:
        # Without the end of the line, which '\\s' would match
        search = re.compile(params["regex"]).search
        return params["regex"], lambda line: search(line.removesuffix("\n"))
    text = params["grep"]
    return text, lambda line: text in line


def _select_line(lines: list[str], params: ChainMap[str, Any], reference_key: str) -> str:
    """Return the line selected by the 'grep', 'regex', 'occurrence' and 'line' parameters.

    Raises:
        ExtractionError: If the line does not exist
    """
    file = params.get("file")
    if "grep" in params or "regex" in params:
        # With a pattern, 'line' is an offset from the line containing it
        pattern, contains = _pattern(params)
        occurrence = params.get("occurrence", 1)
        offset = params.get("line", 0)
        index = find_occurrence(lines, contains, occurrence)
        if index is None:
            found = sum(1 for line in lines if contains(line))
            detail = f", which has {found}" if found else ""
            what = f"Occurrence {occurrence} of '{pattern}'" if found else f"'{pattern}'"
            raise ExtractionError(f"{what} not found in '{file}'{detail}", reference_key)
        if not 0 <= index + offset < len(lines):
            raise ExtractionError(
                f"No line {offset:+d} from the line containing '{pattern}' in '{file}'", reference_key
            )
        return lines[index + offset]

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
    return str(math.hypot(real_part, imag_part)), "value"


def _read_lines(path: Path, errors: str = "replace") -> list[str]:
    """Return the lines of a file, which are read again only if it changed, as many matches can read the same file.

    Args:
        path: File to read
        errors: What to do with the bytes that are not valid UTF-8, as for :func:`open`
    """
    status = path.stat()
    return _read_version(path, errors, status.st_ino, status.st_ctime_ns, status.st_size)


@lru_cache(maxsize=4)
def _read_version(path: Path, errors: str, *_version: int) -> list[str]:
    """Return the lines of a version of a file, identified by its inode, the date of its last change and its size.

    A program can set the date of the content, but not that of the change of the inode.
    """
    with path.open("r", errors=errors) as f:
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


def handle_table_matches(work_dir: Path, params: ChainMap[str, Any], test_dir: Path = Path()) -> tuple[str, str]:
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
        calculated, reference, params.get("field"), params.get("tol"), params.get("rtol")
    )
    if difference:
        raise ExtractionError(f"'{file}' differs from '{reference_file}': {difference}", "reference_file")
    return reference_file, "reference_file"


# ---------------------------------------------------------------------------
# Register built-in handlers
# ---------------------------------------------------------------------------

# Shared keys used across all handlers
_register_keys(keys={"tol", "rtol", "protected", "from_previous"}, internal_keys={"match"})

_register_builtin_handler(
    predicate=lambda params: "directory" in params,
    handler=handle_directory_matches,
    keys={"directory", "count_files", "file_is_present"},
    reference_keys={"count_files", "file_is_present"},
    non_updatable_keys={"file_is_present"},
)
_register_builtin_handler(
    predicate=lambda params: "file" in params and "size" in params,
    handler=handle_file_matches,
    keys={"file", "size"},
    reference_keys={"size"},
)
_register_builtin_handler(
    predicate=lambda params: "file" in params and "reference_file" in params,
    handler=handle_table_matches,
    keys={"reference_file"},
    reference_keys={"reference_file"},
    non_updatable_keys={"reference_file"},
)
_register_builtin_handler(
    predicate=lambda params: "file" in params,
    handler=_handle_content_from_file,
    keys={"file", "grep", "regex", "occurrence", "field", "column", "line", "field_re", "field_im", "value", "count"},
    reference_keys={"value", "count"},
)


# =============================================================================
# Main match entry point
# =============================================================================


def find_handler(name: str, params: ChainMap[str, Any]) -> MatchHandler:
    """Return the first registered handler whose predicate accepts the parameters.

    Raises:
        UsageError: If no handler accepts the parameters
    """
    for predicate, handler in chain(_MATCH_HANDLERS, _BUILTIN_MATCH_HANDLERS):
        if predicate(params):
            return handler
    raise UsageError(f"Match '{name}' requires a 'file' or 'directory' parameter")


def check_parameters(params: ChainMap[str, Any], path: str, own_keys: Collection[str] = ()) -> ChainMap[str, Any]:
    """Check the parameters of a match, before anything is run, and return those to use.

    Only the parameters of the built-in match types are known, so a registered handler checks its own.

    Args:
        params: Parameters of the match, including the inherited ones
        path: Location of the match in the test file, for the error messages
        own_keys: Parameters written in the match itself, which must have an effect

    Returns:
        The parameters without the inherited ones that the match itself replaces, e.g. 'grep' if it has a 'regex'

    Raises:
        UsageError: If no handler accepts the parameters, or they are invalid
    """
    handler = find_handler(path, params)
    if any(handler is builtin for _, builtin in _BUILTIN_MATCH_HANDLERS):
        params = drop_overridden(params, own_keys)
        check_match_parameters(params, path, own_keys)
    return params


def _is_left_over(params: ChainMap[str, Any], work_dir: Path, left_files: LeftFiles) -> bool:
    """Whether the match checks a file that the input did not write, without saying so with 'from_previous'."""
    if params.get("from_previous"):
        return False
    if "directory" in params:
        path = work_dir / params["directory"] / params.get("file_is_present", "")
    else:
        path = work_dir / params.get("file", "")
    return path in left_files


def match(
    name: str,
    params: ChainMap[str, Any],
    work_dir: Path,
    left_files: LeftFiles | None = None,
    test_dir: Path = Path(),
) -> MatchResult:
    """Evaluate a match: extract its value and compare it against its reference.

    Args:
        name: Name of the match
        params: Configuration parameters (target, match type, expected value, …)
        work_dir: Working directory containing the target files
        left_files: Files that were in the working directory before the input ran
        test_dir: Directory of the test file, containing the reference files

    Returns:
        The result of the match, which failed when no value could be extracted.

    Raises:
        UsageError: If no handler accepts the parameters
    """
    handler = find_handler(name, params)
    if handler is handle_table_matches:
        handler = partial(handle_table_matches, test_dir=test_dir)
    try:
        if left_files and _is_left_over(params, work_dir, left_files):
            raise ExtractionError(
                "The file was not written by this input, but by a previous one or copied from 'ExtraFiles': "
                "use 'from_previous: true' if this is intended",
                next((key for key in params if key in REFERENCE_KEYS), None),
            )
        calculated_value, reference_key = handler(work_dir, params)
    except ExtractionError as e:
        reference = params.get(e.reference_key) if e.reference_key else None
        return MatchResult(name, params, False, reference=reference, reference_key=e.reference_key, reason=str(e))

    reference_value = params[reference_key]
    tolerance = absolute_tolerance(params.get("tol"), params.get("rtol"), reference_value)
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
