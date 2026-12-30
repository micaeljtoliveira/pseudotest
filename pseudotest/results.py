"""Results of the evaluation of matches, and of the run of a test file.

A :class:`MatchResult` holds everything known about one evaluated match. It is displayed by
:class:`pseudotest.formatting.Console`, written to the report by :class:`pseudotest.report.ReportWriter`,
and used by :mod:`pseudotest.config_updater` to update the test file.

A :class:`RunSummary` is returned by :meth:`pseudotest.runner.PseudoTestRunner.run` for a whole test file.
"""

from collections import ChainMap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pseudotest.exceptions import ExitCode

# Why an input was not run, with the option --fail-fast
STOPPED = "Stopped after a failure"


@dataclass
class MatchResult:
    """Outcome of the evaluation of one match.

    Attributes:
        name: Name of the match, as displayed
        params: Parameters of the match, including the inherited ones
        passed: Whether the match passed
        calculated: Value extracted from the outputs, or None when none could be extracted
        reference: Reference value the calculated value is compared to
        reference_key: Parameter holding the reference value, when known
        tolerance: Absolute tolerance of the comparison, if any, i.e. the larger of ``tol`` and ``rtol``
        difference: Absolute difference of a numeric comparison
        precision: Precision of the calculated value, set when the tolerance is smaller than it
        reason: Why the match failed
        groups: Names of the groups containing the match, from the outermost one
        known_failure: Why the match is known to fail, if it is
    """

    name: str
    params: ChainMap[str, Any]
    passed: bool
    calculated: str | None = None
    reference: Any = None
    reference_key: str | None = None
    tolerance: float | None = None
    difference: float | None = None
    precision: float | None = None
    reason: str | None = None
    groups: tuple[str, ...] = ()
    known_failure: str | None = None

    @property
    def status(self) -> str:
        """``"pass"``, ``"fail"`` or ``"known failure"``."""
        return _status(self.passed, self.known_failure)

    @property
    def failed(self) -> bool:
        """Whether the match makes the test fail, contrary to a known failure."""
        return self.status == "fail"


def _status(passed: bool, known_failure: str | None) -> str:
    """Return the outcome of a match or an execution, as written in the reports."""
    return "pass" if passed else "known failure" if known_failure else "fail"


@dataclass
class InputResult:
    """Outcome of an input of a test file.

    Attributes:
        name: Name of the input
        enabled: Whether the input is enabled; a disabled input is not run
        passed_execution: Whether the executable succeeded, or failed as expected
        execution_error: Why the execution did not pass
        elapsed: Elapsed time of the execution, in seconds
        match_results: Results of its matches, in the order of their evaluation
        skip_reason: Why the input was not run, e.g. as it is disabled or needs one that failed
        stdout: Standard output of an execution that did not pass, or its end, if it can be read
        stderr: The same for its standard error
        known_failure: Why the execution or the matches are known to fail, if they are
    """

    name: str
    enabled: bool = True
    passed_execution: bool = True
    execution_error: str | None = None
    elapsed: float = 0.0
    match_results: list[MatchResult] = field(default_factory=list)
    skip_reason: str | None = None
    stdout: str | None = None
    stderr: str | None = None
    known_failure: str | None = None

    @property
    def status(self) -> str:
        """Outcome of the execution: ``"pass"``, ``"fail"`` or ``"known failure"``."""
        return _status(self.passed_execution, self.known_failure)

    @property
    def failed_execution(self) -> bool:
        """Whether the execution makes the test fail, contrary to a known failure."""
        return self.status == "fail"


@dataclass
class RunSummary:
    """Outcome of the run of a test file.

    Attributes:
        name: Name of the test
        enabled: Whether the test is enabled; a disabled test is not run
        failed_executions: Number of inputs whose execution failed, except for the known failures
        match_results: Results of the evaluated matches, in the order of their evaluation
        updated_file: Test file written by ``pseudotest-update``, if any
        inputs: Outcome of each selected input, in order
        skip_reason: Why the test was not run, if it is disabled
    """

    name: str
    enabled: bool = True
    failed_executions: int = 0
    match_results: list[MatchResult] = field(default_factory=list)
    updated_file: Path | None = None
    inputs: list[InputResult] = field(default_factory=list)
    skip_reason: str | None = None

    @property
    def total_matches(self) -> int:
        """Number of evaluated matches."""
        return len(self.match_results)

    @property
    def failed_matches(self) -> int:
        """Number of failed matches, except for the known failures."""
        return sum(result.failed for result in self.match_results)

    @property
    def known_failures(self) -> int:
        """Number of executions and matches that failed, as they are known to."""
        statuses = [result.status for result in self.inputs] + [result.status for result in self.match_results]
        return statuses.count("known failure")

    @property
    def passed(self) -> bool:
        """Whether all the executions and matches passed, except for the known failures."""
        return self.failed_executions == 0 and self.failed_matches == 0

    @property
    def exit_code(self) -> int:
        """Exit code of the command running the test: ``OK`` or ``TEST_FAILURE``."""
        return ExitCode.OK if self.passed else ExitCode.TEST_FAILURE
