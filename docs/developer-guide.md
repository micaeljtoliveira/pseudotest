# Developer Guide

This guide is for contributors extending or maintaining `pseudotest`. The [Reference](reference.md) describes the
test file format, the command-line options and the exit codes, which are not repeated here.

## Project layout

```
pseudotest/
  cli_common.py         # Options, logging set-up and error handling of the entry points
  suite.py              # Runs of several test files, one after the other or at the same time
  cli_run.py            # Entry point: pseudotest
  cli_update.py         # Entry point: pseudotest-update
  cli_compare.py        # Entry point: pseudotest-compare
  cli_record.py         # Entry point: pseudotest-record
  __main__.py           # python -m pseudotest
  runner.py             # Top-level orchestration (PseudoTestRunner)
  preparation.py        # Loading of a test file and checks of its files, with one build or two
  schema.py             # Keys of the test files and match parameters, and the values they accept
  match_tree.py         # Tree of groups and matches of an input, checked and with inherited parameters
  executor.py           # Subprocess execution and workdir/file preparation
  left_files.py         # Files left in the working directory by the previous inputs
  matchers.py           # Match dispatch and built-in match handlers
  value_extractors.py   # Pure text extraction helpers
  comparator.py         # Number parsing, numeric/string comparison and tolerance behavior
  tables.py             # Comparison of a table of values with a reference file
  plugins.py            # Python files of a test file registering match types
  results.py            # MatchResult, InputResult and RunSummary, the outcomes of a match, an input and a run
  config_updater.py     # In-place YAML updates for tolerance/reference modes
  report.py             # Report entries and YAML serialization
  junit.py              # JUnit XML report of several test files
  build_comparator.py   # Comparison of the files written by two builds (BuildComparator)
  masks.py              # Text ignored by the comparison of two builds
  workers.py            # Processes running several test files at the same time
  failures.py           # Inputs that passed according to a report, for --failed
  known_failures.py     # Known failures that do not fail any more
  baseline_record.py    # Record of the outputs of a baseline: format, hashes and comparison
  config.py             # YAML loading, validation and writing, scope helpers, and broadcast expansion
  formatting.py         # Terminal output (Console): match results, failed executions, colors, and indentation
  exceptions.py         # Exception classes (including ExtractionError) and exit codes
tests/
  conftest.py              # Shared fixtures, including the `ws` workspace of the end-to-end tests
  test_e2e_run.py          # End-to-end tests: matches, input methods, execution
  test_e2e_report.py       # End-to-end tests: YAML report
  test_e2e_update.py       # End-to-end tests: pseudotest-update
  test_e2e_errors.py       # End-to-end tests: test-file errors, exit codes, installed scripts
  test_e2e_compare.py      # End-to-end tests: pseudotest-compare
  test_e2e_compare_suite.py # End-to-end tests: pseudotest-compare with several test files
  test_e2e_record.py       # End-to-end tests: pseudotest-record
  test_e2e_suite.py        # End-to-end tests: selected inputs, several test files, plugins, JUnit report
  test_e2e_selection.py    # End-to-end tests: options selecting and listing the tests
  test_e2e_options.py      # End-to-end tests: tolerance factor, processors of the jobs, directories of failures
  test_docs.py             # Checks of the YAML examples of the documentation
  test_runner.py           # Unit tests for the match tree and its evaluation
  test_left_files.py       # Unit tests for the files left by previous inputs
  test_matchers.py         # Unit tests for match handlers
  test_executor.py         # Unit tests for execution engine
  test_comparator.py       # Unit tests for comparison logic
  test_tables.py           # Unit tests for the comparison of tables
  test_config_updater.py   # Unit tests for match updates
  test_value_extractors.py # Unit tests for value extractors
  test_config.py           # Unit tests for configuration loading and parameter broadcasting
  test_workers.py          # Unit tests for the commands run at the same time
  test_results.py          # Unit tests for match results and run summaries
  test_cli_run.py          # Unit tests for the pseudotest entry point, logging and error handling
  test_cli_update.py       # Unit tests for the pseudotest-update entry point
  test_formatting.py       # Unit tests for output and display formatting
  test_report.py           # Unit tests for execution report
```

## Architecture overview

`PseudoTestRunner.run()` coordinates the full workflow:

1. Load the test file (`TestConfig.load`) and, unless the test is disabled, load its plugins and validate its inputs
   (`TestConfig.validate`) and their matches (`match_tree.parse_matches`).
2. Create a temporary working directory, shared by all the inputs.
3. For each input listed under `Inputs`, in `_run_input`:
   - Record the files left by the previous inputs (`LeftFiles`).
   - Run the executable with `TestExecutor` (copies files, builds the command, runs the subprocess).
   - Walk the match tree with `run_matches`, which evaluates each leaf match through `matchers.match()` (extract the
     value, compare, display) and applies the updates requested by `pseudotest-update`.
   - Collect the report entries.
4. Remove the working directory (in a `finally` block, so also on errors), unless `--preserve` is given.
5. Print the summary statistics, optionally write the updated test file and the YAML report, and return the
   `RunSummary` of the run, which counts the failed executions and holds the `MatchResult` of every match. The
   entry points exit with its `exit_code`.

The entry points give `suite.run_suite` a function that runs a test file: `cli_run.run_test`, with its own
`PseudoTestRunner`, or `cli_compare.compare_builds`. It is called once per test file, and a `TestFileResult` is
collected for each, from which the list of the test files and the JUnit report are written.

With `--jobs`, `workers.run_commands` runs one process per test file, which writes its report and its `TestFileResult`
to files of its own. The command prints and appends them in the order of the test files. When it is interrupted, it asks
the processes to end, and each one stops its executable and removes its working directory. With `--fail-fast`, it only
starts no other process. With `--max-processors`, each process has a size, and they start in their order when they fit.

`suite.py` reads the report of `--failed` once, and gives each test file the names of its own inputs that passed. With
the patterns and the labels, they make a `Selection` (`preparation.py`). A test file without any selected input raises
`NoInputError`, which is only an error if no other test file has one.

Key design choices:

- **Separation of concerns**: execution, matching, comparison, reporting, and updating are in distinct modules. Some
  dependencies remain: the report and the updater use the key sets of the matchers.
- **Predicate-based handler dispatch**: match handlers are registered with a predicate; the first one whose predicate
  returns `True` handles the match. This makes it possible to add match types without modifying existing code.
- **YAML round-trip via ruamel.yaml**: comments and formatting are preserved when `pseudotest-update` writes back to
  the test file.
- **ChainMap scoping**: an input inherits the top-level keys, and a match inherits the parameters of its groups.

### Comparison of two builds

`BuildComparator.run()`, behind `pseudotest-compare`, uses `TestConfig` and `TestExecutor` but not the runner:

1. Create a temporary directory with a working directory for each build. Each is renamed to `run` while its build runs,
   so that programs writing the path of their working directory give the same output with both.
2. For each input, run both builds, and compare the exit codes and the files. The digests of the files left by the
   previous input are kept, so that a file neither build touched is skipped, as are unchanged copies of the input and of
   the extra files. Those that `LeftFiles` knows are not even read, as they can be large. The outputs in the report are
   chosen from the files of the baseline alone, for `pseudotest-record`.
3. Compare files with `compare_contents`: `masks.mask_text` replaces the masked text by a null byte, which a text file
   does not contain, and the lines are then compared exactly, or with the tolerances of the file.

The executor is told to keep the copy of the input, which is removed after the comparison, so that a program that writes
its results over its input is compared too.

### Record of a baseline

`baseline_record.read_reports` makes the hash of a test file from the `Outputs` of its report: the SHA-256 of the sorted
lines `<input>\t<path>\t<digest>\n`, one per output, in UTF-8. This definition, like that of the digests in the report,
must not change, as every existing record would have to be written again.

## Development setup

```bash
pip install -e .[devel,test]
```

Recommended checks before committing:

```bash
pytest
ruff check .
ruff format .
mypy
```

A pre-commit hook for the ruff checks is available and it is strongly recommended to activate it.

`pytest` also runs the examples of the docstrings as doctests and reports the coverage, which is 100%, as
configured in `pyproject.toml`. Warnings are errors. Add `--cov-report=html` for a browsable coverage report in
`htmlcov/`.

## Errors and exit codes

User errors raise `UsageError` (a `CliError` with exit code 2):

- `TestConfig.load`: missing or invalid test file or file of `Defaults`, no `Name`, invalid top-level key.
- `TestConfig.validate`: missing `Inputs`, invalid key of an input, `rename` without `RenameTo`, a needed input that
  does not come before.
- `match_tree.parse_matches`: a match that is not a mapping, an unknown match parameter, parameters without a match, a
  match named after a parameter, or two matches with the same name.
- `matchers.check_parameters`: no `file` or `directory`, and, for the built-in match types, missing, conflicting or
  invalid parameters.
- `plugins.load_plugins`: missing plugin, or one that raises an exception or exits.
- `TestConfig.select_inputs`: no input matches the patterns, or `check_labels`, the test has none of the labels. This
  `NoInputError` is not an error for `suite.run_suite`
  if another test file has such an input.
- `TestExecutor`: no `Executable`, executable missing or not executable, missing input or extra file, two files with the
  same name in the working directory. `check_files` finds them before the first input runs.
- `match_tree.check_reference_files`: reference file missing or without values, for the inputs to run.

The keys, the parameters and the types of their values are in the tables of `schema.py`, which is the only place to
change to add one, besides the reference. Handlers can rely on these checks.

The entry points add their shared arguments with `cli_common.add_common_arguments`, and run the test with
`suite.run_suite`, which passes each run to `cli_common.handle_errors`. It turns a `CliError` into its exit code with a
one-line `ERROR:` message, and any other exception, including a `SystemExit` that does not come from a signal, into
`ExitCode.INTERNAL` (99). With `-vv`, the traceback is printed too. `config.write_file` raises a plain `CliError`, with
the exit code `ExitCode.RUNTIME` (3).

## Configuration scoping

`TestConfig.input_scope(input_name)` returns a `ChainMap` with three layers:

1. The parameters of the input (the mapping under `Inputs.<name>`, empty when the input has none).
2. The top-level keys of the test file.
3. Those of the files of `Defaults`, read by `TestConfig.load`, in which the paths of the files are absolute.

Any key of the input shadows the same top-level key, and missing keys fall through to the next layer. The last two
layers are `TestConfig.settings`. Only the second one, `TestConfig.data`, is written by `pseudotest-update`.

### Match tree

`match_tree.parse_matches(scope, path)` turns a `Matches` mapping into a tree of `MatchGroup` and `MatchLeaf`:

- Keys in `reserved_keys()` are parameters of the current scope, inherited by its matches. A reserved key holding a
  mapping is an error: a match cannot be named after a parameter.
- A match is a **group** if it contains a mapping under a key that is not a parameter. Its parameters are chained in
  front of the inherited ones and `parse_matches` recurses into it.
- Otherwise it is a **leaf**: all its keys must be in `reserved_keys()`. It holds the name and the parameters of each of
  its elements, of which there are several for a broadcast match.

`PseudoTestRunner.run_matches` evaluates the tree. It is built twice: for all the inputs before the first one runs, to
find the errors, and for each input before its evaluation, as an update can change the matches shared by the inputs.

`path` (e.g. `Inputs > input.txt > Matches > energy`) locates the match in the error messages.

### Broadcast parameter expansion

`broadcast_params(params)` detects list-valued keys and expands the `ChainMap` into one `ChainMap` per list index:

- All list-valued keys must have the same length; a `UsageError` is raised otherwise.
- Scalar keys are copied unchanged into every expanded `ChainMap`.

Each element is named after its `match` value, or `name[i]` when there is no `match` list and several elements.

```python
params = ChainMap({"file": ["a.txt", "b.txt"], "field": 2, "value": [1.0, 2.0]})
result = broadcast_params(params)
# result[0] = {"file": "a.txt", "field": 2, "value": 1.0}
# result[1] = {"file": "b.txt", "field": 2, "value": 2.0}
```

## Match system internals

`pseudotest.matchers` maintains two lists of `MatchType` records, `_REGISTERED_TYPES` for the types registered with
`register_match_handler()`, and `_BUILTIN_TYPES` for the built-in ones. Each one has a predicate, a handler and its
keys. `match(name, params, work_dir)` calls the handler of the first type whose predicate returns `True` for the
parameters, trying the registered types before the built-in ones. The handler extracts the calculated value, which
`match()` compares with the reference value using `comparator.compare`. `match()` returns a `MatchResult` (see [Match
results](#match-results)), and does not display anything.

### Key sets

These functions join the keys of all the match types:

| Function | Purpose |
|---|---|
| `reserved_keys()` | All match parameters; tells parameters from match names, and rejects unknown parameters |
| `reference_keys()` | Keys that hold a reference value (`value`, `count`, `size`, `reference_file`, `count_files`, `file_is_present`, `file_is_missing`); used to report a match whose handler is not called |
| `internal_keys()` | Keys excluded from reports (`match`) |
| `non_updatable_keys()` | Reference keys that `pseudotest-update` must never modify in the test file (`reference_file`, whose content is replaced by `MatchUpdater.apply_tables`; `file_is_present`, `file_is_missing`) |

### Adding a new match type

Implement a handler with the signature:

```python
def my_handler(work_dir: Path, params: ChainMap[str, Any]) -> tuple[str | float, str]:
    """Return (calculated_value, reference_key).

    The calculated value is extracted from the files of the working directory, and the reference key is the parameter
    holding the reference value. A text has the precision of its digits, and a number is exact. Raise
    ExtractionError(reason, reference_key) when no value can be extracted, e.g. because a file or a pattern is missing:
    the match then fails with that reason.
    """
    ...
```

The handler finds its files from its parameters, relative to the working directory. To read a reference file too, give
it a third parameter called `test_dir`, without a default value, which receives the directory of the test file. Register
it:

```python
from pseudotest import register_match_handler

register_match_handler(
    predicate=lambda params: "my_key" in params,
    handler=my_handler,
    keys={"my_key", "my_ref"},  # all the keys used by this handler, including built-in ones such as "field"
    reference_keys={"my_ref"},  # key(s) holding the expected value
    internal_keys=set(),  # keys excluded from reports
    non_updatable_keys=set(),  # reference keys that must not be auto-updated
)
```

Every key of the new match type must be registered: a key that is not in `reserved_keys()` is rejected as an unknown
match parameter, and one of another match type as a parameter without effect.

Complete example — a handler that checks a file's line count:

```python
from collections import ChainMap
from pathlib import Path
from typing import Any

from pseudotest import ExtractionError, register_match_handler


def handle_line_count(work_dir: Path, params: ChainMap[str, Any]) -> tuple[int, str]:
    try:
        lines = (work_dir / params["file"]).read_text().splitlines()
    except OSError as e:
        raise ExtractionError(f"'{params['file']}' cannot be read: {e.strerror}", "line_count") from e
    return len(lines), "line_count"


register_match_handler(
    predicate=lambda params: "file" in params and "line_count" in params,
    handler=handle_line_count,
    keys={"file", "line_count"},
    reference_keys={"line_count"},
)
```

Registered handlers are tried before the built-in ones, so this handler takes the matches with `line_count` before
the built-in content handler, which takes any other match with `file`. It can then be used in YAML:

```yaml
Matches:
  output_lines:
    file: results.txt
    line_count: 42
```

A test file that lists the Python file, or a module of an installed package, in its `Plugins` can use the new match
type. `plugins.load_plugins` runs them, and forgets what they registered at the end of the run, so that they do not
change the other test files. It also forgets the modules next to the plugins, and the packages that are plugins or
registered match types, as Python would not run them again for the next test file. Any other module is kept, as many
compiled ones cannot be imported twice.

With the Python API, call `register_match_handler` before `PseudoTestRunner.run`.

To add a built-in match type instead, register it in `matchers.py`, describe its parameters in `schema.py`, and add
unit tests in `tests/test_matchers.py` and an end-to-end test in `tests/test_e2e_run.py`.

In version 0.3 and earlier, handlers had the signature `(target_path, params) -> (calculated_value, reference_value)`,
with the target path taken from `file` or `directory`, and returned `(None, None)` when no value could be extracted.

### Match results

A `results.MatchResult` holds everything known about an evaluated match: its name and parameters, whether it passed,
the calculated and reference values, the reference key, the tolerance, the difference of a numeric comparison, the
precision of the calculated value when the tolerance is smaller than it, and the reason of a failure. The runner
adds its groups and why it is known to fail, if it is, and passes each result to:

- `formatting.Console.match_result`, which prints the status of the match and, when it failed, the details;
- `ReportWriter.build_match_entry`, which builds its report entry;
- `MatchUpdater.apply`, which updates the test file, using the reference key of the result.

## Value extractors

`pseudotest.value_extractors` contains six pure functions with no I/O or side effects. Their docstrings have
examples, which are run as doctests.

- `get_target_line(lines, line_num)`: returns `lines[line_num]`, with Python indexing (0-based, negative from the
  end), or `None` when out of range. `matchers` converts the 1-based `line` parameter to this index.
- `find_occurrence(lines, contains, occurrence=1)`: returns the index of the line that is the given occurrence of those
  accepted by the function `contains`, counted from the end when negative, or `None` if there is no such line.
- `split_fields(line)`: returns the fields of a line, separated by whitespace or commas.
- `extract_field_from_line(line, field_num)`: splits `line` on whitespace sequences or commas (with optional
  surrounding whitespace) and returns the 1-based field, like `awk '{print $N}'`. Two consecutive commas give an
  empty string. Returns `None` for an out-of-range field.
- `extract_column_from_line(line, column_pos)`: like `cut -c<column_pos>- | awk '{print $1}'`, with tokens delimited by
  whitespace or commas. Returns `None` if `column_pos` exceeds the line length, and `""` if there is no token after
  that position.
- `number_cut_by_column(line, column_pos)`: returns the number that `column_pos` would cut, if any, which is an error.

## Execution internals

`TestExecutor.execute()` performs four steps, and returns an `ExecutionResult`:

1. **Resolve executable**: verifies the file exists at `exec_path/Executable` and has the execute bit.
2. **Prepare files**: copies the input file and each `ExtraFiles` entry from the test directory into `temp_dir`, flat,
   replacing the copies of the previous input. Directories are copied with their contents. The `LeftFiles` of the
   result are taken after that, so that a copy is only an output if the program changes it. The input keeps its file
   name, or is copied as `RenameTo` in `rename` mode. The originals are recorded in `files.sources`, for
   `pseudotest-compare`.
3. **Build command**: assembles the subprocess argument list, with the `Arguments` before the input. When `MPIEXEC` is
   set, splits it like a shell command (so that it can include options of the launcher) and prepends `[*launcher,
   <flag>, <Processors>]`, using the flag from `_MPI_NP_FLAG` (keyed by the basename of the launcher).
4. **Run subprocess**: runs inside `temp_dir`, capturing stdout and stderr to files named `stdout` and `stderr` in the
   working directory. The `exit_code` of the result is `None` for timeouts and launch failures, whose reason is in
   `error`. The process leads a new session, so that `_stop_group` can stop all the processes it started after a timeout
   or an interruption, including the signals that `cli_common` turns into `Interrupted`, a `SystemExit`: they get
   `SIGTERM`, which MPI launchers use to stop their own processes, then `SIGKILL`.
   When the executable ends by itself, those that it left in the background only get `SIGKILL`.

For `stdin` mode, the input file is passed as `stdin`, which is `/dev/null` in the other modes. In every mode, the
copied input file is then deleted from the working directory, so that it is not mistaken for an output by the matches
and the next inputs.

## Comparison and tolerance behavior

`comparator.parse_number` parses numbers, accepting Fortran exponents, with a `D` or without a letter. It is stricter
than `float()`, which accepts `1_000`. `compare(calculated, reference, tolerance)` returns a `Comparison` (passed,
difference, precision, reason), and dispatches on the type of the reference and on whether both values are numbers:

- **Boolean** reference: the calculated value is one of the spellings in `BOOL_STRINGS`.
- **Numeric**: `abs(calculated - reference) <= tol`, or `== 0.0` without `tol`, computed with `decimal`, as the
  difference between `1.1` and `1.0` is larger than `0.1` in binary. Equal infinities, two nans, and two numbers that
  are the same in double precision, as the reference is read, have a difference of `0.0`.
- **String**, also for a quoted reference: `str(calculated) == str(reference)`.

When `tol` is set and the precision implied by the string format of the calculated value
(`get_precision`) is coarser than `tol`, the match is **unconditionally failed**. For example, a
value printed as `1.234` has precision `0.001`; setting `tol: 1e-6` fails because the output cannot distinguish
differences smaller than `0.001`. The failure details show the tolerance and the effective precision instead of the
usual calculated/reference/difference lines, and suggest a minimum tolerance. Failure details are printed by
`formatting.Console.match_result`. A `ComputedNumber`, which is a text that the program did not print, such as a complex
magnitude or a number returned by a plugin, has its own precision.

A zero written in scientific notation (e.g. `0.00000000E+000`) has precision `0.0`: every non-zero value is written
with its own exponent, so the zero is exact and any tolerance is accepted for it. Without this, a match that is
exactly zero with one compiler and a rounding residue such as `4.2E-22` with another could not pass on both, and the
tolerance update jobs would undo each other. `inf` and `nan` are exact too, and so is an integer compared with an
integer.

## Config updater internals

`MatchUpdater(mode)`, where `mode` is an `UpdateMode` (`TOLERANCE`, `REFERENCE` or `REFERENCE_ALL`) or its value,
updates the matches of a run. Its method `apply(match_def, results)` iterates over the `MatchResult` of each broadcast
element and patches the raw ruamel.yaml dict in-place. Protected matches, non-updatable reference keys and extraction
failures are skipped.

**Tolerance mode** (`_update_tolerance`):

1. Computes `compute_tolerance(difference)`, except between integers, whose difference is exact, and takes the precision
   of the calculated value if it is larger, so that the match passes on the next run. Infinite or nan differences are
   skipped with a warning.
2. For a broadcast match, ensures `tol` in `match_def` is a list, in which each element starts with its own tolerance,
   then sets the element at the failing index. Otherwise, sets `tol` directly.

**Reference mode** (`_update_reference`):

1. Skips, with a warning, a reference inherited from a group, a numeric reference that the calculated value would
   replace with text or nan, and a reference already updated to another value for a previous input.
2. Writes the calculated value with `format_like`, i.e. in the notation and with the decimals of the reference, or with
   `cast_like`, i.e. as printed, if the rounding would use more than half of the tolerance.

`TestConfig.save` then writes the file. ruamel.yaml keeps the comments, but writes all the levels with the same
indentation, which is taken from the first input and the first list, and drops what is above a `---` line, which is
added again. Numbers are written as they were read: the constructor of `config.py` keeps their text in the attribute
`text`.

`cast_like` is also used by the report. Type mapping:

| Reference type | Result |
|---|---|
| `bool` (including ruamel's `ScalarBoolean`) | `True`/`False` from `true`/`yes`/`on` or `false`/`no`/`off`, any case |
| `float` | the number, with the digits of the calculated value; a plain float for `inf`/`nan` |
| `int` | `int` when the value is integral, `float` otherwise |
| quoted string | the calculated string, in the same quotes |
| anything else | the calculated string |

A value that cannot be parsed as the reference type is returned as a string.

## Report format internals

`ReportWriter.write(report_file, test_file_path, test_config_data, report_inputs)` serialises the report of one run to
YAML, keyed by `test_file_path` without a leading `./`, and appends it to `report_file` after a `---` separator
(standard YAML multi-document format). A disabled test is written with an empty `Inputs` mapping.

`build_input_entry` constructs:

```python
{
    "InputMethod": ...,
    "Processors": ...,
    "ExpectedFailure": ...,
    "Execution": "pass" | "fail",
    "Elapsed time": float,
    "reason": ...,          # only if the execution failed
    "Matches": { ... }      # only if it did not
}
```

`build_skipped_entry` gives the entry of an input that did not run.

`build_match_entry(result)` constructs one entry per match with:

- all non-internal parameters of the match, in their order, with the inherited ones first;
- the calculated value, cast with `cast_like`, under the reference key of the result, and the reference value under
  the `reference` key;
- `status`, `pass`, `fail` or `known failure`, and, for a failed match, the `reason`.

Keys in `INTERNAL_KEYS` (currently just `match`) are excluded.

## Testing strategy

- **Unit tests** target isolated modules: extractors, matchers, comparator, executor, updater, formatting, report,
  runner and the entry points.
- **End-to-end tests** (`test_e2e_*.py`) run the `main()` functions of the entry points on self-contained workspaces,
  and check the exit code, the output, and the test files and reports written. `test_e2e_errors.py` also runs the
  installed scripts in subprocesses.
- **Documentation tests** (`test_docs.py`) check that every `yaml` code block of the README and of the user
  documentation parses and uses only known keys.

The end-to-end tests use the `ws` fixture of `conftest.py`, a `Workspace` with a `bin/` directory for the
executables, an `input.txt` input file, and a `work/` directory for the working directories of the runs:

```python
def test_energy(ws):
    ws.mock({"results.txt": "Energy: -42.5000\n"})  # mock executable writing results.txt
    ws.matches("energy: {file: results.txt, grep: 'Energy:', field: 2, value: -42.5}")
    result = ws.run()  # or ws.update("-r"), with extra command-line arguments
    assert result.rc == ExitCode.OK
    assert "energy" in result.out  # standard output; result.log holds the log messages
```

`ws.mock()` writes a Python mock executable (so the tests run on any platform) with the files to write, its exit
code, outputs, and the files it requires. `ws.executable()` writes any other script, `ws.input()` and `ws.config()`
write input and test files, and `ws.load_matches()` and `ws.load_report()` read back the results. Check the output
of the runs, not only their exit codes.

Prefer adding tests close to the changed behavior. For a new match handler, add:

1. Unit test in `test_matchers.py` covering successful extraction, extraction failure (`ExtractionError`), and invalid
   parameters.
2. End-to-end test in `test_e2e_run.py` using a mock executable that writes the expected output format.

## Git workflow

The project follows [OneFlow](https://www.endoflineblog.com/oneflow-a-git-branching-model-and-workflow): `main` is the
only long-lived branch, and every other branch is short-lived and merged back into `main`. The instructions for coding
agents, in `AGENTS.md`, follow the same workflow.

### Features

Changes, including fixes for the next release, are made on a `feature/<short-description>` branch started from
`main`:

```bash
git switch -c feature/<short-description> main
git push -u origin feature/<short-description>
```

Open a pull request to `main`. When CI passes and the pull request is approved, merge it with a merge commit and
delete the branch. If `main` moved on, rebase the branch onto it before the pull request is reviewed, or merge `main`
into it afterwards.

### Releases

Versions follow [semantic versioning](https://semver.org/) for the [public API](reference.md#public-api), and are
taken from the git tags by setuptools_scm: no file holds the version.

1. Start a release branch from the commit of `main` to release, usually its tip:

    ```bash
    git switch -c release/X.Y.Z main
    ```

2. Commit the release changes on it. In `CHANGELOG.md`, rename `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`, with the
   date of the release, add an empty `[Unreleased]` section above it, and update the links at the end of the file.
   Only fixes found while preparing the release go to the release branch; features go to `main`.
3. Push the branch and open a pull request to `main`, so that CI runs on it.
4. When CI passes, tag the tip of the release branch and push the tag. The CD workflow then runs the CI again, builds
   the package from the tag and publishes it to PyPI:

    ```bash
    git tag vX.Y.Z release/X.Y.Z
    git push origin vX.Y.Z
    ```

5. Merge the pull request **with a merge commit**, not squashed or rebased: the tagged commit must be in the history of
   `main`, where setuptools_scm finds the tag of the last release. Then delete the branch. The documentation is
   deployed when `main` is updated.

### Hotfixes

A fix of a released version that cannot wait for the next release is made on a hotfix branch, started from the tag of
that release:

1. `git switch -c hotfix/X.Y.Z vX.Y.W`, where `vX.Y.W` is the tag of the release to fix.
2. Commit the fix, with its regression test, and a `[X.Y.Z] - YYYY-MM-DD` section of the changelog. When merging into
   `main`, keep both this section and the `[Unreleased]` one of `main`.
3. Push the branch, open a pull request to `main`, and, when CI passes, tag its tip `vX.Y.Z` and push the tag.
4. Merge the pull request with a merge commit, and delete the branch. If a release branch is open, merge the hotfix
   into it instead: the fix then reaches `main` with the release.

## Contribution checklist

1. Work on a `feature/` branch, see [Git workflow](#git-workflow).
2. Keep the [public API](reference.md#public-api) backward-compatible: an incompatible change needs a new major
   version. New public names are exported by `pseudotest/__init__.py`, and new public members of a class are listed in
   the reference. A new match parameter is not an incompatible change, as long as its name only has lowercase letters
   and underscores.
3. Add or update tests for new logic and edge cases.
4. Run `pytest`, `ruff check .`, `ruff format --check .` and `mypy`.
5. Update the user guide, the reference, and the changelog for any user-facing behavior change.
6. Keep match, update, and report semantics consistent.

## Documentation

The documentation is built with [Zensical](https://zensical.org/), from the sources in `docs/`:

```bash
pip install -e .[docs]
zensical serve      # live-reload preview at http://127.0.0.1:8000
zensical build --strict  # build static site to _site/, as in the CI
```

Navigation is defined in `mkdocs.yml`.
