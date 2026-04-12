from __future__ import annotations
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from hyphen import Hyphenator

@dataclass(frozen=True)
class ParsedContentLine:
    """Container for the result of parsing one input text line.

    ``selector`` is ``None`` when the line is blank or when it does not begin with
    a recognized selector token. ``text`` always contains the remaining payload to
    render or print unchanged.
    """
    selector: Optional[str]
    text: str

class SelectorParser:
    """Parse and normalize selector tokens from both stylesheet rules and content.

    This class centralizes the rules that decide whether a selector is a built-in
    block type such as ``P`` or ``H1`` or a user-defined class selector such as
    ``.warning``. Keeping the logic here avoids duplicating selector-specific
    normalization across the renderer.
    """
    CONTENT_SELECTOR_RE = re.compile(r"^\.(\S+)\s*(.*)$")
    DESCRIPTION_SELECTOR_RE = re.compile(r"\.d\d+")
    HEADER_SELECTORS = {"H1", "H2", "H3", "H4", "H5", "H6"}
    CORE_SELECTORS = {"P", "D", *HEADER_SELECTORS}

    @classmethod
    def normalize_stylesheet_selector(cls, selector: str) -> str:
        """Normalize a selector exactly as it appears in the stylesheet.

        Element-like selectors such as ``P`` and ``H1`` are normalized to uppercase so
        style lookups remain consistent. Class selectors beginning with a dot are
        normalized to lowercase because class matching in this renderer is case
        insensitive.
        """
        selector = selector.strip()
        if selector.startswith("."):
            return selector.lower()
        return selector.upper()

    @classmethod
    def normalize_content_selector(cls, raw_selector: str) -> str:
        """Normalize a selector token extracted from the marked-up text input.

        Known core selectors are returned in uppercase. Any other selector token is
        treated as a class selector and rewritten with a leading dot and lowercase
        letters so it can be matched against the stylesheet map.
        """
        if raw_selector.upper() in cls.CORE_SELECTORS:
            return raw_selector.upper()
        return "." + raw_selector.lower()

    @classmethod
    def parse_content_line(cls, line: str) -> ParsedContentLine:
        """Parse one raw content line into a selector and associated text payload.

        Blank lines become ``ParsedContentLine(None, "")`` so callers can preserve
        paragraph spacing. Lines that do not start with a selector token are treated as
        plain text and returned with ``selector`` set to ``None``. Recognized selector
        tokens are normalized before being returned.
        """
        line = line.rstrip("\n")

        if not line.strip():
            return ParsedContentLine(None, "")

        match = cls.CONTENT_SELECTOR_RE.match(line)
        if not match:
            return ParsedContentLine(None, line)

        raw_selector = match.group(1)
        text = match.group(2)
        return ParsedContentLine(cls.normalize_content_selector(raw_selector), text)

    @classmethod
    def is_description_selector(cls, selector: str) -> bool:
        """Return ``True`` when ``selector`` should use description-list rendering.

        The renderer treats the built-in ``D`` selector and numbered description class
        selectors such as ``.d2`` the same way: the first token is rendered as a bold
        name/label and the remaining text is wrapped as the description body.
        """
        return selector == "D" or cls.DESCRIPTION_SELECTOR_RE.fullmatch(selector) is not None

    @staticmethod
    def is_column_marker(line: str, marker: str) -> bool:
        """Return ``True`` when ``line`` contains exactly one column-block marker.

        Surrounding whitespace is ignored so marker lines can be indented in the input
        file while still being recognized as structural delimiters.
        """
        return line.rstrip("\n").strip() == marker


