# Reference

This page lists every key of a test file, every match parameter, the command-line options, the exit codes and the
report format. The [User Guide](user-guide.md) explains how to use them.

## Test file keys

Keys marked *both* can be set at the top level, as a default for every input, or in an input, for that input only.
Any other key is an error, except those starting with `x-`, which are ignored and can hold YAML anchors. The whole test
file is checked before the first input runs.

Test files follow YAML 1.2, in which only `true` and `false` are booleans: `yes`, `no`, `on` and `off` are strings, and
an error where a bool is expected.

| Key | Where | Type | Default | Description |
|---|---|---|---|---|
| `Name` | top | string | required | Name of the test, printed as a header and written to the report |
| `Defaults` | top | string | — | YAML file, relative to the directory of the test file, with the top-level keys that the test file does not have, see [below](#defaults-file) |
| `Enabled` | both | bool | `true` | `false` skips the whole test file, which then passes, or only an input. It is not a default for the inputs: they cannot enable a disabled test file |
| `Labels` | top | list of strings | `[]` | Labels of the test file, to select it with `--label` |
| `Plugins` | top | list of strings | `[]` | Python files, relative to the directory of the test file and ending in `.py`, or modules of installed packages, e.g. `mypackage.matches`, that register new match types, see [Match types of your own](user-guide.md#match-types-of-your-own) |
| `Inputs` | top | mapping | required | Inputs, at least one, each with its parameters (which may be empty). They run in the order they are listed. The name of an input is that of its input file, relative to the directory of the test file, unless it has a `File` or the `InputMethod` is `none` |
| `File` | input | string | name of the input | Input file, relative to the directory of the test file. Several inputs can have the same one |
| `DependsOn` | input | list of strings | `[]` | Names of inputs, which must come before this one. If the execution of one of them failed, or if it did not run, this input is skipped, which is not a failure in itself. With `pseudotest-compare`, only the executions with the baseline count. Selecting an input with `--input` also selects those it needs |
| `RequiresEnvironment` | both | list of strings | `[]` | Environment variables of the command, `NAME`, which must have a value, or `NAME=value`, which must have this one. Otherwise, as with `Enabled: false`, the test file or the input is skipped. The conditions of the test file and of the input must all be met |
| `Executable` | both | string | required | Executable looked up in the `-D/--directory` directory, or without the option in the current directory and in those of `PATH`; an absolute path is used as is |
| `Arguments` | both | list of strings or ints | `[]` | Arguments of the executable, as written, always before the input file |
| `Environment` | both | mapping of strings or ints | `{}` | Environment variables of the executable, added to those of the command |
| `InputMethod` | both | `argument`, `stdin`, `rename` or `none` | `argument` | How the executable receives the input file, see [Input methods](#input-methods) |
| `RenameTo` | both | string | — | Name the input file is copied to, without a directory; required with `InputMethod: rename`, and an error without it |
| `ExtraFiles` | both | list of strings | `[]` | Files, directories, or patterns such as `basis/*.gbs`, relative to the directory of the test file, copied into the working directory before the input runs. Directories are copied with their contents, including the targets of symbolic links. Two different files cannot have the same name there, nor be called `stdout` or `stderr`. In a pattern, `*` does not match the files starting with a dot, and `**` is the same as `*`. The files are copied again before each input |
| `Processors` | both | int | `1` | Number of MPI processes; used only when `MPIEXEC` is set, although the report always gives it |
| `Timeout` | both | number | `--timeout` | Timeout of the execution, in seconds; it always overrides the option. `--timeout-factor` multiplies both |
| `ExpectedFailure` | both | bool or int | `false` | `true` when the executable must fail, i.e. end with a non-zero exit code, or the exact exit code that it must have, which is minus the number of the signal after a crash, e.g. `-11` for a segmentation fault. A successful run is then a failure, and so are a timeout and an executable that cannot be started |
| `KnownFailure` | input | string | — | Why the input is known to fail. A failure of its execution or of its matches does not fail the test, see [Known failures](#known-failures) |
| `Matches` | both | mapping | none | Checks of the outputs, see [Match parameters](#match-parameters). The `Matches` of an input replace the top-level ones as a whole |

The value of an input replaces the top-level one as a whole, also for lists and mappings.

### Defaults file

The file of `Defaults` can have any top-level key except `Name`, `Inputs` and `Matches`, which are errors. They are used
as if they were written in the test file, unless it has the same key, whose value then replaces the default one as a
whole. The names in its `Plugins` and `ExtraFiles` are relative to its own directory. It can have `Defaults` too, i.e.
take keys from a third file, also relative to its own directory.

### Input methods

| `InputMethod` | Command run in the working directory |
|---|---|
| `argument` | `solver.x case_01.in`, or `solver.x --fast -i case_01.in` with `Arguments: [--fast, -i]` |
| `stdin` | `solver.x < case_01.in` |
| `rename` | `solver.x`, with the input copied to the `RenameTo` name |
| `none` | `solver.x`, without any input file |

With `MPIEXEC` set, the command is prefixed by the launcher, see [Environment variables](#environment-variables).

## Match parameters

A match whose value contains other matches is a *group*: its parameters are inherited by all the matches it contains,
which can override them. Any other match is a *leaf* and is evaluated; it can only contain the parameters below.

| Parameter | Used by | Description |
|---|---|---|
| `file` | file, table and content matches | File to check, relative to the working directory, e.g. `results.txt` or `stdout` |
| `directory` | directory matches | Directory to check, relative to the working directory |
| `grep` | content and table matches | Text to search for (case-sensitive substring); the first line containing it is selected |
| `regex` | content and table matches | Python regular expression to search for, instead of `grep`. Without `field`, `column` or `field_re`, the text matched by its first group is the value |
| `occurrence` | content and table matches with `grep` or `regex` | Which of the lines containing the text is selected: 1-based, or counted from the end when negative (`-1` is the last one). The default is `1` |
| `line` | content and table matches | Without `grep` or `regex`: 1-based line number, or counted from the end when negative (`-1` is the last line); `0` is an error. With them: offset from the line they select (`0` is that line, `1` the next one, `-1` the previous one). For a table, only with them: offset of its first line, by default `1` |
| `lines` | table matches, `aggregate`, with `grep` or `regex` | Number of lines of the table, with the comments and the empty lines. By default, the table ends at the first empty line, and a single empty line before it is ignored |
| `field` | content and table matches | Field of the selected line, or the only one compared in a table: 1-based, or counted from the end when negative (`-1` is the last one); fields are separated by whitespace or commas |
| `column` | content matches | 1-based character position in the selected line; the first token from there is extracted. The match fails if a number starts before that position and goes on after it |
| `aggregate` | content matches | `sum`, `min` or `max` of the `field` of all the lines of the file, or of the table found by `grep` or `regex`, except for the empty ones and those starting with `#`. `value` must be a number |
| `field_re`, `field_im` | content matches | Fields holding the real and imaginary parts of a complex number, whose magnitude `sqrt(re² + im²)` is compared. They can be in parentheses, as in `(1.0,2.0)`, which `field` ignores too when `value` is a number |
| `value` | content matches | Reference value: a number, a string or a bool |
| `count` | content matches with `grep` or `regex` | Reference number of lines containing the text |
| `reference_file` | table matches | Reference file, relative to the directory of the test file, whose values are compared with those of `file`, or of the table found in it by `grep` or `regex` |
| `field_tol` | table matches | Mapping of field numbers, negative ones counting from the last field, to their absolute tolerances, which replace both `tol` and `rtol`, e.g. `{1: 0, 2: 1e-4}` |
| `comment` | table matches, `aggregate` | Characters that start a comment, by default `"#"`. Lines starting with one of them are ignored; `""` ignores none |
| `skip_lines` | table matches, `aggregate` | Number of lines to ignore at the start of the files, by default 0. It cannot be used with `grep` or `regex`, for which `line` does it |
| `size` | file matches | Reference size of the file, in bytes |
| `count_files` | directory matches | Reference number of files directly in the directory (subdirectories are not counted). In the working directory, `.`, they include `stdout`, `stderr` and the copies of the `ExtraFiles`, but not that of the input file |
| `file_is_present` | directory matches | Name of a file that must be in the directory |
| `file_is_missing` | directory matches | Name of a file that must not be in the directory, whichever input or copy put it there |
| `tol` | numeric comparisons | Absolute tolerance: the match passes when `abs(calculated - reference) <= tol` |
| `rtol` | numeric comparisons | Tolerance relative to the reference: with both, the larger of `tol` and `rtol * abs(reference)` is used |
| `protected` | all matches | `true` prevents `pseudotest-update` from changing the match |
| `known_failure` | all matches | Why the match is known to fail, see [Known failures](#known-failures). `null` cancels an inherited one |
| `from_previous` | all matches with a file | `true` accepts a file that this input did not write: one written by a previous input, or copied from `ExtraFiles` |
| `match` | broadcast matches | List of names of the broadcast elements |

Any parameter can be given a list of values instead of a single value. The match is then *broadcast*: it is evaluated
once per element, and all the lists must have the same length. The elements are named after the `match` list, or
`name[0]`, `name[1]`, ... without one; the only element of lists of length one is then called `name`. The elements of a
match cannot have the same name, but those of different matches can.

A match has only one reference parameter, `value`, `count`, `size`, `reference_file`, `count_files`,
`file_is_present` or `file_is_missing`, including the inherited ones, and `value` needs exactly one of `field`,
`column`, or `field_re` with `field_im`, unless `regex` has a group.

The parameters of a match replace the inherited ones that do the same thing: `file` and `directory` replace each other,
`grep` and `regex` too, and so do `field`, `column`, `field_re` with `field_im`, and a `regex` with a group. In such a
group, use `(?:...)` for the parentheses that do not contain the value. An inherited `aggregate` is ignored by a match
that has another way to select a value, another reference, or a `line` without `grep` or `regex`. An inherited `grep` or
`regex` also finds the table of a match with `reference_file` or `aggregate`. This does not apply to the parameters of a
nested group, only to those of a match.

A parameter written in the match itself, and not inherited, must have an effect: `field` is an error with `count`, and
`tol` with `file_is_present`, `file_is_missing` or when `value` is not a number.

`tol: null` and `rtol: null` cancel an inherited tolerance.

### How a match is evaluated

1. With `directory`, a directory match: `file_is_present`, `file_is_missing` or `count_files`.
2. With `file` and `size`, a file size match.
3. With `file` and `reference_file`, a table match: the two files must have the same number of lines, with the same
   number of fields, and each value, or only those of `field`, is compared with the reference one. The first
   `skip_lines` lines, empty lines, those starting with a character of `comment`, and the parentheses of complex numbers
   are ignored. A reference file without values is an error. With `grep` or `regex`, only the table that they find in
   `file` is compared, with the whole reference file.
4. With `file`, a content match: with `count`, the lines containing `grep` or matching `regex` are counted. Otherwise a
   line is selected with `grep` or `regex`, `occurrence` and `line`, and a value is extracted from it with `field`,
   `column`, `field_re`/`field_im`, or the first group of `regex`. It is compared with `value`. With `aggregate`, the
   value is computed from the `field` of all the lines, or of those of the table found by `grep` or `regex`, instead.

A match fails when its value cannot be extracted: the file or directory does not exist, except for `file_is_missing`,
`grep` is not found, or the line, field or column is out of range. It also fails when the `file`, or the file of
`file_is_present`, was written by a previous input or copied from `ExtraFiles`, and not changed by this one, unless
`from_previous` is `true`. The output gives the reason.

### Known failures

A match with a `known_failure`, its own or that of its group, or in an input with a `KnownFailure`, is shown as
`[KNOWN]` with the details if it fails, and the test does not fail because of it. The same applies to the execution of
an input with a `KnownFailure`. Its matches are then not evaluated, and the inputs that need it are skipped, as after
any failure.

When a known failure does not fail any more, the test still passes, and a message at the end says so: the key can be
removed. For an input, this is when its execution and its matches pass, for a group, when its matches do, and for a
match that several inputs share, when it passes for all those that ran. A match with another reason, or `null`, does not
count. The message is also shown with `--quiet`, contrary to the known failures.

`pseudotest-update` does not change a match that is known to fail, nor its reference file, unless it passes, and
`--failed` runs it again. `pseudotest-compare` ignores these keys.

### Comparison

- When both the calculated and the reference values are numbers, they are compared numerically. Numbers include
  `inf`, `nan` and Fortran exponents such as `1.5D+00` and `0.15-100`; equal infinities match, and so do two `nan`s.
- A reference in quotes is a string, even if it looks like a number: `value: '1.10'` does not match `1.1`.
- A `true` or `false` reference matches the usual spellings of a boolean, in any case: `true`, `t`, `.true.`, `yes`,
  `on`, and `false`, `f`, `.false.`, `no`, `off`.
- Without `tol` or `rtol`, numbers must be equal. With them, the tolerance must not be smaller than the precision of the
  calculated value as printed (`0.01` for `1.23`, `1e-6` for `1.234567E+00`), otherwise the match fails as an
  unreliable comparison. A zero printed in scientific notation, `inf`, `nan`, and an integer compared with an integer
  are exact. The precision of a complex magnitude is the coarser one of its two parts, and that of a sum the coarsest
  one of its terms. Differences are computed in
  decimal arithmetic: `1.1` and `1.0` match with `tol: 0.1`.
- In a table match, equal numbers match even if the tolerance is smaller than their precision.
- Otherwise, the values are compared as strings.

### Reference values and updates

| Reference parameter | Match type | `pseudotest-update -t` | `pseudotest-update -r`/`-R` |
|---|---|---|---|
| `value` | content | sets `tol` when numeric | replaces `value` |
| `count` | content | sets `tol` | replaces `count` |
| `size` | file | sets `tol` | replaces `size` |
| `count_files` | directory | sets `tol` | replaces `count_files` |
| `reference_file` | table | never | copies `file`, or the table found in it, over the reference file, with its comments |
| `file_is_present`, `file_is_missing` | directory | never | never |

`pseudotest-update` never changes a match that is `protected` (also when inherited from a group), a known failure, a
match whose value could not be extracted, or a numeric reference that the calculated value would replace with `nan` or
with text, such as a Fortran overflow `***`. With `-r` and `-R`, it does not change a reference inherited from a group
either, except for the content of a reference file. It replaces a reference file as a whole, even if the match only
compares one `field`, unless the test file is written to another file with `-o`. When the elements of a broadcast match
share a reference or a tolerance and need different ones, it becomes a list. If another match with a different number of
elements uses the same parameters through a YAML anchor, `-t` writes a single tolerance that suits them all, and `-r`
and `-R` do not change the reference.

### Match types of plugins

The files and modules of `Plugins` register match types with this function, which `pseudotest` exports:

```python
register_match_handler(
    predicate, handler, *, keys=None, reference_keys=None, internal_keys=None, non_updatable_keys=None
)
```

| Argument | Description |
|---|---|
| `predicate` | Function called with the parameters of a match, which returns whether it is of this type. The types of the plugins are tried before the built-in ones |
| `handler` | Function called with the working directory, a `pathlib.Path`, and the parameters of a match, a mapping. If it has a third parameter called `test_dir`, without a default value, it also receives the directory of the test file, e.g. to read a reference file. It returns the calculated value and the name of the parameter holding the reference |
| `keys` | Parameters that the handler uses, which cannot be names of matches. Any other parameter of the match is an error, except `file`, `directory`, `tol`, `rtol`, `protected`, `known_failure`, `from_previous` and `match`. Without any key here or below, the parameters are not checked |
| `reference_keys` | Parameters that can hold a reference |
| `internal_keys` | Parameters left out of the reports |
| `non_updatable_keys` | Reference parameters that `pseudotest-update` does not change |

The calculated value is either a text, whose digits give its precision as if the program had printed it, or a number,
which is exact. When there is no value, the handler raises `ExtractionError(reason, reference_key)`, in which the name
of the parameter holding the reference is optional, and the match fails with this reason. Any other exception also makes
the match fail; `-vv` shows its traceback. An exception in the predicate is a usage error.

## Command line

### `pseudotest`

```bash
pseudotest TEST_FILE... [-D DIRECTORY] [-i PATTERN] [--label LABEL] [--exclude-label LABEL]
           [--failed REPORT] [-x] [--list | --check] [-p] [--preserve-failed DIR] [-t TIMEOUT]
           [--timeout-factor FACTOR] [--tolerance-factor FACTOR] [-j N] [--max-processors N] [-r FILE]
           [--junit FILE] [--durations N] [-q] [--color WHEN] [-v | -vv]
```

`python -m pseudotest` runs the same command.

| Option | Default | Description |
|---|---|---|
| `TEST_FILE` | — | YAML test files to run, or directories, of which the test files are run, see [below](#directories-of-test-files). A file given twice is run once |
| `-D, --directory DIRECTORY` | — | Directory containing the executables. Without it, they are looked up in the current directory, and then in those of `PATH` |
| `-i, --input PATTERN` | all | Only run the inputs whose name matches `PATTERN`, in which `*`, `?` and `[abc]` have their usual meaning; the exact name of an input only matches this input. It can be repeated. The inputs that the selected ones need, with `DependsOn`, run too, but `pseudotest-update` does not change their matches. It is an error if no input of any test file matches, whether or not other test files are disabled |
| `--label LABEL` | all | Only run the test files that have `LABEL` in their `Labels`. It can be repeated, for the files that have any of the labels. It is an error if there is none |
| `--exclude-label LABEL` | none | Do not run the test files that have `LABEL` in their `Labels`, even if `--label` selects them. It can be repeated, for the files that have any of the labels. It is an error if nothing is left |
| `--failed REPORT` | — | Do not run the inputs that passed according to `REPORT`, a report written by `-r`. If an input is there several times, the last one counts. The others run: those that failed or were skipped, the [known failures](#known-failures), and those that are not in the report, in which the test files must have the same paths. All the inputs of a test file that did not run to its end, e.g. because of an error, run again, and so do those that passed with a larger `--tolerance-factor`. Do not use the same report from several directories, as their test files could have the same paths. An input that passed still runs if another one needs it. It is not an error if everything passed |
| `-x, --fail-fast` | off | After the first failure, skip the other inputs of the test file, and the other test files. With `--jobs`, the test files that are running go on to their end |
| `--list` | off | Only list the selected inputs, under their test files, with the labels and the reasons why something is disabled. It cannot be used with `-r`, `--junit` or `--durations` |
| `-p, --preserve` | off | Keep the working directory after the run |
| `--preserve-failed DIR` | — | Move the working directory of each test file that fails, or stops with an error, to `DIR`, under the path of the test file, e.g. `DIR/tests/solver.yaml/`, in which each `..` becomes `__`, and `/` becomes `__root__` for a file outside the current directory with an absolute path. It replaces that of an earlier run, and nothing else: the others in `DIR` stay, even if their test files pass now, so start with an empty `DIR` to only have the new failures. If it cannot be moved, it stays where it is, and a warning says so. The inputs share this directory, so a later one can replace the files of a failure, unless `--fail-fast` is given |
| `-t, --timeout TIMEOUT` | `600` | Timeout of each input without its own `Timeout`, in seconds: a positive number |
| `--timeout-factor FACTOR` | `1` | Multiply all the timeouts by a positive number, including the `Timeout` of the inputs |
| `--tolerance-factor FACTOR` | `1` | Multiply all the tolerances, `tol`, `rtol` and `field_tol`, by a positive number, e.g. for a build in single precision. The report has the `Tolerance factor`, and the tolerances of the test file |
| `-j, --jobs N` | `1` | Number of test files run at the same time, or `0` for one per processor that the command can use. The messages and the reports are in the order of the test files |
| `--max-processors N` | — | With `--jobs` and [`MPIEXEC`](#environment-variables), only start a test file when its processors and those of the test files that are running are at most `N`. Those of a test file are the largest `Processors` of its selected inputs. One that needs more than `N` runs alone. The test files start in their order. Without `MPIEXEC`, each one counts for one processor |
| `--check` | off | Only check the test files, and that the input, extra and reference files of the selected inputs exist, without running anything. The executables can be missing. The `Plugins` are loaded, which runs their code. What is disabled is skipped, as in a run. It cannot be used with `-r`, `--junit` or `--durations` |
| `-r, --report FILE` | — | Append a YAML report of the run to `FILE` |
| `--junit FILE` | — | Write a [JUnit XML report](#junit-xml-report) of all the test files to `FILE`, replacing it |
| `--durations N` | — | List the `N` inputs of all the test files that took the longest time, at the end |
| `-q, --quiet` | off | Only show the failures, and the known ones that do not fail any more, with the names above them, and the summary if there are some. The warnings, the preserved directories and the updated files are shown too |
| `--color WHEN` | `auto` | Use colours `always` or `never`. `auto` does if the output is a terminal, see also [Environment variables](#environment-variables) |
| `-v`, `-vv` | — | Show INFO or DEBUG messages; `-vv` also shows the full output of failed executions and the traceback of errors |
| `-V, --version` | — | Show the version and exit |

#### Directories of test files

The test files of a directory, and of its subdirectories, are its `.yaml` and `.yml` files, in the order of their names,
except:

- those that are hidden or in a hidden subdirectory, i.e. whose name starts with a dot;
- those with neither `Name` nor `Inputs` as a top-level key, such as a masks file or a report. A warning gives the name
  of each one, unless it only has keys of a [defaults file](#defaults-file). A file with one of the two is run even if
  it has errors, which are reported.

It is an error if there is no test file. A file named on the command line is always taken for a test file.

### `pseudotest-update`

```bash
pseudotest-update TEST_FILE... (-t | -r | -R) [-D DIRECTORY] [-i PATTERN] [--label LABEL] [--exclude-label LABEL]
                  [--failed REPORT] [--match PATTERN] [-o FILE] [--dry-run] [-p]
                  [--preserve-failed DIR] [--timeout TIMEOUT] [--timeout-factor FACTOR] [-j N]
                  [--max-processors N] [--report FILE] [--junit FILE] [--durations N] [-q] [--color WHEN] [-v | -vv]
```

| Option | Default | Description |
|---|---|---|
| `TEST_FILE` | — | YAML test files to run and update, or directories, as for `pseudotest` |
| `-t, --tolerance` | — | Set the tolerances of failing numeric matches so that they pass |
| `-r, --reference` | — | Replace the reference values of failing matches with the calculated values |
| `-R, --reference-all` | — | Replace the reference values of all matches, passing or failing, with the calculated values |
| `-D, --directory DIRECTORY` | — | As for `pseudotest` |
| `-i, --input PATTERN`, `--label LABEL`, `--exclude-label LABEL`, `--failed REPORT` | all | As for `pseudotest` |
| `--match PATTERN` | all | Only update the matches with this name, or in a group with this name. A pattern can also be the whole path, e.g. `'Energies > Total*'`, or an element of a broadcast match. It can be repeated. All the matches are evaluated. The test files without such a match do not run, and it is an error if none has one |
| `-o, --output FILE` | — | Write the updated test file to `FILE` instead of overwriting `TEST_FILE`, which must then be a single file |
| `--dry-run` | off | Show the changes of the test files and of the reference files, in the unified diff format, without writing them. The reports are still written |
| `-p, --preserve` | off | Keep the working directory after the run |
| `--preserve-failed DIR` | — | As for `pseudotest` |
| `--timeout TIMEOUT` | `600` | Timeout of each input without its own `Timeout`, in seconds: a positive number |
| `--timeout-factor FACTOR`, `-j, --jobs N`, `--max-processors N` | — | As for `pseudotest` |
| `--report FILE` | — | Append a YAML report of the run to `FILE` |
| `--junit FILE`, `--durations N` | — | As for `pseudotest` |
| `-q, --quiet`, `--color WHEN`, `-v`, `-vv`, `-V` | — | As for `pseudotest` |

Exactly one of `-t`, `-r` and `-R` must be given. As they select the update mode, the timeout and the report only have
long options, `--timeout` and `--report`, which are `-t` and `-r` for `pseudotest`. If one of several `TEST_FILE` is
missing or is not a test file, nothing runs and nothing is updated.

### `pseudotest-compare`

```bash
pseudotest-compare TEST_FILE... -b DIR -c DIR [-m FILE] [-s] [-j N] [-i PATTERN] [--label LABEL]
                   [--exclude-label LABEL] [-x] [-p] [--preserve-failed DIR] [-t TIMEOUT]
                   [--timeout-factor FACTOR] [--max-processors N] [-r FILE] [--junit FILE] [--durations N] [-q]
                   [--color WHEN] [-v | -vv]
```

| Option | Default | Description |
|---|---|---|
| `TEST_FILE` | — | YAML test files to run, whose matches are ignored, or directories, as for `pseudotest`. A file given twice is run once |
| `-b, --baseline DIR` | — | Directory containing the executables of the baseline |
| `-c, --candidate DIR` | — | Directory containing the executables of the candidate |
| `-m, --masks FILE` | — | YAML file describing the text, the files and the differences between numbers to ignore, see [Masks file](#masks-file) |
| `-s, --streams` | off | Compare `stdout` and `stderr` too |
| `-j, --jobs N` | `1` | Number of test files run at the same time, or `0` for one per processor that the command can use. The messages and the reports are in the order of the test files |
| `-i, --input PATTERN`, `--label LABEL`, `--exclude-label LABEL` | all | As for `pseudotest` |
| `-x, --fail-fast` | off | As for `pseudotest`, after the first input that differs |
| `-p, --preserve` | off | Keep the working directories, `baseline` and `candidate`, after the run |
| `--preserve-failed DIR` | — | As for `pseudotest`, with both directories |
| `--max-processors N` | — | As for `pseudotest` |
| `-t, --timeout TIMEOUT` | `600` | Timeout of each execution of an input without its own `Timeout`, in seconds: a positive number |
| `--timeout-factor FACTOR` | `1` | As for `pseudotest` |
| `-r, --report FILE` | — | Append a YAML report of the comparison to `FILE` |
| `--junit FILE`, `--durations N` | — | As for `pseudotest`, with the time of both executions |
| `-q, --quiet`, `--color WHEN`, `-v`, `-vv`, `-V` | — | As for `pseudotest` |

Every file that the inputs leave in the working directory is compared, except `stdout` and `stderr` without `--streams`,
and the copies of the input file and of the `ExtraFiles` that the program does not change. Empty directories are
ignored, and symbolic links are compared by their target. A file with a null byte is binary: masks do not apply to it.
The others are read as UTF-8, and bytes that are not valid are kept.

An `Executable` with an absolute path is a usage error, as both builds would run the same program, and so is giving the
same directory for both.

The comparison fails when it cannot show anything: no input that should succeed does with the baseline, or no input
writes a file that is compared.

#### Masks file

A YAML list, each element of which has these parameters:

| Parameter | Type | Default | Description |
|---|---|---|---|
| `file` | string | required | Pattern for the paths of the files, relative to the working directory, in which `*` also matches `/`, `?` any character and `[abc]` one of a set; case-sensitive |
| `line` | int | every line | 1-based number of the only line masked |
| `mask` | string | — | Python regular expression, searched in the line. The text matched by its groups is ignored, for every match in the line; it must have at least one |
| `ignore` | `true` | — | The files are not compared, nor listed in the report |
| `tol` | number | — | Largest difference allowed between two numbers |
| `rtol` | number | — | The same, relative to the number of the baseline: with both, the larger one is used |

Each element has one of `mask`, `ignore`, and `tol` or `rtol`; `line` is only for a `mask`. With a tolerance, a line is
the same if its text is, whatever the spacing, and if each number is close enough to that at the same position. Two
lines are compared if they have the same line number. The masks apply first. Several tolerances can apply to a file, and
one of them must accept the line.

### `pseudotest-record`

```bash
pseudotest-record [-v | -vv] write RECORD REPORT... [-k KEY=VALUE]
pseudotest-record [-v | -vv] check RECORD REPORT... [-k KEY=VALUE]
```

`write` writes the record of the baseline whose outputs are in the reports of `pseudotest-compare`, replacing it.
`check` prints how the reports differ from the record. An input that did not complete with the baseline, or did not end
as expected, is a difference for `check`, and `write` then writes nothing. Both exit with 1.

| Option | Default | Description |
|---|---|---|
| `RECORD` | — | [Record](#record-of-a-baseline) to write or to check |
| `REPORT` | — | Reports of `pseudotest-compare`. Together, they must have each test file once |
| `-k, --key KEY=VALUE` | — | Value describing the baseline, to write in the record or that the record must have. It can be repeated. `check` ignores the values of the record that are not given |
| `-v`, `-vv`, `-V` | — | As for `pseudotest`, before `write` or `check` |

## Environment variables

| Variable | Description |
|---|---|
| `MPIEXEC` | MPI launcher prefixed to every command, with the number of processes set by `Processors`. It can include options of the launcher, e.g. `mpirun --oversubscribe` |
| `MPIEXEC_NUMPROC_FLAG` | Flag of the launcher giving the number of processes, e.g. `-n`, instead of the one of the table below |
| `NO_COLOR`, `FORCE_COLOR` | With any value, disable the colours, or use them even if the output is not a terminal. `NO_COLOR` comes first, and `--color` replaces both |
| `TMPDIR` | Directory in which the working directories are created |

Without `MPIEXEC_NUMPROC_FLAG`, the flag giving the number of processes depends on the launcher:

| Launcher | Flag |
|---|---|
| `mpiexec`, `mpirun`, `mpiexec.hydra`, `orterun` | `-np` |
| `srun` (SLURM) | `-n` |
| `aprun` (Cray) | `-n` |
| any other | `-np` |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | All executions and matches passed or are [known failures](#known-failures), the two builds compared are the same, the reports agree with the record, or the test is disabled |
| `1` | At least one execution or match failed, the two builds compared differ, the reports differ from the record, or a record is not written because the baseline failed |
| `2` | Usage error: invalid command line, test file, masks file, record or report of a comparison missing or invalid, executable, input or extra file missing |
| `3` | A report, a record or an updated test file cannot be written |
| `128` + *n* | The command was asked to end by the signal *n*, e.g. `143` for `SIGTERM` and `130` for Ctrl-C; the executable is stopped too. It is `141` when nothing reads the output of the command any more, e.g. after `head` ends |
| `99` | Internal error, i.e. a bug in pseudotest; use `-vv` to see the traceback |

With several test files, the exit code is the largest one. An error in a file does not stop the others, and its
message starts with the path of the file.

The exit code of `pseudotest-update` is that of the test before the update: it is `1` if a match failed, even if the
update fixed it.

## Report

With `--report FILE`, each run appends one YAML document per test file to `FILE`:

```yaml
---
tests/solver.yaml:
  Name: Solver regression suite
  Enabled: true
  Executable: solver.x
  Inputs:
    case_01.in:
      InputMethod: argument
      Processors: 4
      ExpectedFailure: false
      Execution: pass
      Elapsed time: 3.142
      Matches:
        Total Energy:
          file: results.txt
          grep: 'Total energy:'
          field: 3
          value: -42.5001
          reference: -42.5000
          tol: 0.0001
          status: pass
        Band Gap:
          file: bands.txt
          grep: Band gap
          column: 21
          value:
          reference: 1.0342
          status: fail
          reason: "'Band gap' not found in 'bands.txt'"
```

- The document is keyed by the test file as given on the command line, without a leading `./`.
- `Execution` is `pass`, `fail` or `known failure`, after taking `ExpectedFailure` into account. An input with a
  `KnownFailure` has this key too. `Matches` is absent when the
  execution failed, and `reason` then tells why.
- Each match lists its parameters, in their order with the inherited ones first. The reference parameter (`value` above)
  holds the calculated value with all its digits, empty when none could be extracted, and `reference` the reference
  value. Then come the `status` of the match, `pass`, `fail` or `known failure`, and the `reason` of a failure. Groups
  are nested mappings, and broadcast elements appear under their own names. If two matches of a group have elements with
  the same names, the elements are nested under the names of the matches.
- With `--tolerance-factor`, the test file has its `Tolerance factor`. The tolerances are those of the test file.
- A disabled test has `Enabled: false` and no inputs. An input that did not run only has the `reason`, and
  `Enabled: false` if it is disabled, or `Execution: skip` if an input it needs failed or did not run, or after a
  failure with `--fail-fast`. The inputs that are not selected, with `--input` or `--failed`, are absent.
- The document of a test file that did not run to its end only has a `reason`: the message of the error, e.g. a mistake
  in the test file, or that it did not run, after a failure with `--fail-fast` or an interruption. A test file without
  any selected input has no document.

### JUnit XML report

With `--junit FILE`, `FILE` has a `testsuite` for each test file. Each input has a `testcase` called `Execution`, with
its time, and one for each match, called after its groups, e.g. `results > energy`. Its `classname` is the test file
followed by the input. A failed case has a `failure` with the reason, a disabled test or an input that did not run, and
a test file without any selected input, a `skipped`, and so does a known failure, with its reason and the details. A
test file that could not be run has an `error`. A failed execution also has its standard output and error, or their last
100,000 characters, in `system-out` and `system-err`.

With `pseudotest-compare`, each enabled input has a single `testcase` called `Comparison`, with the time of both
executions, whose `failure` has the differences. A comparison that shows nothing has another one, called after the test.

### Report of a comparison

The document of `pseudotest-compare` lists the differences instead of the matches:

```yaml
---
tests/solver.yaml:
  Name: Solver regression suite
  Enabled: true
  status: fail
  Inputs:
    case_01.in:
      ExpectedFailure: false
      Exit codes:
        baseline: 0
        candidate: 0
      status: fail
      Differences:
        output.txt:
          kind: text
          line: 12
          count: 3
          baseline: 'Energy: -42.50001'
          candidate: 'Energy: -42.50002'
      Outputs:
        output.txt: 5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03
```

- An exit code is empty when the execution timed out or could not start.
- The `kind` of a difference is `text`, with the first `line` that differs, the `count` of lines that were changed,
  added or removed, or that differ by position if there are too many to look for those that moved, and that first line
  in both files, empty when a file is shorter; `binary`, with the first `byte` that differs and the `count` of bytes; or
  `only in baseline` or `only in candidate`.
- `Outputs` has the SHA-256 of each file that the input wrote or changed with the baseline, whatever the candidate does,
  computed after replacing the masked text, so that it does not depend on it. Neither does it depend on the numbers and
  the spacing of the files with a tolerance.

## Record of a baseline

`pseudotest-record` writes a [TOML](https://toml.io/) file:

```toml
commit = "0c2b68b"

[hashes]
"tests/solver.yaml" = "77af778b51abd4a3c51c5ddd97204a9c3ae614ebccb75a606c3b6865aed6744e"
```

- The values given with `--key` come first. They are strings, and their keys are made of letters, digits, `_` and `-`,
  and cannot be `hashes`.
- `hashes` has one hash for each test file, named as in the report, in the order of their names. It is the SHA-256 of
  the sorted lines `<input>\t<path>\t<sha256>\n`, in UTF-8, one for each of the `Outputs` of all the inputs. The hash
  changes when an output, its name or that of its input does. It does not depend on the matches or the candidate.

## Public API

From version 1.0.0, `pseudotest` follows [semantic versioning](https://semver.org/): a change that is not backward
compatible needs a new major version. Its public API is:

- the command-line tools `pseudotest`, `pseudotest-update`, `pseudotest-compare` and `pseudotest-record` (also
  `python -m pseudotest`), with their options and exit codes;
- the format of the test files, with the match parameters, and of the masks files;
- the format of the reports, and of the records of a baseline;
- the Python names exported by the `pseudotest` package: `PseudoTestRunner`, `RunSummary`, `InputResult`, `MatchResult`,
  `UpdateMode`, `Colors`, `ReportWriter`, `main`, `update_main`, `compare_main` and `record_main`, and, for new
  match types, `register_match_handler` and `ExtractionError`, and `UsageError`.

Everything else in the package is internal, and can change in any release: the modules, and the members of the exported
classes that are not in [this table](#members-of-the-exported-classes). The texts of the messages are not part of the
API either.

A minor release can add new keys, new match parameters, new options, new keys in the reports and new attributes. A match
cannot have the name of a parameter, so a new parameter could clash with the name of one of your matches. The parameters
of `pseudotest` only have lowercase letters and underscores, now and in the future: a name with a capital, a space or a
digit, such as `Total energy`, never clashes with them. Follow the same rule for the parameters of your plugins.

## Python API

```python
from pseudotest import PseudoTestRunner

runner = PseudoTestRunner()
summary = runner.run(
    test_file_path="test.yaml",
    executable_directory="./bin",  # or None for the current directory and those of PATH
    preserve_workdir=False,
    timeout=600,
    report_file="report.yaml",  # optional
    update_mode=None,  # None, or an UpdateMode, e.g. UpdateMode.TOLERANCE, or its value, e.g. "tolerance"
    update_output=None,  # optional path for the updated test file
    inputs=["case_*"],  # optional names or patterns of the inputs to run
    labels=["fast"],  # optional labels, of which the test must have one
    check_only=False,  # True to check the test file without running it
    dry_run=False,  # True to show the changes of update_mode without writing them
    excluded_labels=["slow"],  # optional labels that the test must not have
    passed_inputs=["case_01.in"],  # optional names of inputs that do not have to run again
    fail_fast=False,  # True to skip the inputs that come after a failure
    matches=["Total*"],  # optional names or patterns of the matches and groups that update_mode changes
    tolerance_factor=1,  # factor multiplying the tolerances
    preserve_failed="failures",  # optional directory where the working directory is moved if the test fails
)

print(summary.failed_matches, "of", summary.total_matches, "matches failed")
for result in summary.match_results:
    if result.failed:
        print(result.name, result.calculated, result.reference, result.reason)
```

`run()` returns a `RunSummary`:

| Attribute | Description |
|---|---|
| `name`, `enabled`, `skip_reason` | Name of the test, whether it is enabled, and why it was not run if it is disabled |
| `failed_executions` | Number of inputs whose execution failed, except for the known failures |
| `match_results` | `MatchResult` of each evaluated match, in order: `name`, `passed`, `failed`, which is false for a known failure, `status`, `calculated`, `reference`, `reference_key`, `tolerance`, `difference`, `precision`, `reason`, `known_failure` and `groups` |
| `inputs` | `InputResult` of each selected input, in order: `name`, `enabled`, `passed_execution`, `failed_execution`, which is false for a known failure, `status`, `known_failure`, `execution_error`, `skip_reason`, `elapsed`, `match_results`, and `stdout` and `stderr` if the execution failed |
| `total_matches`, `failed_matches` | Numbers of evaluated and of failed matches, except for the known failures |
| `known_failures` | Number of executions and matches that failed, as they are known to |
| `passed`, `exit_code` | Whether all executions and matches passed, except for the known failures, and the corresponding exit code, `0` or `1` |
| `updated_file` | Test file written by an update, if any |

`RunSummary`, `InputResult`, `MatchResult` and `UpdateMode` can be imported from `pseudotest`.
`PseudoTestRunner(colors=...)` takes a `pseudotest.Colors`, used for all the output; by default, colours are used when
the output is a terminal, or as set by `NO_COLOR` and `FORCE_COLOR`. `PseudoTestRunner(quiet=True)` only prints the
failures.

The update modes are `UpdateMode.TOLERANCE`, `UpdateMode.REFERENCE` and `UpdateMode.REFERENCE_ALL`, or their
values `"tolerance"`, `"reference"` and `"reference_all"`, as for `-t`, `-r` and
`-R`. `run()` raises `pseudotest.UsageError` for the usage errors listed above; the command-line tools turn
it into exit code 2.

### Members of the exported classes

| Class | Public members |
|---|---|
| `PseudoTestRunner` | `PseudoTestRunner(colors=None, *, quiet=False)`, and `run()` with the arguments above |
| `RunSummary`, `InputResult`, `MatchResult` | The attributes listed above. `run()` creates these objects: the arguments of the classes are internal |
| `UpdateMode` | `TOLERANCE`, `REFERENCE` and `REFERENCE_ALL`, and their values |
| `Colors` | `Colors(enabled=None)`, and the attributes `enabled`, `BLUE`, `RED`, `GREEN`, `YELLOW` and `RESET` |
| `ReportWriter` | `write(report_file, test_file_path, test_config_data, report_inputs, enabled=None, tolerance_factor=1)`, which adds the report of a test file to `report_file` |
| `ExtractionError` | `ExtractionError(reason, reference_key=None)`, and the attribute `reference_key` |
| `UsageError` | `UsageError(message)` |
