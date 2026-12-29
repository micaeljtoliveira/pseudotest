"""What is done with a test file before its inputs run, with one build or two."""

from collections.abc import Iterable, Sequence
from pathlib import Path

from pseudotest.config import TestConfig, check_writable
from pseudotest.executor import TestExecutor
from pseudotest.formatting import Console


def open_test(
    test_file: Path, written_files: Iterable[str | Path | None], console: Console, labels: Sequence[str] = ()
) -> TestConfig:
    """Load a test file and print its name.

    Args:
        test_file: Test file
        written_files: Files written at the end, which must be writable, as the results of a long run would otherwise
            be lost. None is ignored
        console: Output of the command
        labels: Labels of which the test must have one, if there are some

    Raises:
        UsageError: If the test file, or one of its top-level keys, is not valid
        CliError: If a file cannot be written
        NoInputError: If the test has none of the *labels*
    """
    test_config = TestConfig()
    test_config.load(test_file)
    for file in written_files:
        if file:
            check_writable(Path(file))
    console.heading(f"{console.colors.BLUE}***** {test_config.name} *****{console.colors.RESET}", -1)
    test_config.check_labels(labels)
    return test_config


def select_inputs(
    test_config: TestConfig,
    patterns: Sequence[str],
    executor: TestExecutor,
    executable_directories: Iterable[Path | None],
) -> list[str]:
    """Return the names of the inputs to run, after checking that the files they need exist.

    Args:
        test_config: Test, whose inputs are valid
        patterns: Names of the inputs, or patterns, see :meth:`~pseudotest.config.TestConfig.select_inputs`
        executor: Executor of the inputs
        executable_directories: Directories containing the executables, or None for the default ones. The executables
            are not checked if there is none

    Raises:
        UsageError: If a file is missing, or no input is selected
    """
    names = test_config.select_inputs(patterns)
    directories = list(executable_directories)
    for name in names:
        # The files of a disabled input can be missing
        if test_config.disabled_reason(name):
            continue
        executor.check_files(test_config.input_scope(name), name, test_config.directory, directories)
    return names
