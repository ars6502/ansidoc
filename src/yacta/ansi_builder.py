from __future__ import annotations
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from hyphen import Hyphenator
from .common import *

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

def get_padding(style: Dict[str, object]) -> Tuple[int, int, int, int]:
    """Return block padding as ``(top, bottom, left, right)`` integers.

    Missing padding declarations default to zero.
    """
    return (
        int(style.get("padding-top", 0)),
        int(style.get("padding-bottom", 0)),
        int(style.get("padding-left", 0)),
        int(style.get("padding-right", 0)),
    )


def get_wrap_width(style: Dict[str, object]) -> Optional[int]:
    """Return the available text width inside a styled block.

    When ``max-width`` is present, the method subtracts left and right padding to
    produce the width available to the actual text content. ``None`` means the text
    should not be wrapped to a specific width.
    """
    max_width = style.get("max-width")
    if max_width is None:
        return None

    _, _, padding_left, padding_right = get_padding(style)
    return max(1, int(max_width) - padding_left - padding_right)

class ANSIBuilder:
    """Build ANSI escape sequences and styled terminal output fragments.

    This class owns all knowledge of how colors, resets, inline emphasis, and
    padded block output are translated into terminal control sequences. Keeping the
    logic here makes the rest of the renderer operate mainly on plain text and
    layout decisions.
    """
    RESET = "\033[0m"
    BOLD = "\033[1m"
    BOLD_OFF = "\033[22m"
    STYLE_CODES = {
        "BOLD": "1",
        "DIM": "2",
        "ITALIC": "3",
        "UNDERLINE": "4",
        "REVERSE": "7",
        "BLACK": "30",
        "RED": "31",
        "GREEN": "32",
        "YELLOW": "33",
        "BLUE": "34",
        "MAGENTA": "35",
        "CYAN": "36",
        "WHITE": "37",
        "BRIGHT_BLACK": "90",
        "BRIGHT_RED": "91",
        "BRIGHT_GREEN": "92",
        "BRIGHT_YELLOW": "93",
        "BRIGHT_BLUE": "94",
        "BRIGHT_MAGENTA": "95",
        "BRIGHT_CYAN": "96",
        "BRIGHT_WHITE": "97",
    }

    def fg(self, rgb: Tuple[int, int, int]) -> str:
        """Return the ANSI escape sequence for a 24-bit foreground color."""
        r, g, b = rgb
        return f"\033[38;2;{r};{g};{b}m"

    def bg(self, rgb: Tuple[int, int, int]) -> str:
        """Return the ANSI escape sequence for a 24-bit background color."""
        r, g, b = rgb
        return f"\033[48;2;{r};{g};{b}m"

    def block_prefix(self, style: Dict[str, object]) -> str:
        """Build the base ANSI prefix for a rendered block.

        The prefix applies the block-level foreground and background colors defined by
        a style map. It is prepended to each physical output line in the block and also
        used after inline resets so block colors continue to apply.
        """
        parts: List[str] = []
        if "color" in style:
            parts.append(self.fg(style["color"]))  # type: ignore[arg-type]
        if "background-color" in style:
            parts.append(self.bg(style["background-color"]))  # type: ignore[arg-type]
        return "".join(parts)

    def visible_len(self, rendered: str) -> int:
        """Return the printable width of a rendered string.

        ANSI escape sequences do not occupy terminal columns, so they are removed
        before counting characters.
        """
        return len(ANSI_RE.sub("", rendered))

    def pad_rendered_line(self, rendered: str, target_width: int) -> str:
        """Pad a rendered string with spaces up to ``target_width`` visible columns.

        The method measures width after stripping ANSI escapes so padding aligns with
        what the terminal actually displays rather than with the raw string length.
        """
        visible = self.visible_len(rendered)
        return rendered + (" " * max(0, target_width - visible))

    def render_token(self, token: Token, block_prefix: str = "") -> str:
        """Render a ``Token`` into ANSI text, restoring the block style afterward.

        If the token has inline styles, the method emits a style escape sequence, the
        token text, and then resets terminal state. When ``block_prefix`` is supplied,
        it is re-applied after the reset so block colors remain active for the rest of
        the line.
        """
        if not token.styles:
            return token.text

        codes = [self.STYLE_CODES[style] for style in token.styles]
        restore = f"{self.RESET}{block_prefix}" if block_prefix else self.RESET
        return f"\033[{';'.join(codes)}m{token.text}{restore}"

    def render_plain_line(self, parts: List[Token], block_prefix: str) -> str:
        """Render a sequence of tokens separated by single spaces.

        This preserves the token order exactly as it appears in the wrapped line model
        and applies inline ANSI styling token by token.
        """
        return " ".join(self.render_token(part, block_prefix) for part in parts)

    def justify_rendered_line(self, parts: List[Token], width: int, block_prefix: str) -> str:
        """Render and justify a non-final line to exactly ``width`` columns.

        Visible spacing is distributed across the gaps between tokens while each token
        continues to be rendered with its inline styles. The calculation is based on
        visible character widths rather than raw string lengths.
        """
        if not parts:
            return " " * width
        if len(parts) == 1:
            return self.render_token(parts[0], block_prefix)

        total_chars = sum(len(part.text) for part in parts)
        gaps = len(parts) - 1
        total_spaces = width - total_chars
        base, extra = divmod(total_spaces, gaps)

        output: List[str] = []
        for index, part in enumerate(parts[:-1]):
            output.append(self.render_token(part, block_prefix))
            output.append(" " * (base + (1 if index < extra else 0)))
        output.append(self.render_token(parts[-1], block_prefix))
        return "".join(output)

    def align_rendered_line(
        self,
        rendered: str,
        visible: str,
        width: Optional[int],
        alignment: str,
    ) -> str:
        """Apply left, right, or center alignment to a rendered line.

        ``visible`` supplies the plain-text version of the line so alignment can be
        computed correctly even when ``rendered`` contains ANSI escape sequences.
        """
        if width is None:
            return rendered

        visible_len = len(visible)
        if visible_len >= width:
            return rendered

        if alignment == "right":
            return (" " * (width - visible_len)) + rendered
        if alignment == "center":
            left = (width - visible_len) // 2
            right = width - visible_len - left
            return (" " * left) + rendered + (" " * right)
        return rendered + (" " * (width - visible_len))

    def name_prefix(self, style: Dict[str, object]) -> str:
        """Build the ANSI prefix for description-list labels.

        Description names may use ``name-color`` when present, otherwise they inherit
        the normal text color. The background color, if any, is always preserved so the
        label blends into the containing block.
        """
        parts: List[str] = []
        if "name-color" in style:
            parts.append(self.fg(style["name-color"]))  # type: ignore[arg-type]
        elif "color" in style:
            parts.append(self.fg(style["color"]))  # type: ignore[arg-type]
        if "background-color" in style:
            parts.append(self.bg(style["background-color"]))  # type: ignore[arg-type]
        return "".join(parts)

    def render_description_name(self, name: str, style: Dict[str, object], block_prefix: str) -> str:
        """Render the leading name of a description item in bold, with optional color.

        The generated string resets styling at the end of the label and then restores
        the surrounding block prefix so subsequent description text continues with the
        block's normal styling.
        """
        name_prefix = self.name_prefix(style)
        if not name_prefix:
            return f"{self.BOLD}{name}{self.BOLD_OFF}"
        return f"{name_prefix}{self.BOLD}{name}{self.RESET}{block_prefix}"

    def render_lines_block(
        self,
        rendered_lines: List[str],
        style: Dict[str, object],
        visible_lines: Optional[List[str]] = None,
    ) -> str:
        """Wrap already-rendered lines in block-level padding and color styling.

        This method is responsible for adding top and bottom blank padding lines, left
        and right space padding, and the block-level ANSI prefix/reset around every
        physical output line.
        """
        padding_top, padding_bottom, padding_left, padding_right = get_padding(style)
        prefix = self.block_prefix(style)

        if not rendered_lines:
            rendered_lines = [""]

        if visible_lines is None:
            visible_lines = [ANSI_RE.sub("", line) for line in rendered_lines]

        content_width = max(len(line) for line in visible_lines) + padding_left + padding_right
        blank_line = " " * content_width
        visible_width = max(len(line) for line in visible_lines)

        lines: List[str] = []

        for _ in range(padding_top):
            lines.append(f"{prefix}{blank_line}{self.RESET}")

        for rendered_line in rendered_lines:
            padded = self.pad_rendered_line(rendered_line, visible_width)
            content_line = f"{' ' * padding_left}{padded}{' ' * padding_right}"
            lines.append(f"{prefix}{content_line}{self.RESET}")

        for _ in range(padding_bottom):
            lines.append(f"{prefix}{blank_line}{self.RESET}")

        return "\n".join(lines)

    def render_single_block(self, text: str, style: Dict[str, object]) -> str:
        """Render a one-line block using the same padding and color rules as multi-line blocks."""
        return self.render_lines_block([text], style, visible_lines=[ANSI_RE.sub("", text)])

