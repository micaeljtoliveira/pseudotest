"""Terminal formatting, color output, and display helpers for pseudotest."""

import logging
import os
import re
import sys

from pseudotest.comparator import QUOTED_NUMBER, parse_number
from pseudotest.results import MatchResult

# Control characters, except for the tabulations and the ends of the lines
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

INDENT_STEP = 2
STATUS_COLUMN = 58


def indent(level: int) -> str:
    """Return an indentation string for the given nesting *level*.

    Level 0 produces no indentation; each subsequent level adds
    :data:`INDENT_STEP` spaces.
    """
    return " " * (INDENT_STEP * level)


class Colors:
    """ANSI color codes for terminal output.

    By default, colors are used if stdout is a terminal, so that files and pipes stay clean, unless the ``NO_COLOR`` or
    ``FORCE_COLOR`` environment variable has a value.

    Args:
        enabled: Whether to use colors (default: see above)
    """

    def __init__(self, enabled: bool | None = None):
        """Initialize color codes, based on the terminal and the environment by default."""
        self.enabled = _uses_colors() if enabled is None else enabled
        if self.enabled:
            self.BLUE = "\033[34m"
            self.RED = "\033[31m"
            self.GREEN = "\033[32m"
            self.YELLOW = "\033[33m"
            self.RESET = "\033[0m"
        else:
            # No colors for non-TTY output (files, pipes, etc.)
            self.BLUE = ""
            self.RED = ""
            self.GREEN = ""
            self.YELLOW = ""
            self.RESET = ""


def _uses_colors() -> bool:
    """Whether the output has colors, see https://no-color.org and https://force-color.org. A closed one has none."""
    if os.environ.get("NO_COLOR"):
        return False
    return bool(os.environ.get("FORCE_COLOR")) or (sys.stdout is not None and sys.stdout.isatty())


class Console:
    """Output of the commands that run tests, of which only the failures are shown if it is quiet.

    Args:
        colors: Terminal colour helper (default: auto-detect TTY)
        quiet: Whether to only show the failures, with the headings they are under
    """

    def __init__(self, colors: Colors | None = None, quiet: bool = False):
        self.colors = colors or Colors()
        self.quiet = quiet
        # Headings that a quiet console has not shown yet, by level
        self._headings: dict[int, str] = {}

    def heading(self, text: str, level: int) -> None:
        """Print the title of what comes next. A quiet console only does it before something that it shows.

        The level is that of the text, or -1 for the title of everything.
        """
        if not self.quiet:
            print(f"{indent(level)}{text}")
            return
        self._headings = {other: title for other, title in self._headings.items() if other < level}
        self._headings[level] = f"{indent(level)}{text}"

    def info(self, text: str, level: int = 0) -> None:
        """Print a line, unless the console is quiet."""
        if not self.quiet:
            print(f"{indent(level)}{text}")

    def show(self, text: str, level: int = 0, under: int | None = None) -> None:
        """Print a line in any case, after the headings of the levels below *under* (default: *level*)."""
        for other in [other for other in self._headings if other < (level if under is None else under)]:
            print(self._headings.pop(other))
        print(f"{indent(level)}{text}")

    def status(self, name: str, success: bool, level: int = 2, always: bool = False) -> None:
        """Print the status of a match, an execution or a file.

        Args:
            name: Name of what passed or failed
            success: Whether it passed
            level: Nesting level (each level = :data:`INDENT_STEP` spaces)
            always: Whether a quiet console shows it even if it passed, e.g. because of a warning
        """
        colors = self.colors
        text = f"[{colors.GREEN} OK {colors.RESET}]" if success else f"[{colors.RED}FAIL{colors.RESET}]"
        write = self.info if success and not always else self.show
        write(f"{name:<{STATUS_COLUMN - len(indent(level))}} {text}", level)

    def skipped(self, name: str, level: int = 2) -> None:
        """Print the status of what did not run, with the same *name* and *level* as in :meth:`status`."""
        self._other_status(name, f"{self.colors.BLUE}SKIP", level)

    def known_failure(self, name: str, level: int = 2) -> None:
        """Print the status of what is known to fail, and did. It is not a failure for a quiet console."""
        self._other_status(name, f"{self.colors.YELLOW}KNOWN", level)

    def _other_status(self, name: str, status: str, level: int) -> None:
        self.info(f"{name:<{STATUS_COLUMN - len(indent(level))}} [{status}{self.colors.RESET}]", level)

    def details(self, lines: list[str], level: int = 2, known: bool = False) -> None:
        """Print the details of a failure between two separators.

        Args:
            lines: Detail lines to display
            level: Nesting level of what failed
            known: Whether it is known to fail, which a quiet console does not show
        """
        separator = "-" * 45
        write = self.info if known else self.show
        for line in [separator, *map(_visible, lines), separator]:
            write(line, level + 1)

    def match_result(self, result: MatchResult, level: int = 2) -> None:
        """Print the status of a match and, when it failed, why."""
        if not result.passed and not result.failed:
            self.known_failure(result.name, level)
            self.details([f"Known failure: {result.known_failure}", *_failure_details(result)], level, known=True)
            return
        self.status(result.name, result.passed, level)
        if result.failed:
            self.details(_failure_details(result), level)

    def execution_error(self, input_file: str, message: str) -> None:
        """Print why the execution of *input_file* did not complete, e.g. a timeout."""
        self._title(f"{input_file}: {message}")

    def execution_output(self, input_file: str, outputs: dict[str, str | None]) -> None:
        """Print what a failed execution wrote: the last lines, or all of them at the highest verbosity level.

        Args:
            input_file: Name of the input file for context
            outputs: Standard output and error, by name, or None for one that does not exist
        """
        show_full_output = logging.getLogger().isEnabledFor(logging.DEBUG)
        for name, content in outputs.items():
            title = f"{name.upper()} from {input_file}"
            if content is None:
                self._title(f"{title} does not exist")
            elif not content.strip():
                self._title(f"{title} is empty")
            else:
                self._title(title)
                lines = content.splitlines()
                if not show_full_output and len(lines) > 10:
                    self.show("... (showing last 10 lines, use -vv to see full output)")
                    content = "\n".join(lines[-10:])
                self.show(content)
                self.show(f"{self.colors.RED}=== End {name.upper()} ==={self.colors.RESET}")

    def _title(self, text: str) -> None:
        """Print a title in the output of a failed execution, under the heading of the input."""
        self.show("", under=2)
        self.show(f"{self.colors.RED}=== {text} ==={self.colors.RESET}")


def _visible(text: str) -> str:
    """Return *text*, which can come from an output, with its control characters escaped, as they can hide a part."""
    return _CONTROL.sub(lambda found: f"\\x{ord(found.group()):02x}", text)


def _failure_details(result: MatchResult) -> list[str]:
    """Return the detail lines explaining why *result* failed."""
    if result.calculated is None:
        # No value could be extracted
        return [result.reason or "No value extracted"]

    if result.precision is not None:
        return [
            "Unreliable comparison: the tolerance is smaller than the precision of the calculated value",
            f"Calculated value    : {result.calculated}",
            f"Effective precision : {result.precision:g}",
            f"Tolerance           : {result.tolerance}",
            f"Use a tolerance of at least {result.precision:g}, or print the value with more digits",
        ]

    if result.difference is None:
        details = [f"Calculated value : '{result.calculated}'", f"Expected value   : '{result.reference}'"]
        return [*details, QUOTED_NUMBER] if result.reason == QUOTED_NUMBER else details

    details = [
        f"Calculated value : {result.calculated}",
        f"Reference value  : {result.reference}",
        f"Difference       : {result.difference}",
    ]
    reference = abs(parse_number(result.reference) or 0.0)
    if reference > 1e-10:
        details.append(f"Deviation [%]    : {result.difference / reference * 100.0:.6f}")
    if result.tolerance:
        details.append(f"Tolerance        : {result.tolerance}")
        if reference > 1e-10:
            details.append(f"Tolerance [%]    : {result.tolerance / reference * 100.0:.6f}")
    return details
