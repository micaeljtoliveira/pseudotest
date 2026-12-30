# pseudotest

`pseudotest` is a YAML-driven regression testing framework for scientific software.

It runs an executable on one or more input files in a temporary working directory, then checks the files it writes
against reference values, with tolerances for numbers.

## Highlights

- Test files in YAML, with scopes to write shared settings once
- Values extracted by keyword (`grep`), regular expression, line, field or column, including complex magnitudes
- Tables compared with a reference file
- File size, file count and file presence checks
- Numeric comparisons with absolute and relative tolerances, which must not be finer than the printed precision; Fortran
  `D` exponents, `inf` and `nan` are handled
- Broadcast matches, to check several values with one definition
- `pseudotest-update` to update reference values or tolerances in place, keeping comments and number formats
- `pseudotest-compare` to check that two builds write identical files, e.g. after a refactoring, and
  `pseudotest-record` to keep a record of these files
- YAML and JUnit XML reports for continuous integration
- New match types written in Python, e.g. for binary formats
- MPI support via the `MPIEXEC` environment variable

## Installation

```bash
pip install pseudotest
```

or from source:

```bash
git clone https://github.com/micaeljtoliveira/pseudotest.git
cd pseudotest
pip install -e .                # add [devel,test] for development, [docs] for the documentation
```

`pseudotest` requires Python 3.11 or later.

## Quick start

Write a test file, `test.yaml`:

```yaml
Name: My regression test
Executable: solver.x

Inputs:
  case_01.in:
    Matches:
      total_energy:
        file: output.txt
        grep: "Energy:"
        field: 2
        value: -42.5000
        tol: 1e-4
```

and run it, with `solver.x` in `./bin`:

```bash
pseudotest test.yaml -D ./bin
```

This runs `solver.x case_01.in` in a temporary directory, finds the first line of `output.txt` containing `Energy:`,
and checks that its second field is `-42.5000` within `1e-4`.

## Command-line tools

| Command | Description |
|---|---|
| `pseudotest TEST_FILE... -D DIR` | Run the tests. Options: `-i PATTERN` select inputs, `--label LABEL` select test files, `-t` timeout per input (default 600 s), `--timeout-factor F` multiply all the timeouts, `-r FILE` append a YAML report, `--junit FILE` write a JUnit XML report, `-j N` run several test files at the same time, `--check` only check them, `-q` only show the failures, `--color WHEN` use colours or not, `-p` keep the working directory, `-v`/`-vv` more messages |
| `pseudotest-update TEST_FILE... -D DIR -t` | Run the tests and set the tolerances of failing numeric matches |
| `pseudotest-update TEST_FILE... -D DIR -r` | Run the tests and replace the reference values of failing matches |
| `pseudotest-update TEST_FILE... -D DIR -R` | Run the tests and replace the reference values of all matches |
| `pseudotest-compare TEST_FILE... -b DIR -c DIR` | Run the tests, or those of a directory, with two builds and check that their output files are identical. `-m FILE` gives the text to ignore, `-s` compares `stdout` and `stderr` too, `-j N` runs `N` test files at the same time |
| `pseudotest-record write RECORD REPORT...` | Write a record of the outputs in the reports of `pseudotest-compare`; `check` compares later reports with it |

`pseudotest-update` overwrites the test files, or writes a single one to the file given by `-o FILE`. Matches marked
`protected: true` are never updated. It also accepts `-i`, `-j`, `--junit` and `-p`, and `--timeout` and `--report`
(long options only, as `-t` and `-r` select the update mode).

Exit codes: `0` all passed, `1` an execution or a match failed, or two builds or a record differ, `2` invalid file or
command line, `3` a file cannot be written, `99` internal error.

## Documentation

The manual is at **https://micaeljtoliveira.github.io/pseudotest/**:

- [User Guide](https://micaeljtoliveira.github.io/pseudotest/user-guide/): writing and running tests, match types,
  scopes, updates, MPI
- [Reference](https://micaeljtoliveira.github.io/pseudotest/reference/): every key, option and exit code, and the
  report format
- [Developer Guide](https://micaeljtoliveira.github.io/pseudotest/developer-guide/): architecture and contributing

Changes between releases are listed in the
[changelog](https://github.com/micaeljtoliveira/pseudotest/blob/main/CHANGELOG.md).

## License

Mozilla Public License 2.0 (MPL-2.0)
