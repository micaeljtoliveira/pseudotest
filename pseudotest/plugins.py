"""Python files registering the match types that a test file uses."""

import importlib.util
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from pseudotest.exceptions import UsageError
from pseudotest.matchers import preserve_registry


@contextmanager
def load_plugins(files: Iterable[Path]) -> Iterator[None]:
    """Run Python files, which can call :func:`~pseudotest.matchers.register_match_handler`.

    What they register is forgotten at the end, so that it does not change the other test files run by the same command.

    Raises:
        UsageError: If a file is missing or raises an exception
    """
    with preserve_registry():
        for file in files:
            _run_file(file)
        yield


def _run_file(file: Path) -> None:
    """Import the Python file *file* as a module, whatever its directory."""
    name = f"pseudotest_plugin_{file.stem}"
    if not file.is_file():
        raise UsageError(f"Plugin not found: {file}")
    spec = importlib.util.spec_from_file_location(name, file)
    if spec is None or spec.loader is None:
        raise UsageError(f"Plugin {file} is not a Python file")
    module = importlib.util.module_from_spec(spec)
    # Needed by some modules of the standard library, e.g. dataclasses
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        raise UsageError(f"Failed to load plugin {file}: {type(e).__name__}: {e}") from e
