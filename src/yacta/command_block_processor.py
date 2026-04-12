from __future__ import annotations
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from hyphen import Hyphenator

COMMAND_BLOCK_OPEN = "{{{"
COMMAND_BLOCK_CLOSE = "}}}"



@dataclass(frozen=True)
class ParsedCommandBlock:
    """Represent one parsed command-expansion block from the content file.

    ``command`` stores the command line extracted from the opening ``{{{ ...`` line.
    ``stdin_text`` stores the literal multiline payload found between the opening and
    closing markers. That payload is later piped to the command's standard input and
    the resulting standard output is fed back into the normal content parser.
    """
    command: str
    stdin_text: str


class CommandBlockProcessor:
    """Expand ``{{{ command ... }}}`` blocks before normal content parsing begins.

    The processor scans raw input lines for opening markers that include a command on
    the same line, collects all following lines up to the closing ``}}}`` marker,
    pipes that collected text to the command's standard input, captures the command's
    standard output, and reinserts the output lines into the parse stream in place of
    the original block.
    """
    OPEN_RE = re.compile(r"^\s*\{\{\{\s*(?P<command>.*?)\s*$")

    @classmethod
    def parse_opening_line(cls, line: str) -> Optional[str]:
        """Return the command embedded in a command-block opening line.

        The opening marker must appear on the same line as the command text, for
        example ``{{{ sort -r``. Surrounding whitespace is ignored. When the line is
        not a command-block opener, ``None`` is returned.
        """
        match = cls.OPEN_RE.match(line.rstrip("\n"))
        if not match:
            return None
        return match.group("command").strip()

    @staticmethod
    def is_closing_line(line: str) -> bool:
        """Return ``True`` when ``line`` is the closing ``}}}`` marker.

        Surrounding whitespace is ignored so the marker can be indented in the input
        file without affecting recognition.
        """
        return line.rstrip("\n").strip() == COMMAND_BLOCK_CLOSE

    @classmethod
    def parse_block(cls, raw_lines: List[str], start_index: int) -> Tuple[ParsedCommandBlock, int]:
        """Parse one command block starting at ``start_index``.

        The opening line contributes the command, every following raw line up to the
        closing marker becomes part of the command's standard input, and the returned
        integer points to the first source line after the block. A ``ValueError`` is
        raised for malformed blocks such as an empty command or a missing closing
        marker.
        """
        command = cls.parse_opening_line(raw_lines[start_index])
        if command is None:
            raise ValueError("Invalid command block: missing opening '{{{' marker")
        if not command:
            raise ValueError("Invalid command block: missing command after '{{{' marker")

        stdin_lines: List[str] = []
        index = start_index + 1

        while index < len(raw_lines):
            raw_line = raw_lines[index]
            if cls.is_closing_line(raw_line):
                return ParsedCommandBlock(command, "".join(stdin_lines)), index + 1

            stdin_lines.append(raw_line)
            index += 1

        raise ValueError("Invalid command block: missing closing '}}}'")

    @staticmethod
    def run_command(command: str, stdin_text: str) -> List[str]:
        """Execute ``command`` with ``stdin_text`` piped to standard input.

        The command line is split with ``shlex.split`` and executed with
        ``shell=False`` so arguments are parsed predictably and shell expansion is not
        applied implicitly. Standard output is returned as a list of raw lines that
        can be reinserted into the parser input stream. Non-zero exit codes and start
        failures are reported as ``ValueError`` with the captured error details.
        """
        argv = shlex.split(command)
        if not argv:
            raise ValueError("Invalid command block: empty command")

        try:
            completed = subprocess.run(
                argv,
                input=stdin_text,
                text=True,
                capture_output=True,
                check=False,
            )
        except OSError as e:
            raise ValueError(f"Command block failed to start: {command}: {e}") from e

        if completed.returncode != 0:
            stderr = completed.stderr.rstrip("\n")
            if stderr:
                raise ValueError(
                    f"Command block failed with exit code {completed.returncode}: {command}: {stderr}"
                )
            raise ValueError(
                f"Command block failed with exit code {completed.returncode}: {command}"
            )

        return completed.stdout.splitlines(keepends=True)

    @classmethod
    def expand_blocks(cls, raw_lines: List[str]) -> List[str]:
        """Replace every command block in ``raw_lines`` with the command's output.

        The returned list can be fed directly into the rest of the parsing pipeline.
        Lines that are not part of a command block are preserved unchanged. Command
        output is inserted verbatim so it can contain normal selector lines, blank
        lines, or even structural markers such as the two-column delimiters.
        """
        expanded: List[str] = []
        index = 0

        while index < len(raw_lines):
            command = cls.parse_opening_line(raw_lines[index])
            if command is None:
                expanded.append(raw_lines[index])
                index += 1
                continue

            block, index = cls.parse_block(raw_lines, index)
            expanded.extend(cls.run_command(block.command, block.stdin_text))

        return expanded

