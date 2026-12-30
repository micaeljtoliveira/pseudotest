"""Python files and modules registering the match types that a test file uses."""

import importlib
import importlib.util
import re
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from pseudotest.exceptions import Interrupted, UsageError
from pseudotest.matchers import PLUGIN_PREFIX, preserve_registry, registering_modules

_MODULE = re.compile(r"[^\W\d]\w*(\.[^\W\d]\w*)*")


@contextmanager
def load_plugins(names: Iterable[str], directory: Path) -> Iterator[None]:
    """Run Python files and import modules, which can call :func:`~pseudotest.matchers.register_match_handler`.

    What they register is forgotten at the end, so that it does not change the other test files run by the same command.

    Args:
        names: Files, or modules of installed packages, whose names do not end in ``.py``
        directory: Directory of the test file, to which the files are relative

    Raises:
        UsageError: If a plugin is missing or raises an exception
    """
    known_modules = set(sys.modules)
    directories = set()
    modules = set()
    with preserve_registry():
        try:
            for name in names:
                file = directory / name
                if _MODULE.fullmatch(name) and file.suffix != ".py" and not file.is_file():
                    modules.add(name)
                    _import_module(name, directory)
                else:
                    directories.add(file.parent)
                    _run_file(file)
            yield
        finally:
            _forget_modules(known_modules, directories, modules)


def _import_module(name: str, directory: Path) -> None:
    """Import a module of an installed package, whose name could also be that of a file of *directory* without '.py'."""
    try:
        importlib.import_module(name)
    except Interrupted:
        raise
    except (Exception, SystemExit) as e:
        hint = f". The file is '{name}.py'" if (directory / f"{name}.py").is_file() else ""
        raise UsageError(f"Failed to import plugin '{name}': {type(e).__name__}: {e}{hint}") from e


def _run_file(file: Path) -> None:
    """Import the Python file *file* as a module, whatever its directory."""
    name = f"{PLUGIN_PREFIX}{file.stem}"
    if not file.is_file():
        raise UsageError(f"Plugin not found: {file}")
    spec = importlib.util.spec_from_file_location(name, file)
    if spec is None or spec.loader is None:
        raise UsageError(f"Plugin {file} is not a Python file")
    module = importlib.util.module_from_spec(spec)
    # Needed by some modules of the standard library, e.g. dataclasses
    sys.modules[name] = module
    # A plugin can import the files next to it, like a script
    path = list(sys.path)
    sys.path.insert(0, str(file.parent))
    try:
        spec.loader.exec_module(module)
    except Interrupted:
        raise
    except (Exception, SystemExit) as e:
        raise UsageError(f"Failed to load plugin {file}: {type(e).__name__}: {e}") from e
    finally:
        sys.path[:] = path


def _forget_modules(known: set[str], directories: set[Path], modules: set[str]) -> None:
    """Forget the modules imported by the plugins that must run again for another test file.

    These are the packages that registered match types or are plugins themselves, and the files next to
    the plugins, as another directory can have different ones with the same names. The others are kept, as many compiled
    modules cannot be imported twice.

    Args:
        known: Modules that were already imported before the plugins
        directories: Directories of the plugins that are files
        modules: Plugins that are modules
    """
    imported = set(sys.modules) - known
    packages = {name.partition(".")[0] for name in registering_modules() | modules}
    for name in imported:
        file = Path(getattr(sys.modules[name], "__file__", None) or "")
        # A package is known by its directory
        location = file.parent if file.name == "__init__.py" else file
        if "." not in name and location.parent in directories:
            packages.add(name)
    for name in imported:
        if name.partition(".")[0] in packages:
            del sys.modules[name]
