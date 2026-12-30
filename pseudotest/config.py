"""Test configuration loading and parameter broadcasting for pseudotest."""

import difflib
import glob
import io
import logging
import os
import re
import shutil
import tempfile
from collections import ChainMap
from collections.abc import Collection, Iterator, Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML, RoundTripConstructor, RoundTripRepresenter
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarfloat import ScalarFloat
from ruamel.yaml.scalarint import BinaryInt, HexCapsInt, HexInt, OctalInt, ScalarInt

from pseudotest.exceptions import CliError, NoInputError, UsageError
from pseudotest.schema import (
    DEFAULT_KEYS,
    IGNORED_PREFIX,
    INPUT_KEYS,
    TEST_FILE_KEYS,
    TOP_LEVEL_KEYS,
    check_keys,
    is_module_name,
)


class _Constructor(RoundTripConstructor):
    """Constructor keeping the text of the numbers in their attribute ``text``, unless Python writes them the same"""

    def construct_number(self, node: Any) -> Any:
        """Return a number, or a plain float for inf and nan"""
        number = self.construct_yaml_float(node)
        if isinstance(number, ScalarFloat):
            number.text = node.value  # type: ignore[attr-defined]
        return number

    def construct_integer(self, node: Any) -> Any:
        """Return an integer"""
        number = self.construct_yaml_int(node)
        if str(number) != node.value:
            # An attribute cannot be added to a plain integer, e.g. that of '+5'
            number = number if isinstance(number, ScalarInt) else ScalarInt(number)
            number.text = node.value  # type: ignore[union-attr]
        return number


class _Representer(RoundTripRepresenter):
    """Representer writing the numbers as they were read, as ruamel.yaml writes ``0.00E+00`` as ``0.00E+03``"""

    def represent_number(self, number: Any) -> Any:
        """Return the node of a number"""
        return self.represent_scalar("tag:yaml.org,2002:float", number.text, anchor=number.yaml_anchor(any=True))

    def represent_integer(self, number: Any) -> Any:
        """Return the node of an integer, which only has a text if Python writes it in another way"""
        text = getattr(number, "text", str(int(number)))
        return self.represent_scalar("tag:yaml.org,2002:int", text, anchor=number.yaml_anchor(any=True))


_Constructor.add_constructor("tag:yaml.org,2002:float", _Constructor.construct_number)
_Constructor.add_constructor("tag:yaml.org,2002:int", _Constructor.construct_integer)
_Representer.add_representer(ScalarFloat, _Representer.represent_number)
for _integer_type in (ScalarInt, BinaryInt, OctalInt, HexInt, HexCapsInt):
    _Representer.add_representer(_integer_type, _Representer.represent_integer)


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

# Any of these keys tells a test file from the other YAML files of a directory
_TEST_FILE_KEYS = {"Name", "Inputs"}
_TEST_FILE_KEY = re.compile(rf"""^["']?({"|".join(sorted(_TEST_FILE_KEYS))})["']?\s*:""", re.MULTILINE)
# Start of a line with a default key, in any of the YAML styles
_DEFAULTS_KEY = re.compile(rf"""^(?:\ufeff|&\S+ |[{{"'])*(?:{"|".join(DEFAULT_KEYS)})["']?\s*:""", re.MULTILINE)


def load_yaml(file: Path, description: str) -> tuple[str, Any]:
    """Read a YAML file

    Args:
        file: File to read
        description: What the file is, for the error messages

    Returns:
        The text of the file, with its line endings, and its content

    Raises:
        UsageError: If the file is missing or is not valid YAML
    """
    try:
        if not file.is_file():
            raise UsageError(f"{description.capitalize()} not found: {file}")
        with file.open(encoding="utf-8", newline="") as f:
            text = f.read()
        # With a reader of its own, as the version given by a %YAML line would apply to everything read or written later
        return text, _make_yaml().load(_with_newlines(text))
    except UsageError:
        raise
    except Exception as e:
        raise UsageError(f"Failed to load {description} {file}: {e}") from e


def _with_newlines(text: str) -> str:
    """Return a text whose lines end with a newline, as those that Python reads by default"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def matches_pattern(name: str, patterns: Collection[str], names: Collection[str]) -> bool:
    """Whether a name matches one of the *patterns*

    A pattern that is one of the *names*, which can contain brackets, only matches this name.
    """
    return name in patterns or any(fnmatchcase(name, pattern) for pattern in patterns if pattern not in names)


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


def own_keys(mapping: Mapping[str, Any]) -> list[str]:
    """Return the keys written in a mapping, without those merged from an anchor, which are inherited"""
    return [key for key, _ in mapping.non_merged_items()] if isinstance(mapping, CommentedMap) else list(mapping)


def merged_mappings(mapping: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """Yield the mappings merged into another one with ``<<``, at any depth"""
    for merged in getattr(mapping, "merge", ()):
        # Older versions of ruamel.yaml also give the position of the merge key
        source = merged[1] if isinstance(merged, tuple) else merged
        yield source
        yield from merged_mappings(source)


class TestConfig:
    """Class to load and store test configuration from YAML file"""

    # Not a test class, although its name matches pytest's discovery pattern
    __test__ = False

    def __init__(self) -> None:
        """Initialize a new TestConfig instance"""
        self.data: dict[str, Any] = {}
        # Top-level keys that come from other files
        self.defaults: dict[str, Any] = {}
        # Directory containing the test file, to which the other files are relative
        self.directory = Path()
        self._text = ""

    def load(self, file: Path) -> None:
        """Load configuration from a YAML file

        Raises:
            UsageError: If the file is missing, is not valid YAML, or its top-level keys are not valid
        """
        self._text, data = load_yaml(file, "test file")
        if not isinstance(data, dict):
            raise UsageError(f"Test file {file} must contain a mapping of test parameters")
        if "Name" not in data:
            raise UsageError(f"Test file {file} has no 'Name'")
        check_keys(data, TOP_LEVEL_KEYS, f"test file {file}")
        self.data = data
        self.defaults = _load_defaults(data, file)
        self.directory = file.resolve().parent

    @property
    def settings(self) -> ChainMap[str, Any]:
        """Top-level keys, including those that only the files of 'Defaults' have"""
        return ChainMap(self.data, self.defaults)

    @property
    def name(self) -> Any:
        """Name of the test, which can be a number"""
        return self.data["Name"]

    @property
    def enabled(self) -> bool:
        """Whether the test is enabled"""
        return self.disabled_reason() is None

    def disabled_reason(self, input_name: str | None = None) -> str | None:
        """Return why the test, or one of its inputs, does not run, or None if it does"""
        what, keys = ("Test", self.settings) if input_name is None else ("Input", self.data["Inputs"][input_name] or {})
        if not keys.get("Enabled", True):
            return f"{what} disabled"
        for condition in keys.get("RequiresEnvironment", []):
            name, equals, value = condition.partition("=")
            if os.environ.get(name, "") != value if equals else not os.environ.get(name):
                expected = repr(value) if equals else "set"
                return f"{what} disabled, as the environment variable {name} is not {expected}"
        return None

    def check_labels(self, labels: Sequence[str], excluded: Sequence[str] = ()) -> None:
        """Check that the test has one of the *labels*, unless there is none, and none of the *excluded* ones

        Raises:
            NoInputError: If it does not
        """
        own_labels = self.settings.get("Labels", [])
        if labels and not set(labels).intersection(own_labels):
            raise NoInputError("The test has none of the selected labels")
        if set(excluded).intersection(own_labels):
            raise NoInputError("The test has one of the excluded labels")

    def validate(self) -> None:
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
            if "\0" in input_name:
                raise UsageError(f"The name of input {input_name!r} has a null character")
            # An input without parameters (written 'input.txt:') is allowed
            if input_cfg is not None and not isinstance(input_cfg, Mapping):
                raise UsageError(f"Parameters of input '{input_name}' must be a mapping, got {input_cfg!r}")
            check_keys(input_cfg or {}, INPUT_KEYS, f"input '{input_name}'")
        self._check_input_files()
        self._check_dependencies()

    def _check_dependencies(self) -> None:
        """Check that each input comes after those that it needs"""
        previous: set[str] = set()
        for input_name in self.data["Inputs"]:
            for needed in self.input_scope(input_name).get("DependsOn", []):
                if needed not in previous:
                    raise UsageError(f"'DependsOn' of input '{input_name}': no input '{needed}' comes before it")
            previous.add(input_name)

    def _check_input_files(self) -> None:
        """Check that the inputs that are renamed have a new name, and that no name of a file is without effect"""
        renamed = [name for name in self.data["Inputs"] if self.input_scope(name).get("InputMethod") == "rename"]
        for input_name, input_cfg in self.data["Inputs"].items():
            if input_name in renamed and "RenameTo" not in self.input_scope(input_name):
                raise UsageError(f"Input '{input_name}' uses InputMethod 'rename' but has no 'RenameTo'")
            if input_name not in renamed and "RenameTo" in own_keys(input_cfg or {}):
                raise UsageError(f"'RenameTo' of input '{input_name}' has no effect without InputMethod 'rename'")
            if "File" in own_keys(input_cfg or {}) and self.input_scope(input_name).get("InputMethod") == "none":
                raise UsageError(f"'File' of input '{input_name}' has no effect with InputMethod 'none'")
        if "RenameTo" in self.data and not renamed:
            raise UsageError("'RenameTo' has no effect, as no input uses InputMethod 'rename'")

    def input_scope(self, input_name: str) -> ChainMap[str, Any]:
        """Get input scope from loaded data"""

        input_cfg = self.data["Inputs"].get(input_name) or {}

        return ChainMap(input_cfg, self.data, self.defaults)

    def select_inputs(
        self, patterns: Sequence[str] = (), needed: bool = True, passed: Collection[str] = ()
    ) -> list[str]:
        """Return the names of the inputs matching one of the *patterns*, or of all of them without patterns

        A pattern that is the name of an input, which can contain brackets, only matches this input. Those that already
        *passed* are left out. The inputs that the selected ones need are selected too, if *needed*.

        Raises:
            NoInputError: If no input matches, or all those that do already passed
        """
        names = list(self.data["Inputs"])
        selected = [name for name in names if matches_pattern(name, patterns, names)] if patterns else names
        if not selected:
            raise NoInputError(f"No input matches {' or '.join(map(repr, patterns))}")
        matching = len(selected)
        selected = [name for name in selected if name not in passed]
        if not selected:
            raise NoInputError("All the selected inputs already passed", matching)
        # The inputs that one needs come before it
        for name in reversed(names if needed else []):
            if name in selected:
                selected += self.input_scope(name).get("DependsOn", [])
        return [name for name in names if name in selected]

    def save(self, file: Path) -> None:
        """Write the configuration to a YAML file, with the comments and the indentation of the loaded one

        Raises:
            CliError: If the file cannot be written
        """
        write_file(file, self._dump())

    def changes(self, file: Path) -> str:
        """Return the differences between the loaded file and what :meth:`save` would write to *file*"""
        old, new = self._text, self._dump()
        # The endings that do not change would only make the differences harder to read
        return (
            text_changes(file, *map(_with_newlines, (old, new))) if self._has_crlf() else text_changes(file, old, new)
        )

    def _dump(self) -> str:
        """Return the text of the configuration"""
        writer = _make_yaml()
        # A disabled test can have no inputs
        inputs = self.data.get("Inputs") or CommentedMap()
        mapping = next((column for name in inputs if (column := _key_column(inputs, name))), None)
        if mapping and not inputs.fa.flow_style():
            writer.indent(mapping=mapping)
        sequence_offset = _sequence_offset(self.data) or 0
        writer.indent(sequence=sequence_offset + 2, offset=sequence_offset)

        out = io.StringIO()
        writer.dump(self.data, out)
        loaded, text = _with_newlines(self._text), out.getvalue()
        byte_order_mark = "\ufeff" if loaded.startswith("\ufeff") else ""
        start = _document_start(loaded.removeprefix(byte_order_mark))
        # A comment after the dashes is kept, but on its own line
        comment = start.rpartition("---")[2].strip()
        if comment and text.lstrip().startswith(comment):
            text = text.partition("\n")[2]
        # ruamel.yaml writes an end after some texts, which would be a second one
        text = byte_order_mark + start + re.sub(r"^\.\.\.\n\Z", "", text, flags=re.MULTILINE)
        comments, end = _document_end(loaded)
        text += end if text.endswith(f"\n{comments}") else comments + end
        return text.replace("\n", "\r\n") if self._has_crlf() else text

    def _has_crlf(self) -> bool:
        """Whether all the lines of the loaded file end with CRLF. A file with several line endings gets newlines."""
        return "\r\n" in self._text and not re.search(r"\r(?!\n)|(?<!\r)\n", self._text)


def _load_defaults(data: Mapping[str, Any], test_file: Path) -> dict[str, Any]:
    """Return the keys that a test file takes from the file of its 'Defaults', which can have 'Defaults' too

    Raises:
        UsageError: If one of the files is missing or not valid
    """
    defaults: dict[str, Any] = {}
    files = [test_file.resolve()]
    while "Defaults" in data:
        file = (files[-1].parent / data["Defaults"]).resolve()
        if file in files:
            raise UsageError(f"The 'Defaults' of {files[-1]} refer to {file}, which uses them")
        files.append(file)
        _, data = load_yaml(file, "defaults file")
        if not isinstance(data, Mapping):
            raise UsageError(f"Defaults file {file} must contain a mapping of test parameters")
        for key in TEST_FILE_KEYS:
            if key in data:
                raise UsageError(f"'{key}' can only be in a test file, and not in the defaults file {file}")
        check_keys(data, DEFAULT_KEYS, f"defaults file {file}")
        defaults = {key: _from_directory(key, value, file.parent) for key, value in data.items()} | defaults
    return defaults


def _from_directory(key: str, value: Any, directory: Path) -> Any:
    """Return the value of a key, in which the files relative to a directory have absolute paths"""
    if key == "Plugins":
        return [name if is_module_name(name, directory) else str(directory / name) for name in value]
    if key == "ExtraFiles":
        # Only the names written in the file are patterns, and not that of the directory
        is_pattern = [glob.has_magic(name) and not (directory / name).exists() for name in value]
        parents = [glob.escape(str(directory)) if pattern else directory for pattern in is_pattern]
        return [str(Path(parent, name)) for parent, name in zip(parents, value, strict=True)]
    return value


def text_changes(file: Path, old: str, new: str) -> str:
    """Return the differences between two versions of a file, in the unified format"""
    # These lines keep their endings, which can be the only change
    lines = difflib.unified_diff(list(io.StringIO(old)), list(io.StringIO(new)), str(file), str(file))
    return "\n".join(
        line.removesuffix("\n") if line.endswith("\n") else f"{line}\n\\ No newline at end of file" for line in lines
    )


def check_writable(file: Path) -> None:
    """Check that a file can be written, before the runs whose results it will have

    Raises:
        CliError: If it is a directory, if its directory is missing, or without the permission
    """
    try:
        problems = {
            "Is a directory": file.is_dir(),
            "No such file or directory": not file.parent.is_dir(),
            "Permission denied": not os.access(file if file.exists() else file.parent, os.W_OK),
        }
    except OSError as e:
        raise CliError(f"Cannot write {file}: {e.strerror}") from e
    for problem, found in problems.items():
        if found:
            raise CliError(f"Cannot write {file}: {problem}")


def _is_test_file(file: Path) -> bool:
    """Whether a YAML file of a directory is meant as a test file, even an incorrect one, whose errors are reported"""
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True
    # Most files are told apart without the long parsing, which the test files need again when they run
    if _TEST_FILE_KEY.search(text):
        return True
    if not any(key in text for key in _TEST_FILE_KEYS):
        return False
    try:
        _, content = load_yaml(file, "test file")
    except UsageError:
        # Several documents are not a mistake, contrary to a test file whose indentation is wrong
        return bool(_DEFAULTS_KEY.search(text))
    return isinstance(content, Mapping) and not _TEST_FILE_KEYS.isdisjoint(content)


def _has_defaults(file: Path) -> bool:
    """Whether a YAML file only has keys that test files can take from it"""
    # Most files are told apart without the long parsing
    if not _DEFAULTS_KEY.search(file.read_text(encoding="utf-8")):
        return False
    try:
        _, content = load_yaml(file, "defaults file")
    except UsageError:
        return False
    return isinstance(content, Mapping) and all(
        key in DEFAULT_KEYS or str(key).startswith(IGNORED_PREFIX) for key in content
    )


def _files_of_directory(directory: Path) -> Iterator[Path]:
    """Yield the YAML files of a directory that are not hidden, in the order of their names"""
    for file in sorted(directory.rglob("*")):
        hidden = any(part.startswith(".") for part in file.relative_to(directory).parts)
        if file.suffix in (".yaml", ".yml") and not hidden and file.is_file():
            yield file


def find_test_files(paths: Sequence[str]) -> list[str]:
    """Return the test files given on the command line, with each directory replaced by the test files it contains

    The files of a directory, and of its subdirectories, are in the order of their names. A file is only returned once,
    with the first of its paths. The YAML files of a directory that are not test files are skipped, with a warning,
    unless they only have default keys.

    Raises:
        UsageError: If a directory has no test file
    """
    files: dict[Path, str] = {}
    skipped: dict[Path, Path] = {}
    for path in paths:
        if not Path(path).is_dir():
            files.setdefault(Path(path).resolve(), path)
            continue
        found = False
        for file in _files_of_directory(Path(path)):
            if file.resolve() in files or _is_test_file(file):
                files.setdefault(file.resolve(), str(file))
                found = True
            else:
                skipped.setdefault(file.resolve(), file)
        if not found:
            raise UsageError(f"No test file in directory: {path}")
    for resolved, file in skipped.items():
        # One that is also named on the command line is run
        if resolved not in files and not _has_defaults(file):
            logging.warning(f"Skipping {file}, which is not a test file: it has no Name or Inputs")
    return list(files.values())


def write_file(file: Path, text: str, mode: str = "w") -> None:
    """Write *text* to a file, or append it with the mode ``"a"``

    The bytes that were read with the error handler ``surrogateescape`` are written back.

    Raises:
        CliError: If the file cannot be written
    """
    try:
        if mode == "w" and _is_replaceable(file):
            _replace_file(file.resolve(), text)
            return
        with file.open(mode, encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
    except OSError as e:
        raise CliError(f"Cannot write {file}: {e.strerror}") from e


def _is_replaceable(file: Path) -> bool:
    """Whether another file can take the place of an existing one without any other effect"""
    if not file.is_file():
        return False
    status = file.stat()
    # The other names of the file would keep the old content, and its owner or its group would change
    can_keep_group = os.geteuid() == 0 or status.st_gid in {os.getegid(), *os.getgroups()}
    is_simple = status.st_nlink == 1 and status.st_uid == os.geteuid() and can_keep_group
    return is_simple and all(os.access(path, os.W_OK) for path in (file, file.resolve().parent))


def _replace_file(file: Path, text: str) -> None:
    """Replace the content of a file at once, so that an interruption leaves either the old or the new one"""
    descriptor, name = tempfile.mkstemp(prefix=".pseudotest_", dir=file.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
        os.chown(temporary, -1, file.stat().st_gid)
        shutil.copymode(file, temporary)
        temporary.replace(file)
    finally:
        temporary.unlink(missing_ok=True)


def _document_start(text: str) -> str:
    """Return the ``---`` line at the start of a YAML file and what is above it, which ruamel.yaml drops"""
    found = re.match(r"(?:[ \t]*(?:#.*)?\n|%.*\n)*---[ \t]*(?:#.*)?\n", text)
    return found.group() if found else ""


def _document_end(text: str) -> tuple[str, str]:
    """Return the comments above the ``...`` line at the end of a YAML file, and this line with what is below it

    ruamel.yaml drops both, but the lines that look like comments can be the end of a text, which it writes.
    """
    found = re.search(r"^((?:[ \t]*(?:#.*)?\n)*)(\.\.\.(?:[ \t].*)?$)", text, re.MULTILINE)
    return (found.group(1), text[found.start(2) :]) if found else ("", "")


def _key_column(mapping: CommentedMap, key: Any) -> int | None:
    """Return the column where a key is written, or None if it comes from a merged anchor"""
    position = (mapping.lc.data or {}).get(key)
    return position[1] if position else None


def _sequence_offset(node: Any) -> int | None:
    """Return the indentation of the dashes of the first list written on several lines, from the key of the list"""
    if isinstance(node, CommentedMap):
        for key, value in node.items():
            column = _key_column(node, key)
            if column is None:
                continue
            if isinstance(value, CommentedSeq) and value and value.lc.data and not value.fa.flow_style():
                return max(value.lc.item(0)[1] - 2 - column, 0)
            offset = _sequence_offset(value)
            if offset is not None:
                return offset
    return None
