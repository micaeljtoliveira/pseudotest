# User Guide

This guide explains how to write and run `pseudotest` regression tests. The [Reference](reference.md) lists every
key, option and exit code.

## What pseudotest does

`pseudotest` runs an executable on one or more input files and compares what it writes against reference values
stored in a YAML test file. Each run:

1. Reads the YAML test file.
2. Creates a temporary working directory.
3. For each input, in the order they are listed: copies the input file (and any extra files) into the working
   directory, runs the executable there, and checks the outputs against the reference values.
4. Prints a summary, removes the working directory, and exits with a status code.

Typical uses:

- Regression testing of scientific codes after refactors or optimisations
- Checking numeric outputs, log messages, file sizes and directory contents
- CI checks of numerical stability and of expected failures
- Updating references with `pseudotest-update` after an intended change
- Checking with `pseudotest-compare` that a refactoring changes no output at all, and keeping a record of the outputs
  with `pseudotest-record`

## Install

Install the latest release from PyPI:

```bash
pip install pseudotest
```

or, from a clone of the repository:

```bash
pip install -e .
```

`pseudotest` needs Python 3.11 or later and a POSIX system. It is tested on Linux and macOS, and does not
work on Windows.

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

This runs `solver.x case_01.in`, finds the first line of `output.txt` containing `Energy:`, and checks that its
second field is `-42.5000` within `1e-4`. With `solver.x` in `./bin`:

```console
$ pseudotest test.yaml -D ./bin
***** My regression test *****
Using workdir: /tmp/pseudotest_bljde68p
Inputs:
  case_01.in:
    Elapsed time: 0.033s
    Execution                                              [ OK ]
    Matches:
      total_energy                                         [ OK ]
Test Summary:
  Failed executions :     0
  Total matches     :     1
  Failed matches    :     0
```

The exit code is `0` when all executions and matches pass, `1` when any fails, and `2` when the test file or the
command line is wrong (see [Exit codes](reference.md#exit-codes)).

## Writing a test file

A test file has a `Name`, an `Executable`, and the `Inputs` to run, each with the `Matches` that check its outputs.
Inputs can also set how the executable receives them (`InputMethod`, `RenameTo`), extra files to copy (`ExtraFiles`),
the number of MPI processes (`Processors`), and whether the executable must fail (`ExpectedFailure`). The
[Reference](reference.md#test-file-keys) describes each key.

### Execution model

- **One working directory per test file.** All the inputs of a test file run in the same temporary working
  directory, one after the other, in the order they are listed. Files written by an input are still there for the
  next ones, e.g. to restart from a previous calculation.
- **Files of a previous input are not outputs.** A match fails if its file was written by a previous input and not by
  the one being checked, or if it is the copy of an extra file that the program did not change. Otherwise, a program
  that writes nothing would pass with these files. Add `from_previous: true` to a match, or to a group, to check such a
  file on purpose. Files reached by a symbolic link outside the working directory are not recognised. `count_files`
  counts all the files.
- **Files are copied flat.** The input file and the `ExtraFiles`, given relative to the directory of the test file,
  are copied into the working directory under their file names, without their directories. Two different files with the
  same name are an error, as one would replace the other.
- **The input file is removed after its run**, whatever the input method, so that it is not mistaken for an output.
- **Standard output and error** are written to the files `stdout` and `stderr` of the working directory, which each
  input overwrites. Use `file: stdout` to check the standard output. The standard input is empty, except with
  `InputMethod: stdin`.
- **Matches are checked only after a successful execution**: a zero exit code, or a non-zero one with
  `ExpectedFailure: true`.
- **The working directory is removed** at the end of the run, unless `-p/--preserve` is given.

### Input methods

The executable receives the input file as a command-line argument (`InputMethod: argument`, the default), on its
standard input (`stdin`), or under a fixed name in the working directory (`rename`, with the name given by
`RenameTo`):

```yaml
Name: Fixed input name
Executable: solver.x
InputMethod: rename
RenameTo: inp
Inputs:
  case_01.in:
    Matches: ...
  case_02.in:
    Matches: ...
```

Without any input file, use `InputMethod: none`: the inputs then only are names for the different runs.

### Running an input file several times

The name of an input is that of its input file. To run the same file with other settings, give the inputs names of your
own, and the file with `File`:

```yaml
Name: Parallel runs
Executable: solver.x
Matches: ...
Inputs:
  water on 1 process:
    File: water.in
  water on 4 processes:
    File: water.in
    Processors: 4
```

### Inputs that need another one

The inputs share the working directory, so one can start from the files of a previous one. Say so with `DependsOn`:

```yaml
Name: Band structure
Executable: solver.x
Inputs:
  scf.in:
    Matches: ...
  bands.in:
    DependsOn: [scf.in]
    Matches: ...
```

If the execution of `scf.in` fails, `bands.in` is skipped instead of failing in a confusing way. `-i bands.in` runs
both, but `pseudotest-update -i bands.in` only changes the matches of `bands.in`.

### Tests that need an optional feature

`RequiresEnvironment` skips a test file or an input, unless all the given environment variables of the command have a
value, or the given one:

```yaml
Name: HDF5 output
Executable: solver.x
RequiresEnvironment: [HAVE_HDF5]
Inputs:
  write.in:
    Matches: ...
  double.in:
    RequiresEnvironment: [PRECISION=double]
    Matches: ...
```

Set the variables where the options of the build are known, e.g. in the CI or in the build system.

### Arguments and environment of the executable

`Arguments` are placed before the input file, and `Environment` adds environment variables to those of the command:

```yaml
Name: Solver options
Executable: solver.x
Arguments: [--steps, 100, --input]    # solver.x --steps 100 --input case_01.in
Environment:
  OMP_NUM_THREADS: 4
Inputs:
  case_01.in:
    ExtraFiles: [pseudopotentials, basis/*.gbs]
    Timeout: 3600
    Matches: ...
  negative_mass.in:
    ExpectedFailure: 2                # must end with this exit code
    Matches: ...
```

The arguments are passed as they are written, e.g. `007`. They can only be placed before the input file: with
`InputMethod: rename`, the input file is not on the command line, and its name can be anywhere in `Arguments`.

`ExtraFiles` can name files, directories, which are copied with their contents, and patterns. `Timeout` is the timeout
of an input. It always replaces `--timeout`, which is only the default, so that a long input does not need a longer
timeout for all the others. `ExpectedFailure: true` accepts any non-zero exit code, including that of a crash, so prefer
the exact one if the program documents it.

### Avoiding repetition with scopes

Two scope mechanisms let you write shared settings once.

**Execution scope.** Any input key placed at the top level is a default for every input, which can override it. For
example, instead of repeating `InputMethod: stdin` for every input:

```yaml
Name: Solver tests
Executable: solver.x
InputMethod: stdin      # inherited by all inputs
Inputs:
  case_01.in:
    Matches: ...
  case_02.in:
    Matches: ...
  case_03.in:
    InputMethod: argument   # override for this input only
    Matches: ...
```

`Matches` can also be set at the top level, for the inputs that do not have their own. An input's `Matches`
replace the top-level ones as a whole; they are not merged. An empty `Matches:` removes them, so only the execution of
this input is checked.

**Match scope.** A match that contains other matches is a *group*. The match parameters placed directly in a group,
such as `file:` or `tol:`, are inherited by every match in it. Instead of repeating `file:` and `tol:`:

```yaml
Matches:
  energy:
    file: results.txt
    grep: "Total energy:"
    field: 3
    value: -42.5000
    tol: 1e-4
  force_x:
    file: results.txt
    grep: "Force x:"
    field: 2
    value: -0.00123
    tol: 1e-4
```

write them once in a group:

```yaml
Matches:
  results:              # group: shared parameters for all its matches
    file: results.txt
    tol: 1e-4
    energy:
      grep: "Total energy:"
      field: 3
      value: -42.5000
    force_x:
      grep: "Force x:"
      field: 2
      value: -0.00123
```

A match overrides an inherited parameter by defining it, and groups can be nested to any depth:

```yaml
Matches:
  results:
    file: results.txt
    energies:
      tol: 1e-6        # tighter tolerance for the energies
      total:
        grep: "Total energy:"
        field: 3
        value: -42.5000
    forces:
      tol: 1e-4        # looser tolerance for the forces
      atom_1:
        grep: "Atom 1:"
        field: 2
        value: -0.00123
    checksum:
      file: checksums.txt   # overrides the group's file
      grep: "SHA256:"
      field: 2
      value: abc123def456
```

A match is a group when it contains other matches, i.e. mappings under names that are not match parameters.
Otherwise it is a leaf, and it can only contain match parameters: a misspelled parameter such as `fiel:` is reported
as an error. For the same reason, a match cannot be named after a parameter, such as `count` or `value`. Later versions
may add parameters: a name with a capital, a space or a digit, such as `Total energy`, will never be one,
unless a plugin registers it.

The whole test file is checked before the first input runs. To define YAML anchors, use a top-level key starting with
`x-`, which is ignored:

```yaml
x-energy: &energy {file: results.txt, grep: "Total energy:", field: 3, tol: 1e-4}
Name: Solver tests
Executable: solver.x
Inputs:
  case_01.in:
    Matches:
      energy: {<<: *energy, value: -42.5000}
```

### Share settings between test files

The test files of a suite often have the same `Executable`, `Environment`, `Plugins` or `Timeout`. They can take them
from a file:

```yaml
# defaults.yaml
Executable: solver.x
Environment: {OMP_NUM_THREADS: 1}
ExtraFiles: [basis/*.gbs]      # relative to the directory of defaults.yaml
Timeout: 300
```

```yaml
# water/test.yaml
Name: Water
Defaults: ../defaults.yaml     # relative to the directory of this file
Timeout: 900                   # replaces that of defaults.yaml
Inputs:
  water.in:
    Matches:
      energy: {file: results.txt, grep: "Total energy:", field: 3, value: -42.5000, tol: 1e-4}
```

The file can have any top-level key except `Name`, `Inputs` and `Matches`. It is not a test file, so
`pseudotest tests/` does not run it. See the [reference](reference.md#defaults-file) for the details.

## Match types

### Extract a field from a line found by keyword

```yaml
Energy:
  file: results.txt
  grep: "Total energy:"   # first line containing this text
  field: 3                # third field of that line (1-based)
  value: -42.5000
  tol: 1e-4
```

`field` splits the line on whitespace or commas (with optional surrounding whitespace), like `awk '{print $N}'` for
whitespace-separated output but also handling CSV-style output. Two consecutive commas give an empty field.

The first line containing the text is selected. Iterative programs often write the same line at each step: use
`occurrence` to select another one, counted from the end when negative.

```yaml
Converged energy:
  file: results.txt
  grep: "Total energy:"
  occurrence: -1          # last line containing this text
  field: 3
  value: -42.5000
```

### Extract with a regular expression

`regex` searches for a Python regular expression instead of a text. The value is the text matched by its first group, in
parentheses. Use single quotes, in which YAML does not change the backslashes:

```yaml
Fermi energy:
  file: results.txt
  regex: 'E_F *= *(\S+) eV'
  value: 5.31
```

`regex` can also only select the line, with `field`, `column`, `count` or `occurrence` as for `grep`. The end of the
line is not part of the text searched, so `regex: '\s+$'` with `count: 0` checks that there are no trailing spaces.

### Extract a field from a given line

```yaml
Status:
  file: output.txt
  line: 5       # 1-based line number
  field: 2
  value: converged
```

Negative line numbers count from the end of the file, `-1` being the last line:

```yaml
Final Status:
  file: output.txt
  line: -1
  field: 1
  value: DONE
```

`line: 0` is an error.

### Extract from a line after a keyword

When both `grep` and `line` are given, `line` is an offset from the line found by `grep` (`0` is that line, `1` the
next one). This is useful when the value follows a header:

```yaml
Force after header:
  file: results.txt
  grep: "Forces (Ha/Bohr):"
  line: 1
  field: 2
  value: -0.00123
  tol: 1e-5
```

Given:

```
Forces (Ha/Bohr):
  Atom 1   -0.00124   0.00000   0.00000
```

`grep` finds `Forces (Ha/Bohr):`, `line: 1` steps to the next line, and `field: 2` extracts `-0.00124`.

### Extract by character column

For fixed-width output, `column` gives the 1-based position from which the first token (delimited by whitespace or
commas) is extracted:

```yaml
# Output line: "Band gap (eV)       1.0342  direct"
#              123456789012345678901234567890
#                                  ^ column 21
Band Gap:
  file: bands.txt
  grep: "Band gap"
  column: 21
  value: 1.0342
  tol: 1e-3
```

If the number becomes longer, e.g. `-1.0342` or `11.0342`, it starts before the column. The match then fails, instead of
reading `1.0342`. When the width of the output is not fixed, prefer `field`. Two numbers without a space between them
cannot be told apart from a longer one, so the match fails too: use `regex`, or make the program print a space.

### Complex number magnitude

When a complex number is written as two fields, `field_re` and `field_im` give the fields of its real and imaginary
parts, and their magnitude `sqrt(re² + im²)` is compared to `value`:

```yaml
# Output line: "Wavefunction:  2.2214  2.2214"
Wavefunction magnitude:
  file: evals.txt
  grep: "Wavefunction:"
  field_re: 2
  field_im: 3
  value: 3.1416
  tol: 1e-4
```

The parts can be in parentheses: `(2.2214,2.2214)` has two fields.

### Compare a table with a reference file

Spectra, densities and other tables are compared value by value with a file kept next to the test file:

```yaml
Spectrum:
  file: spectrum.dat
  reference_file: reference/spectrum.dat   # relative to the test file
  tol: 1e-6
Intensity:
  file: spectrum.dat
  reference_file: reference/spectrum.dat
  field: 2                                 # only this column
  rtol: 1e-3
Bands:
  file: bands.dat
  reference_file: reference/bands.dat
  skip_lines: 2                            # titles
  comment: "#!"                            # comments start with one of these characters
  tol: 1e-6
  field_tol: {1: 0, -1: 1e-3}              # other tolerances for the first and the last columns
```

The fields of `field_tol` only have that tolerance, whatever `tol` and `rtol` are: here, the first column must be the
same.

The two files must have the same lines and fields. Spacing, empty lines, lines starting with `#`, or with the characters
of `comment`, and the parentheses of complex numbers are ignored. The reference file must have at least one value. A
failure gives the number of values that differ, the largest difference, and the first of them:

```
'spectrum.dat' differs from 'reference/spectrum.dat': 2 values differ, by up to 0.01. The first one is in line 3,
field 2: 0.71 instead of 0.70 (Difference larger than the tolerance)
```

`pseudotest-update --reference` replaces the reference file with the new one, see
[Reference files](#reference-files).

### Find a table inside a file

When the table is a part of a larger file, such as a log, `grep` or `regex` find it, for `reference_file` and for
`aggregate`:

```yaml
Eigenvalues:
  file: run.log
  grep: "Eigenvalues:"
  occurrence: -1                           # after the last iteration
  line: 2                                  # the table starts 2 lines after the text (default: 1)
  reference_file: reference/eigenvalues.dat
  tol: 1e-6
Total occupation:
  file: run.log
  grep: "Eigenvalues:"
  line: 2
  lines: 8                                 # the table has 8 lines
  aggregate: sum
  field: 3
  value: 8.0
  tol: 1e-4
```

Without `lines`, the table ends at the first empty line. A single empty line before it is ignored, but not several, as
the table would then be the next one of the file if this one is missing. The reference file only has the table, and is
written by `pseudotest-update --reference`, once there is one with at least one value.

### Sum or extremum of a column

`aggregate` compares the `sum`, the `min` or the `max` of a field of all the lines of a file, or of
[a table inside it](#find-a-table-inside-a-file), except for the empty ones
and those starting with `#`:

```yaml
Total charge:
  file: charges.dat
  aggregate: sum
  field: -1            # the last field of each line
  value: 8.0
  tol: 1e-4
```

### Count matching lines

With `count`, the lines containing the `grep` text are counted. A match has a single reference, so `count` and `value`
need two matches.

```yaml
No warnings:
  file: run.log
  grep: "WARNING"
  count: 0

Error count:
  file: run.log
  grep: "ERROR"
  count: 2
```

### File size

```yaml
Restart size:
  file: restart.bin
  size: 65536     # bytes
```

### Directory checks

Check that a file is in a directory:

```yaml
Has summary:
  directory: output
  file_is_present: summary.txt
```

or that it is not, e.g. for a crash report:

```yaml
No core dump:
  directory: .
  file_is_missing: core
```

or count the files directly in a directory (subdirectories are not counted):

```yaml
Output count:
  directory: output
  count_files: 5
```

In the working directory, `.`, the count includes `stdout` and `stderr`. `file_is_present` and `count_files` fail if the
directory does not exist.

### Broadcast matches

When parameters of a match are lists, the match is evaluated once per element. All the lists must have the same
length, and single values are used for every element:

```yaml
multi_energy:
  match: [R1, R2, R3]          # names of the elements
  file: [r1.txt, r2.txt, r3.txt]
  grep: "Energy:"
  field: 2
  value: [-10.0, -20.0, -30.0]
  tol: 1e-6                    # same tolerance for the three elements
```

This is equivalent to three matches named `R1`, `R2` and `R3`, and each element is reported on its own. Without a
`match` list, the elements are named `multi_energy[0]`, `multi_energy[1]` and `multi_energy[2]`.

Broadcast works with any match type:

```yaml
Checkpoint directories:
  match: [run1, run2]
  directory: [run1/output, run2/output]
  count_files: [4, 6]
```

### Match types of your own

`Plugins` lists Python files, relative to the test file, or installed modules, that are run before its matches are read.
They can register functions extracting values from the outputs, e.g. to read binary formats:

```yaml
Name: Binary outputs
Executable: solver.x
Plugins: [hdf5_match.py]
Inputs:
  case_01.in:
    Matches:
      energy:
        file: results.h5
        dataset: /results/energy
        value: -42.5000
        tol: 1e-4
```

with `hdf5_match.py`, which needs the package `h5py`:

```python
import h5py
from pseudotest import ExtractionError, register_match_handler


def read_dataset(work_dir, params):
    """Return the value of a dataset, and the parameter holding its reference."""
    try:
        with h5py.File(work_dir / params["file"]) as file:
            return float(file[params["dataset"]][()]), "value"
    except (OSError, KeyError) as e:
        raise ExtractionError(str(e), "value") from e


register_match_handler(lambda params: "dataset" in params, read_dataset, keys={"dataset", "value"})
```

A number returned by the function is exact, as the program did not print it. A text has the precision of its digits, as
a value read from a text file. An error raised by the function makes the match fail. Any parameter that is not one of
the `keys` is an error, except `file`, `directory` and those that all the matches have, such as `tol`. The
[reference](reference.md#match-types-of-plugins) has the details.

Match types that several projects use can be in an installed package. `Plugins` has then the name of the module that
registers them, without `.py`:

```yaml
Plugins: [mypackage.matches]
```

A plugin can import installed packages and the Python files next to it. The match types are only available to the test
file that lists them. An installed package can also register match types when it is imported by the plugin itself, or by
a file next to it. See [Adding a new match type](developer-guide.md#adding-a-new-match-type) for the details. A plugin
is a program, like the executable: only run test files that you trust.

### When a value cannot be extracted

A match fails when its file or directory does not exist, when `grep` is not found, or when the line, field or column
is out of range. The output gives the reason:

```
      missing_pattern                                      [FAIL]
        ---------------------------------------------
        'Not there' not found in 'results.txt'
        ---------------------------------------------
```

Other reasons are, e.g., `'results.txt' not found`, `No line 10 in 'results.txt', which has 6 lines`, or
`No field 5 in line 'Energy: -42.5000 Ry'`.

## Comparing values

When both the calculated and the reference values are numbers, they are compared numerically; otherwise they are
compared as strings, and must be equal. Write the reference in quotes to compare it as a string although it looks like a
number, e.g. a version or a hash: `1.10` and `1.1` are the same number, and so are `12e4` and `120000`. A tolerance does
not apply to a reference in quotes.

Without a tolerance, numbers must be equal. `tol` is an absolute tolerance:

```yaml
energy:
  file: results.txt
  grep: "Energy:"
  field: 2
  value: -42.5000
  tol: 1e-4      # pass if |calculated - reference| <= 1e-4
```

`rtol` is relative to the reference value, so that values of different sizes can share it. With both, the larger one is
used, so `tol` covers the values that should be zero:

```yaml
forces:
  file: results.txt
  grep: "Forces:"
  rtol: 1e-3     # pass if |calculated - reference| <= 1e-3 * |reference|
  tol: 1e-6      # or <= 1e-6
  match: [x, y, z]
  field: [2, 3, 4]
  value: [152.3104, 0.021534, 0.000000]
```

The tolerance of a small value is small too, and the program must print enough digits for it: with `rtol: 1e-3`, a value
printed as `0.02` fails as an unreliable comparison, as its last digit is larger than the tolerance `2e-5`. Use a larger
`tol` or `rtol` for such values.

A failed numeric comparison shows the details:

```
      total_energy                                         [FAIL]
        ---------------------------------------------
        Calculated value : -42.50003
        Reference value  : -42.4
        Difference       : 0.10003
        Deviation [%]    : 0.235920
        Tolerance        : 0.0001
        Tolerance [%]    : 0.000236
        ---------------------------------------------
```

### Tolerance and precision

A tolerance smaller than the precision of the calculated value, as printed, cannot be checked: a value printed as
`1.23` cannot resolve differences smaller than `0.01`. Such a match fails as an unreliable comparison:

```
      short                                                [FAIL]
        ---------------------------------------------
        Unreliable comparison: the tolerance is smaller than the precision of the calculated value
        Calculated value    : 1.23
        Effective precision : 0.01
        Tolerance           : 1e-06
        Use a tolerance of at least 0.01, or print the value with more digits
        ---------------------------------------------
```

Either relax the tolerance, or make the executable print more digits. A zero printed in scientific notation (e.g.
`0.00000000E+000`) is exact, so any tolerance is accepted for it, as for `inf` and `nan`. An integer compared with an
integer is exact too, so that a group can set `tol` for energies and also count iterations.

Some builds need larger tolerances, e.g. in single precision, on a GPU or without optimisation. Instead of increasing
those of the test files, multiply them all for one run:

```bash
pseudotest tests/ -D ./bin-single --tolerance-factor 100
```

### Special values

- Fortran exponents such as `1.5D+00` are numbers, and so are those without a letter, `0.15-100`.
- `inf` and `nan` are numbers: equal infinities match, and so do two `nan`s (`.inf` and `.nan` in YAML).
- `value: true` matches `true`, `T`, `.TRUE.` and other spellings, and `value: false` the opposite ones. `yes` and `no`
  are strings in a test file.

## Complete example

```yaml
Name: Solver regression suite
Executable: solver.x

Inputs:
  case_01.in:
    ExtraFiles: [basis.dat, pseudo.UPF]
    Processors: 4
    Matches:
      results:
        file: results.txt
        Total Energy:
          grep: "Total energy:"
          field: 3
          value: -42.5000
          tol: 1e-4
        Convergence Flag:
          line: 5
          field: 2
          value: converged
        Band Gap:
          grep: "Band gap"
          column: 21
          value: 1.0342
          tol: 1e-3
      Warning count:
        file: run.log
        grep: WARNING
        count: 0
      Restart File:
        file: restart.bin
        size: 65536
      Output summary:
        directory: output
        file_is_present: summary.txt

  # Restarts from the files written by case_01.in
  case_02.in:
    Matches:
      Final Status:
        file: stdout
        line: -1
        field: 1
        value: DONE

  # A case expected to fail (negative testing)
  bad_input.in:
    ExpectedFailure: true
    Matches:
      Error message:
        file: stderr
        grep: "Invalid input"
        count: 1
```

## Running tests

```bash
pseudotest test.yaml -D ./bin
```

The main options are `-D` for the directory of the executables, which are otherwise looked up in the current directory
and in those of `PATH`, `-t` for the timeout of each input (600 seconds by
default), `-r` for a report, `-p` to keep the working directory, and `-v`/`-vv` for more messages. See
[Command line](reference.md#pseudotest) for all of them.

### Running several test files, or some inputs

```bash
pseudotest tests/ -D ./bin --jobs 4 --junit results.xml
pseudotest test.yaml -D ./bin -i 'water_*' -i methane.in
pseudotest tests/ -D ./bin --label fast
```

Several test files are listed with their outcomes at the end, `[SKIP]` being for those that are disabled or have none of
the selected inputs. The test files of a directory are its `.yaml` and `.yml` files, and those of its subdirectories,
except the hidden ones and those with neither `Name` nor `Inputs`, such as masks files.
`--junit` writes a report that GitLab, Jenkins and other continuous integration systems can display.

The test files run one after the other, or several at the same time with `--jobs`, one per processor with `0`. The
messages of each test file are kept together. Set the number of threads of the program so that all the jobs fit on the
machine. With MPI, `--jobs 8 --max-processors 16` takes the `Processors` of the inputs into account.

`-i` only runs the inputs whose names match a pattern. To always skip an input, add `Enabled: false` to it. At the top
of the test file, `Enabled: false` skips the whole file, and an input cannot change that. As the inputs share the
working directory, one that reads the files of a previous input needs it to run too: see
[DependsOn](#inputs-that-need-another-one).

`--label` only runs the test files that have this label, given at their top with e.g. `Labels: [fast, mpi]`, and
`--exclude-label` those that do not have it.

`--list` shows the inputs that these options select, without running anything. `--durations 10` lists the ten slowest
inputs at the end of a run.

### Running the failures again

```bash
pseudotest tests/ -D ./bin --report report.yaml
pseudotest tests/ -D ./bin --report report.yaml --failed report.yaml
```

`--failed` leaves out the inputs that passed according to a report. As each run adds its results to the report, the
second command can be repeated until nothing is left. Remove the report to run everything again, e.g. after a change
that could break an input that passed. The report must exist, but it can be empty. `--fail-fast`, or `-x`, stops at the
first failure: with `--failed`, the inputs that were not reached run the next time.

### Checking test files without running them

```bash
pseudotest tests/ --check
```

`--check` finds the mistakes in the test files, and the input, extra and reference files that are missing. The program
does not have to be built.

### Known failures

A test that fails because of a known problem can say so, instead of being disabled or having larger tolerances:

```yaml
Inputs:
  metal.in:
    KnownFailure: "The mixing does not converge, issue 12"   # the execution, or any of the matches
  water.in:
    Matches:
      energy: {file: results.txt, grep: "Total energy:", field: 3, value: -42.5000, tol: 1e-4}
      forces:
        known_failure: "Wrong sign on the last atom, issue 34"   # any match of the group
        file: forces.txt
        first: {line: 1, field: 2, value: 0.123, tol: 1e-3}
        last: {line: -1, field: 2, value: -0.123, tol: 1e-3}
```

These failures are shown as `[KNOWN]`, with the reason, and do not make the test fail:

```
      last                                                 [KNOWN]
        ---------------------------------------------
        Known failure: Wrong sign on the last atom, issue 34
        Calculated value : 0.1230
```

Once the problem is solved, everything in the input, the group or the match passes, and a message at the end says so,
even with `-q`. Remove then the key, as the test would not notice if it failed again:

```
Known failure that does not fail any more: Wrong sign on the last atom, issue 34 ('forces' of 'water.in')
```

A match with `<<: *anchor` also takes the `known_failure` of the anchor. Add `known_failure: null` to it if it is not
known to fail.

### Inspecting failures

When an execution fails, the last 10 lines of its standard output and error are shown, or all of them with `-vv`.
The YAML report has the reason of the failure, and the JUnit report these outputs too. With `-q`, only the failures are
shown.

Add `-p` to keep the working directory, whose path is printed at the start of the run, and inspect the files there:

```bash
pseudotest test.yaml -D ./bin -p
```

`--preserve-failed DIR` only keeps the working directories of the test files that fail, and moves them to `DIR`, under
the paths of the test files. This makes them easy to save as artifacts of a continuous integration job. Choose a
directory outside those of the tests, as the YAML files of the outputs could be taken for test files.

## Updating test files

`pseudotest-update` runs a test, like `pseudotest`, and then updates its test file. It has three modes.

### Update tolerances

```bash
pseudotest-update test.yaml -D ./bin --tolerance
```

For each failing numeric match, sets `tol` to `|calculated - reference| × 1.1` rounded up to two significant figures,
e.g. `0.0038` for a difference of `0.0034`. Between integers, such as the number of lines of a `count`, it is the exact
difference. The tolerance is never smaller than the precision of the calculated value,
so that the match passes on the next run. Reference values are not changed. If the values are equal, and the match only
fails because `tol` is smaller than the precision, `tol` becomes `0.0`.

### Update reference values

```bash
pseudotest-update test.yaml -D ./bin --reference       # failing matches only
pseudotest-update test.yaml -D ./bin --reference-all   # all matches
```

Replaces the reference values of the failing matches (`--reference`, `-r`) or of all matches (`--reference-all`,
`-R`) with the calculated values. Tolerances are not changed. The new values keep the format of the old ones: a
reference written as `1.25568282E-01` stays in scientific notation with the same number of digits, and `-42.5000`
keeps four decimals. If rounding to these digits would use more than half of the tolerance, the value is written as the
program printed it, so that the match does not fail with a small difference.

When several inputs share the same matches, at the top level or with YAML anchors, a reference cannot have the values of
all of them. The value of the first one is kept, with a warning.

### Update some matches only

```bash
pseudotest-update test.yaml -D ./bin --reference --match 'Total energy' --match 'Band*'
```

`--match` only updates the matches with these names, which can be patterns. The name of a group selects all its matches.
For a match whose name is used several times, give its whole path, e.g. `'Energies > Total'`.

### Reference files

`--reference` and `--reference-all` also replace the reference files of the [table
matches](#compare-a-table-with-a-reference-file) with the files that the test wrote. A whole file is replaced, with its
comments, even if the match only compares one `field`. It only has the [table](#find-a-table-inside-a-file) if the match
has a `grep` or a `regex`. Nothing is replaced, and a warning is printed, if the new file has no values, or has `nan` or
text instead of a number. The same applies to a reference file that a match with `protected: true` also uses. When
several matches use a reference file for different files, only the first one is taken into account, with a warning.
Several test files should not share a reference file, as the last one of them would replace it.

### Preview the changes

`--dry-run` shows how the test file and the reference files would change, and does not write them:

```bash
pseudotest-update test.yaml -D ./bin --reference --dry-run
```

```diff
--- test.yaml
+++ test.yaml
@@ -7,4 +7,4 @@
         file: results.txt
         grep: "Total energy:"
         field: 3
-        value: -42.5000
+        value: -42.5123
```

### Write to a different file

```bash
pseudotest-update test.yaml -D ./bin --reference --output updated.yaml
```

The original file is left untouched, and so are the reference files; `updated.yaml` is written even if there is nothing
to update. Comments, numbers, quotes and indentation are preserved in both cases, except that:

- a file indented in several ways gets the indentation of its first input and of its first list;
- the spaces that align the values are removed;
- a list in brackets written on several lines is written on a single one;
- lines that end in several ways, LF and CRLF, all get LF;
- `.NaN` is written as `.nan`, and a character given by its code in a text, such as `"\u00e9"`, as itself.

The exit code is that of the test before the update, so it is `1` when a match failed, even if the update fixed it. Run
`pseudotest` again to check the updated file.

`pseudotest-update` also accepts several test files or directories, except with `--output`, and the options of
`pseudotest`, except `--check`, `--list` and `--fail-fast`. `--timeout` and `--report` only have long options, as `-t`
and `-r` select the update mode. Nothing is updated if one of them is missing or is not a test file.

### What is never updated

- Matches with `protected: true`, set on the match or on one of its groups. This is useful for references obtained
  in another way, e.g. theoretical values:

    ```yaml
    Critical Reference:
      file: results.txt
      grep: "Final value"
      field: 3
      value: 123.45
      protected: true
    ```

- `file_is_present` and `file_is_missing` checks.
- [Known failures](#known-failures).
- Matches whose value could not be extracted.
- Numeric references that the calculated value would replace with `nan` or with text, such as a Fortran overflow `***`.
  A warning is printed instead.
- References inherited from a group, as other matches can use them. A warning is printed too.

### Broadcast and tolerance updates

When a tolerance update applies to a broadcast match, a single `tol` is expanded to a list, and only the elements of
the failing matches are changed. With the outputs `1.0000000` and `2.0034000`, this match:

```yaml
multi:
  file: [r1.txt, r2.txt]
  grep: "Value:"
  field: 2
  value: [1.0, 2.0]
  tol: 1e-6
```

becomes:

```yaml
multi:
  file: [r1.txt, r2.txt]
  grep: "Value:"
  field: 2
  value: [1.0, 2.0]
  tol:
  - 1e-6
  - 0.0038
```

## Comparing two builds

`pseudotest-compare` runs a test with two builds of a program, and checks that they write the same files, byte for byte.
Use it to show that a change, such as a refactoring, does not alter any result: unlike the matches, which it ignores, it
sees every digit of every file.

```bash
pseudotest-compare test.yaml --baseline ./bin-old --candidate ./bin-new
```

Each build has its own working directory, in which the inputs run in the order they are listed, as with `pseudotest`.
After each input, the files of the two directories are compared:

```
Inputs:
  case_01.in                                               [ OK ]
  case_02.in                                               [FAIL]
    ---------------------------------------------
    output.txt:12: first of 3 different lines
      baseline  : 'Energy: -42.50001'
      candidate : 'Energy: -42.50002'
    ---------------------------------------------
```

- A difference is reported for the input that made it, and not again for the next ones if they leave the file as it is.
  A file that a later input changes, e.g. by appending to it, is compared again as a whole.
- `stdout` and `stderr` are not compared, and neither are the input file and the `ExtraFiles`, unless the program
  changes them. The comparison fails if no file is compared, e.g. because the program only writes to
  `stdout`. Add `--streams` to compare `stdout` and `stderr` too, with masks for the times they contain.
- The exit codes must be the same, and no execution can time out. When both builds end in the same way, but not as the
  test expects, the input passes with a warning. The comparison fails if no input that should succeed does with the
  baseline.

Two builds are only expected to agree to the last digit if they use the same compiler, options and libraries, and run on
the same machine.

### Ignoring dates and versions

Text that legitimately changes from one run to the next is hidden with a masks file, given with `--masks`. It is a list
of masks, each with a pattern for the files it applies to and a regular expression. Only the text matched by the
groups of the expression, in parentheses, is ignored, for every match in the line, and the rest of the line is still
compared:

```yaml
- file: "*.dat"
  line: 1
  mask: '^# Written by solver (\S+) on (\d{4}-\d{2}-\d{2})$'
- file: "logs/*"
  mask: 'Elapsed time: +(\S+)'
```

A line that the expression does not match is compared as it is. Without `line`, every line of the file is masked.

### Ignoring files and small differences

A masks file can also give the files that are not compared, such as a log or a binary file with a date, and tolerances
for the numbers of a file:

```yaml
- file: "*.log"
  ignore: true
- file: "*.dat"
  tol: 1e-10
  rtol: 1e-8
```

The rest of a line must still be the same, except for its spacing. A record does not check the numbers of the files with
a tolerance.

### Comparing a whole test suite

Like `pseudotest`, `pseudotest-compare` accepts several test files and directories, and has the options `--jobs` and
`--junit`:

```bash
OMP_NUM_THREADS=1 pseudotest-compare tests/ -b ./bin-old -c ./bin-new -m masks.yaml --jobs 0 --report report.yaml
```

A summary lists the files that differ. The masks and the report can be in a directory given as an argument, with
a warning, as they are not test files.

### Keeping a record of the outputs

Comparing each change with the previous version does not show a drift over many changes. `pseudotest-record` writes a
small file with a hash of the outputs of each test file, to be kept with the sources, from the report of a comparison:

```bash
pseudotest-record write baseline.toml report.yaml --key commit=0c2b68b --key compiler=gfortran-13
```

```toml
commit = "0c2b68b"
compiler = "gfortran-13"

[hashes]
"tests/solver.yaml" = "77af778b51abd4a3c51c5ddd97204a9c3ae614ebccb75a606c3b6865aed6744e"
```

The record holds the outputs of the *baseline*, without the text hidden by the masks. It is not written if an input did
not end as expected with the baseline. Later, check that a baseline still
gives the same outputs:

```bash
pseudotest-record check baseline.toml new-report.yaml --key compiler=gfortran-13
```

It lists the test files whose outputs are not the same, those that were added or removed, and the inputs that did not
end as expected with the baseline. The values given with
`--key` must be those of the record. A record only makes sense for one machine type, compiler and set of libraries, so
write in it those that matter. The hashes do not tell what changed: compare the two builds to see it.

The record names the test files by their paths as they were given. Run `pseudotest-compare` from the same directory each
time, with the same test files, masks and `--streams`, or everything is listed as different.

## MPI execution

Set `MPIEXEC` to your MPI launcher to run the executable in parallel:

```bash
MPIEXEC=mpiexec pseudotest test.yaml -D ./bin
```

The launcher is prefixed to the command, with the number of processes given by `Processors`:

```
mpiexec -np 4 solver.x case_01.in
```

`MPIEXEC` can include options of the launcher, e.g. `MPIEXEC="mpirun --oversubscribe"`. For a launcher or a wrapper with
another flag than `-np`, set `MPIEXEC_NUMPROC_FLAG`; those of the common launchers are known.

Different inputs can use different numbers of processes:

```yaml
Inputs:
  small.in:
    Processors: 1
    Matches: ...
  large.in:
    Processors: 16
    Matches: ...
```

When `MPIEXEC` is not set, `Processors` has no effect. The launchers and their flags are listed in the
[Reference](reference.md#environment-variables).

## Reports

Pass `--report FILE` to append a YAML document with the results of the run to `FILE`:

```bash
pseudotest test.yaml -D ./bin --report results.yaml
```

Several runs can append to the same file, which then holds one document per run. The report lists, for every match,
its parameters, the calculated value, the reference value, its status (`pass` or `fail`), and the reason of a
failure; see [Report](reference.md#report) for its format. It is useful as a CI artifact or for further processing.

## Upgrading from 1.x

Version 2 finds mistakes in the test files that version 1 ignored, so some test files need changes. The
[changelog](https://github.com/micaeljtoliveira/pseudotest/blob/main/CHANGELOG.md) lists them all.

1. Check all the test files, without running anything, and correct the errors:

    ```bash
    pseudotest tests/ --check
    ```

    | Error or failure | What to do |
    |---|---|
    | Unknown key | Correct its name. A top-level key that only defines a YAML anchor must start with `x-` |
    | A match named after a parameter | Rename the match, e.g. `comment` as `Comment` |
    | A parameter without effect | Remove it |
    | `yes` or `no` instead of a boolean | Write `true` or `false` |

2. Run the tests. These matches and inputs passed with version 1, and can now fail:

    | Failure | What to do |
    |---|---|
    | The reference is compared as text | Remove the quotes of the number |
    | The file was not written by this input | The match was checking the output of a previous input, or an extra file. Correct it, or add `from_previous: true` if it is intended |
    | The column is inside a number | Correct `column`, which was extracting only the end of the number |
    | The input ended with another exit code | `ExpectedFailure: 1` means the exit code 1. Write `true` for any failure |
    | The input timed out or could not be started | It is no longer an expected failure |
    | A program that reads its standard input stops | Its standard input is empty, unless it has `InputMethod: stdin` |

3. Look at the scripts that use the commands. Some
   [exit codes and names in the reports](https://github.com/micaeljtoliveira/pseudotest/blob/main/CHANGELOG.md) are
   different, and `pseudotest-compare` fails when there was nothing to compare.

4. In CI, a single command can replace a loop over the test files:

    ```bash
    pseudotest tests/ -D ./bin -j 0 --junit results.xml
    ```

## Troubleshooting

### Errors in the test file

Mistakes in the test file stop the run with exit code `2` and a one-line message, e.g.:

```
ERROR: Unknown match parameter 'fiel' in 'Inputs > input.txt > Matches > energy'
ERROR: Match 'Inputs > input.txt > Matches > energy' requires a 'file' or 'directory' parameter
ERROR: Executable 'solver.x' not available at bin/solver.x
```

Add `-vv` to see the traceback.

### Seeing the command

Add `-v` to see the command of each input, with its arguments and the MPI launcher.

### Executable not found

- Check that `Executable` matches the file name of the executable.
- Check that the directory given to `-D` contains it. The directories of `PATH` are only searched without `-D`, so that
  an installed program is not tested instead of a build that is missing.
- Check that it is executable (`chmod +x`).

### A value cannot be extracted

The failure gives the reason: the file does not exist, the `grep` text is not in it, or the line, field or column is
out of range. Add `-p` to keep the working directory, and open the file there to check it.

### Timeouts

A timeout is reported as `=== case_01.in: timed out after 600 s ===`.

- Increase `--timeout`, or the `Timeout` of the input. On a slow machine or with a debug build, multiply all of them
  with `--timeout-factor`.
- Add `-vv` to see the full output of the executable.
- The executable and the processes it started are asked to stop, and killed after 5 seconds. When the executable ends by
  itself, the processes that it left in the background are killed.
- Check the MPI settings, and that the launcher is available.

### Unexpected updates

- Matches with `protected: true` are never changed, and neither are `file_is_present` and
  `file_is_missing` checks.
- `--tolerance` and `--reference` only change failing matches; `--reference-all` changes all of them.
