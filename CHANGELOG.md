# Changelog

All notable changes to `pseudotest` are listed here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2.0.0] - 2026-12-30

Version 2 checks the test files much more strictly, runs whole directories of them, in parallel if asked to, and has new
matches, options and reports.

### Incompatible changes

These changes can make a test that passed fail, or stop with an error. In most cases, such a test was not checking what
it seemed to check. The [User Guide](docs/user-guide.md#upgrading-from-1x) says how to upgrade, step by step.

Errors in a test file, which `pseudotest --check` finds without running anything:

- The whole test file is checked before the first input runs, and mistakes that were ignored are errors: an unknown key
  such as `Matchs:`, match parameters without a match name, no `Inputs`, two reference parameters in one match, a value
  of the wrong type, or two matches with the same name. ([#19])
- Top-level keys used to define YAML anchors must now start with `x-`. ([#19])
- `yes` and `no` are errors where `true` or `false` is expected. They are strings in YAML 1.2, so `ExpectedFailure: no`
  meant `true`. ([#19])
- Matches and groups cannot be named `regex`, `rtol`, `occurrence`, `reference_file`, `from_previous`, `aggregate`,
  `file_is_missing`, `field_tol`, `comment`, `skip_lines`, `lines` or `known_failure`, which are now match
  parameters. ([#24], [#32], [#33], [#36], [#61], [#69], [#96], [#97])
- A parameter without effect is an error: `field` with `count`, `tol` with `file_is_present` or when `value` is not a
  number, or `RenameTo` without `InputMethod: rename`. ([#19], [#49])
- The top-level `Matches` must be valid even if every input replaces them. ([#49])
- Two different files that would be copied to the same name in the working directory, e.g. `ExtraFiles: [a/x, b/x]`, are
  an error, as one of them silently replaced the other. So is a file that would be copied to `stdout` or `stderr`, which
  the output of the executable overwrites. ([#41], [#48])

Matches and executions that passed, and can now fail:

- A match fails if its file was written by a previous input and not by this one, or if it is the copy of an extra file
  that the program did not change. The new parameter `from_previous: true` allows it. ([#24], [#41])
- A reference in quotes is compared as a string, without tolerance; the failure says so when it looks like a number.
  Remove the quotes to compare numbers. ([#23])
- Integers are compared with all their digits, and numbers too large for double precision are not all equal. ([#23])
- A `column` match fails when the column is inside a number, instead of extracting the end of it. Two numbers that touch
  cannot be told apart from a longer one, so they fail too. ([#21])
- The precision of a complex magnitude is that of the printed parts, and not that of the computed number, so a tolerance
  smaller than it is an error. ([#45])
- `ExpectedFailure: true` needs a non-zero exit code. A timeout and an executable that cannot be started are failures.
  ([#20])
- `ExpectedFailure: 1` needs the exit code 1, and any other integer that exit code. They accepted any failure.
  ([#40])
- The executable has an empty standard input, except with `InputMethod: stdin`. ([#29])
- The processes that an executable leaves in the background are stopped when it ends. ([#82])

Commands and reports, for the scripts that use them:

- `pseudotest-compare` fails when no file was compared, and giving the same directory for both builds is an error.
  ([#28])
- `pseudotest-update` and `pseudotest` exit with code 3 when a file cannot be written. It was 99. ([#26])
- An interruption with Ctrl-C ends with the code 130, and prints a single line. ([#48])
- `--timeout` must be a positive number. It also accepts decimals. ([#48])
- In the report, the only element of a broadcast match with `match: [name]` is called `name` and not after the match, a
  match called `1` has a text key, and the elements of several matches with the same names are nested under the names of
  the matches. ([#27])

Python interface:

- In a match type registered with `register_match_handler`, a parameter that is not one of its `keys` is an error,
  unless the type has none. ([#47])
- An exception in a registered match type makes the match fail, instead of stopping the test file. ([#47])
- The argument `executor` of `PseudoTestRunner` is internal, and must be given by name. ([#86])

### Changed

- The executables, the input files and the `ExtraFiles` of all the inputs, and the paths of the reports and of the
  updated test file, are checked before the first input runs. ([#19], [#50])
- When it is asked to end (`SIGTERM` or `SIGHUP`), a command stops the executable, removes the working directory, and
  ends with the code 128 plus that of the signal. ([#29])
- The files are read as UTF-8, whatever the locale. ([#48])
- A run in which no match is evaluated prints a warning. ([#19])
- A failed execution gives its exit code. ([#40])
- The control characters of the values are escaped in the details of a failure. ([#87])
- `pseudotest-compare` counts the lines that were changed, added or removed. An added line made all the following ones
  different. ([#54])
- `pseudotest-update`:
    - replaces the test file at once, so that an interruption or a full disk does not damage it; ([#50])
    - always writes the file of `-o FILE`; ([#26])
    - with `-t`, gives integers, e.g. a `count`, the exact difference as tolerance, instead of adding 10%; ([#88])
    - with `-r` and `-R`, only keeps the number of digits of a reference if the rounding uses at most half of the
      tolerance. ([#88])
- The matches that several inputs share are read once, which makes a test with many of them about three times faster,
  and `pseudotest-compare` does not read the extra files that the programs leave as they are. ([#89])

### Added

Running tests:

- `pseudotest`, `pseudotest-update` and `pseudotest-compare` accept several test files, and directories containing them,
  and `-j/--jobs N` runs several at the same time. The summary counts the test files that are skipped. The hidden files
  of a directory are not run, nor its YAML files with neither `Name` nor `Inputs`.
  ([#34], [#57], [#60], [#86], [#87], [#91])
- `--max-processors` limits the number of processors used by the test files that run at the same time. ([#93])
- `pseudotest --check` only checks the test files, and that the files they use exist. ([#57])
- `-i/--input PATTERN` only runs some of the inputs, and those that they need. `--list` lists the selected inputs.
  ([#37], [#66], [#94])
- `Labels`, with `--label` to only run the test files that have one of them, and `--exclude-label` to leave them
  out. ([#57], [#94])
- `--failed REPORT` does not run again the inputs that passed according to a report, and `-x/--fail-fast` stops at the
  first failure. ([#94])
- `--timeout-factor` multiplies all the timeouts, and `pseudotest --tolerance-factor` all the tolerances, e.g. for a
  build in single precision. ([#58], [#92])
- `--preserve-failed DIR` moves the working directories of the failures to `DIR`. ([#95])
- `MPIEXEC_NUMPROC_FLAG`, an environment variable with the flag of the MPI launcher. ([#64])
- Without `-D/--directory`, the executables are also looked up in the directories of `PATH`. ([#65])

Output and reports:

- `--junit` writes a JUnit XML report, with the standard output and error of the failed executions.
  ([#34], [#57], [#67])
- The YAML report has the `reason` why an execution failed, or why a test file did not run to its end. ([#67], [#94])
- `-q/--quiet` only shows the failures, and `--color`, `NO_COLOR` and `FORCE_COLOR` select when to use colours. ([#68])
- `--durations N` lists the slowest inputs. ([#100])

Inputs:

- `Arguments` and `Environment`, for the command line and the environment variables of the executable. ([#35])
- `File`, the input file of an input, whose name is then free, so that several inputs can have the same file, and
  `InputMethod: none`, for a program without an input file. ([#62])
- `Timeout`, for an input, and an exit code as the value of `ExpectedFailure`. ([#40])
- `Enabled: false` skips an input, `RequiresEnvironment` skips a test file or an input depending on environment
  variables, and `DependsOn` skips an input if one that it needs failed. ([#37], [#63], [#66])
- `KnownFailure`, for an input, and `known_failure`, for a match or a group, give the reason of a failure that does not
  fail the test. A message says when it does not fail any more. ([#96])
- `ExtraFiles` accepts directories and patterns. ([#41])
- `Defaults`, a file with the top-level keys that several test files share. ([#91])

Matches:

- `rtol`, a tolerance relative to the reference value. ([#32])
- `occurrence`, to select another line than the first one containing a text, e.g. the last one, and `regex`, to search
  for a regular expression. ([#33])
- `field: -1` is the last field, and `file_is_missing` checks that there is no such file. ([#69])
- `aggregate` compares the sum or an extremum of a column. ([#69])
- `reference_file` compares a table, or one of its columns, with a reference file. `field_tol` gives the tolerance of
  each field. ([#36], [#61])
- For both of them, `comment` and `skip_lines` tell which lines are not values, and `grep` or `regex`, with
  `occurrence`, `line` and the new `lines`, find a table inside a file. ([#61], [#97])
- Numbers with a three-digit exponent written by Fortran without a letter, e.g. `0.15-100`, and the parts of complex
  numbers in parentheses. ([#39])
- The parameters of a match replace the inherited ones that do the same thing, e.g. `column` an inherited `field`, which
  was an error. ([#33], [#49])

Updating and comparing:

- `pseudotest-update --dry-run` shows the changes without writing them. ([#70])
- `pseudotest-update --match` only updates the matches or the groups with some names. ([#99])
- `pseudotest-update -r` and `-R` replace the reference files of table matches. ([#61])
- `pseudotest-compare --streams` compares the standard output and error too. ([#42])
- An element of the masks file of `pseudotest-compare` can have `ignore: true`, for files that are not compared, or
  `tol` and `rtol`, the tolerances of the numbers of a file, instead of a `mask`. ([#59])
- `pseudotest-record`, which writes a record of the outputs of a baseline from the reports of `pseudotest-compare`, with
  one hash for each test file, and checks later reports against it.

Plugins and Python interface:

- `Plugins`, Python files or modules of installed packages that register new match types. ([#38], [#98])
- A registered match type can return a number, which is exact, instead of a text. ([#45])
- The handler of a registered match type receives the directory of the test file if it has a third parameter called
  `test_dir`, without a default value, e.g. to read a reference file. ([#52])
- `RunSummary.inputs` has an `InputResult` for each input, and `MatchResult.groups` the groups of a match. ([#34])
- `UsageError` can be imported from `pseudotest`. ([#30])
- The package has type annotations that type checkers can use. ([#31])

### Fixed

- The `Outputs` of the report of `pseudotest-compare` only have the files that the baseline changed. They also had those
  that only the candidate did.
- A tolerance of one unit in the last printed digit accepts such a difference: `1.1` and `1.0` did not match with
  `tol: 0.1`. ([#22])
- Integers can be compared with a small tolerance, e.g. one inherited from a group. ([#22])
- `value: true` matches the usual spellings of a boolean, including `T` and `.TRUE.`. ([#23])
- Complex magnitudes accept Fortran exponents, and do not overflow. ([#25])
- `pseudotest-update`: ([#26])
    - writes a reference with enough digits for the match to pass; `-42.53434` replaced `-42.5` as `-42.5`;
    - keeps the tolerances of the elements that pass when a broadcast match inherits a list of them;
    - keeps a list of one element, the indentation of the file, a leading `---`, and zeros such as `0.00E+00`;
    - does not replace a number with `nan`, or a Fortran number such as `1.5D+00` with a quoted one;
    - does not change a list of tolerances that other matches share with an anchor;
    - gives a tolerance that suits all the inputs sharing a match;
    - warns about references that it does not update, because they are inherited or shared by inputs with different
      values;
    - accepts a list for `protected`;
    - writes a list when the elements of a broadcast match share a reference but have different values, instead of the
      value of the last one ([#46]);
    - does not make the test file invalid when matches with different numbers of elements share their parameters through
      an anchor ([#46]);
    - does not stop at extremely small or large differences ([#46]);
    - updates the test file even if the report cannot be written;
    - keeps the integers as they are written: `-007` was replaced by `-07`, and `+5` by `5`;
      ([#78])
    - keeps CRLF line endings, and a final `...` with the comments around it ([#78]).
- The report has the calculated values with all their digits, and the inherited parameters in a fixed order. ([#27])
- `pseudotest-compare` does not report unchanged `ExtraFiles` as outputs. ([#28])
- `pseudotest-compare` compares an extra file that a build changes in the same way for several inputs, for each of them.
  It missed a difference if the other build stopped changing it.
- A timeout also stops the processes started by the executable. ([#29])
- A second Ctrl-C does not leave the processes of the executable running. ([#82])
- Read-only `ExtraFiles` can be used with several inputs. ([#29])
- The working directory is removed even if the program makes some of its subdirectories read-only. ([#48])
- An executable that is starting when the command is interrupted is stopped too.
- A `column` just after the end of a line is out of range, instead of giving an empty text. ([#48])
- A character that the terminal does not have, or a null character in the test file, is not an internal error. ([#48])
- A match on a named pipe fails, instead of waiting for ever, and files that cannot be read are not internal errors.
  ([#81])
- A command whose output is closed, e.g. by `head`, ends without an internal error, with the code 141, and removes its
  working directory. ([#83])
- The precision of large numbers such as `1.0E+24` has no rounding error. ([#84])
- The errors about a missing `Executable`, and about the lengths of the lists of a match, say where they are. ([#48])

### Documentation

- The guides describe the exit code of `pseudotest-update`, and booleans in YAML 1.2. ([#30])
- The reference describes `register_match_handler`, and the guides say more about the supported platforms, the patterns
  of `ExtraFiles`, the reports, and what `pseudotest-update` changes in the layout of a file. ([#51])
- The User Guide says how to upgrade from version 1, and there is a `CONTRIBUTING.md`. ([#85])

## [1.1.0] - 2026-12-27

### Added

- `pseudotest-compare` runs a test with two builds, the baseline and the candidate, and checks that they write the same
  files, byte for byte. A masks file hides the text that legitimately changes, such as a date or a version.

## [1.0.0] - 2026-11-02

First stable release. Its public API, listed in the [Reference](docs/reference.md#public-api), follows semantic
versioning: the command-line tools, the formats of the test files and of the reports, the exit codes, and the Python
names exported by `pseudotest`.

### Changed

These changes can change the result of existing test files:

- Errors in a test file or in the files it refers to (missing test file, executable, input or extra file, invalid
  match) are usage errors, reported in one line with exit code 2. They used to give a traceback and exit code 1, the
  code of a failed test. `-vv` shows the traceback.
- `line: -1` is the last line of the file, as documented; it was the second to last. `line: 0` is an error.
- Matches are checked: an unknown parameter, `matches:` instead of `match:`, a match without `file` or `directory`,
  and a match named after a parameter such as `count` are errors. A misspelled parameter used to turn the match into a
  group.
- Broadcast elements without a `match` list are named `name[0]`, `name[1]`, ...; they all had the same name, and the
  report kept only the last one.
- An input in a subdirectory is copied into the working directory by its file name, and run with that name.
- Fortran `D` exponents are compared as numbers, and equal infinities, or two nans, match.
- Python 3.11 or later is required: the code needed 3.10, which reached its end of life in October 2026. Python 3.14
  is supported.
- `ruamel.yaml` 0.17.21 or later is required, the oldest version tested.
- The `scripts/` directory, which was not installed, is removed: the commands are installed by pip, and
  `python -m pseudotest` runs `pseudotest`.
- Match types registered with `register_match_handler` are tried before the built-in ones, which handle any match with
  a `file` or a `directory`. A new match type using `file` could not be used before.
- The input file is removed from the working directory after its run with the `stdin` input method too, as with the
  other methods.

- **New API for match handlers** registered with `register_match_handler`, which must be rewritten: a handler gets
  the working directory and the parameters, finds its files itself, and returns the calculated value with the
  parameter holding the reference value, `(work_dir, params) -> (calculated_value, reference_key)`. When no value can
  be extracted, it raises `ExtractionError(reason, reference_key)` instead of returning `(None, None)`. See the
  developer guide.
- A `file_is_present` match passes when the file is in the directory, and its calculated value in the report is the
  name of the file; it was `"True"` or `"False"`.

- **`PseudoTestRunner.run()` returns a `RunSummary`** instead of the exit code, which is its `exit_code`. The summary
  holds the numbers of failed executions and of matches, the `MatchResult` of every match, and the updated test file.
  It replaces the `failed_executions`, `total_matches` and `failed_matches` attributes of the runner.
- The module `pseudotest.test_config` is renamed `pseudotest.config`, as its name looked like a test file.

### Added

- `pseudotest-update` accepts `-p/--preserve` and `--report FILE`, as `pseudotest` does. Its timeout and report only
  have long options, as `-t` and `-r` select the update mode.
- `UpdateMode` in `pseudotest.config_updater`, for the update modes of the Python API, which still accepts their values
  such as `"tolerance"`.
- The report gives the `status` of each match, `pass` or `fail`, and the `reason` of a failure.
- The reason of a failed extraction is precise: the file not found, the `grep` text not found, or the line, field or
  column out of range.
- `python -m pseudotest` runs `pseudotest`.
- The [public API](docs/reference.md#public-api), which follows semantic versioning from 1.0.0, is defined in the
  reference: the command-line tools, the formats of the test files and of the reports, the exit codes, and the Python
  names exported by `pseudotest`.
- `RunSummary`, `MatchResult`, `UpdateMode`, and `register_match_handler` and `ExtractionError` for new match types,
  can be imported from `pseudotest`.
- `-V/--version` shows the version of `pseudotest` and `pseudotest-update`.
- `MPIEXEC` can include options of the launcher, e.g. `mpirun --oversubscribe`.

### Fixed

- The colours given to `PseudoTestRunner` are used for the status of every execution and match; the statuses detected
  the terminal on their own.
- `pseudotest-update -t` no longer rounds floating-point noise up: a difference of `0.005` gave a tolerance of `0.0056`
  instead of `0.0055`.
- The parameters of a match are written to the report in their order; their order changed from run to run.
- A value that cannot be extracted (missing file, pattern not found, field out of range) is reported as a failure with
  its reason; nothing was printed.
- The details of a tolerance below the precision of the calculated value are printed on separate lines, with the
  suggested minimum tolerance.
- Timeouts and launch failures are reported.
- An input written without parameters runs with the top-level ones, and a key under `Inputs` is an error instead of
  being run as an input.
- `pseudotest-update`:
    - does not crash on a Fortran overflow (`***`) or an infinite value, and does not replace a numeric reference with
      text;
    - does not write `count_files: 'False'` for a missing directory;
    - keeps boolean references right;
    - writes tolerances that are not below the precision of the calculated value, so that the match passes on the next
      run.
- The working directory is removed when a run stops on an error.
- A disabled test is written to the report.
- The counters of `PseudoTestRunner` are reset by each run.

### Documentation

- The developer guide describes the git workflow, OneFlow, and how to make releases and hotfixes. `AGENTS.md` gives
  the instructions for coding agents.
- The README is a short introduction, and the manual has a new [Reference](docs/reference.md) page listing every key,
  option and exit code, and the report format.
- The user guide describes the execution model and the scopes, and its errors are fixed.
- The YAML examples of the documentation are checked by the tests, and the examples of the docstrings are run as
  doctests.

## [0.3.1] - 2026-10-31

### Fixed

- A zero written in scientific notation (e.g. `0.00000000E+000`) is exact when checking that a tolerance is not below
  the precision of the calculated value. A match that is exactly zero with one compiler and a rounding residue with
  another could not pass on both.

## [0.3.0] - 2026-10-30

### Fixed

- Reference values written by `pseudotest-update`:
    - keep their scientific notation and digits; they were written in fixed notation, so `1.25568286E-01` became
      `0.12556829`;
    - always have one digit before the decimal point of the mantissa;
    - have the sign of the new value;
    - long flow sequences are no longer re-wrapped at 80 columns.

### Documentation

- How to use scopes to avoid repetition, and a link to the manual in the README.

## [0.2.0] - 2026-03-23

### Added

- `pseudotest-update -R/--reference-all` updates the reference values of all matches, including passing ones.

### Changed

- A tolerance smaller than the precision of the calculated value is an error instead of a warning, and
  `pseudotest-update -t` takes it into account.
- Commas are separators when extracting values with `field` or `column`.

### Fixed

- `protected: true` on a match group protects the matches it contains.

## [0.1.0] - 2026-02-25

First release:

- YAML test files with inputs, scopes and broadcast matches.
- Matches by keyword, line, field, column and complex magnitude, line counts, file sizes, and file counts and presence
  in directories.
- Numeric comparisons with tolerances, and a check of the tolerance against the precision of the calculated value.
- Input passed as an argument, on the standard input, or under a fixed name.
- Expected failures and execution timeouts.
- MPI support via the `MPIEXEC` environment variable.
- YAML reports.
- `pseudotest-update` to update tolerances or reference values in place.

[#19]: https://github.com/micaeljtoliveira/pseudotest/issues/19
[#20]: https://github.com/micaeljtoliveira/pseudotest/issues/20
[#21]: https://github.com/micaeljtoliveira/pseudotest/issues/21
[#22]: https://github.com/micaeljtoliveira/pseudotest/issues/22
[#23]: https://github.com/micaeljtoliveira/pseudotest/issues/23
[#24]: https://github.com/micaeljtoliveira/pseudotest/issues/24
[#25]: https://github.com/micaeljtoliveira/pseudotest/issues/25
[#26]: https://github.com/micaeljtoliveira/pseudotest/issues/26
[#27]: https://github.com/micaeljtoliveira/pseudotest/issues/27
[#28]: https://github.com/micaeljtoliveira/pseudotest/issues/28
[#29]: https://github.com/micaeljtoliveira/pseudotest/issues/29
[#30]: https://github.com/micaeljtoliveira/pseudotest/issues/30
[#31]: https://github.com/micaeljtoliveira/pseudotest/issues/31
[#32]: https://github.com/micaeljtoliveira/pseudotest/issues/32
[#33]: https://github.com/micaeljtoliveira/pseudotest/issues/33
[#34]: https://github.com/micaeljtoliveira/pseudotest/issues/34
[#35]: https://github.com/micaeljtoliveira/pseudotest/issues/35
[#36]: https://github.com/micaeljtoliveira/pseudotest/issues/36
[#37]: https://github.com/micaeljtoliveira/pseudotest/issues/37
[#38]: https://github.com/micaeljtoliveira/pseudotest/issues/38
[#39]: https://github.com/micaeljtoliveira/pseudotest/issues/39
[#40]: https://github.com/micaeljtoliveira/pseudotest/issues/40
[#41]: https://github.com/micaeljtoliveira/pseudotest/issues/41
[#42]: https://github.com/micaeljtoliveira/pseudotest/issues/42
[#45]: https://github.com/micaeljtoliveira/pseudotest/issues/45
[#46]: https://github.com/micaeljtoliveira/pseudotest/issues/46
[#47]: https://github.com/micaeljtoliveira/pseudotest/issues/47
[#48]: https://github.com/micaeljtoliveira/pseudotest/issues/48
[#49]: https://github.com/micaeljtoliveira/pseudotest/issues/49
[#50]: https://github.com/micaeljtoliveira/pseudotest/issues/50
[#51]: https://github.com/micaeljtoliveira/pseudotest/issues/51
[#52]: https://github.com/micaeljtoliveira/pseudotest/issues/52
[#54]: https://github.com/micaeljtoliveira/pseudotest/issues/54
[#57]: https://github.com/micaeljtoliveira/pseudotest/issues/57
[#58]: https://github.com/micaeljtoliveira/pseudotest/issues/58
[#59]: https://github.com/micaeljtoliveira/pseudotest/issues/59
[#60]: https://github.com/micaeljtoliveira/pseudotest/issues/60
[#61]: https://github.com/micaeljtoliveira/pseudotest/issues/61
[#62]: https://github.com/micaeljtoliveira/pseudotest/issues/62
[#63]: https://github.com/micaeljtoliveira/pseudotest/issues/63
[#64]: https://github.com/micaeljtoliveira/pseudotest/issues/64
[#65]: https://github.com/micaeljtoliveira/pseudotest/issues/65
[#66]: https://github.com/micaeljtoliveira/pseudotest/issues/66
[#67]: https://github.com/micaeljtoliveira/pseudotest/issues/67
[#68]: https://github.com/micaeljtoliveira/pseudotest/issues/68
[#69]: https://github.com/micaeljtoliveira/pseudotest/issues/69
[#70]: https://github.com/micaeljtoliveira/pseudotest/issues/70
[#78]: https://github.com/micaeljtoliveira/pseudotest/issues/78
[#81]: https://github.com/micaeljtoliveira/pseudotest/issues/81
[#82]: https://github.com/micaeljtoliveira/pseudotest/issues/82
[#83]: https://github.com/micaeljtoliveira/pseudotest/issues/83
[#84]: https://github.com/micaeljtoliveira/pseudotest/issues/84
[#85]: https://github.com/micaeljtoliveira/pseudotest/issues/85
[#86]: https://github.com/micaeljtoliveira/pseudotest/issues/86
[#87]: https://github.com/micaeljtoliveira/pseudotest/issues/87
[#88]: https://github.com/micaeljtoliveira/pseudotest/issues/88
[#89]: https://github.com/micaeljtoliveira/pseudotest/issues/89
[#91]: https://github.com/micaeljtoliveira/pseudotest/issues/91
[#92]: https://github.com/micaeljtoliveira/pseudotest/issues/92
[#93]: https://github.com/micaeljtoliveira/pseudotest/issues/93
[#94]: https://github.com/micaeljtoliveira/pseudotest/issues/94
[#95]: https://github.com/micaeljtoliveira/pseudotest/issues/95
[#96]: https://github.com/micaeljtoliveira/pseudotest/issues/96
[#97]: https://github.com/micaeljtoliveira/pseudotest/issues/97
[#98]: https://github.com/micaeljtoliveira/pseudotest/issues/98
[#99]: https://github.com/micaeljtoliveira/pseudotest/issues/99
[#100]: https://github.com/micaeljtoliveira/pseudotest/issues/100

[Unreleased]: https://github.com/micaeljtoliveira/pseudotest/compare/v2.0.0...HEAD
[2.0.0]: https://github.com/micaeljtoliveira/pseudotest/compare/v1.1.0...v2.0.0
[1.1.0]: https://github.com/micaeljtoliveira/pseudotest/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/micaeljtoliveira/pseudotest/compare/v0.3.1...v1.0.0
[0.3.1]: https://github.com/micaeljtoliveira/pseudotest/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/micaeljtoliveira/pseudotest/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/micaeljtoliveira/pseudotest/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/micaeljtoliveira/pseudotest/releases/tag/v0.1.0
