from __future__ import annotations
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from hyphen import Hyphenator
from .common import *
from .selector_parser import *

NAMED_COLORS = {
    "black": (0, 0, 0),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "yellow": (255, 255, 0),
    "blue": (0, 0, 255),
    "magenta": (255, 0, 255),
    "cyan": (0, 255, 255),
    "white": (255, 255, 255),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "lightgray": (211, 211, 211),
    "lightgrey": (211, 211, 211),
    "darkgray": (64, 64, 64),
    "darkgrey": (64, 64, 64),
    "orange": (255, 165, 0),
    "purple": (128, 0, 128),
    "pink": (255, 192, 203),
    "brown": (165, 42, 42),
    "navy": (0, 0, 128),
    "teal": (0, 128, 128),
    "lime": (0, 255, 0),
    "olive": (128, 128, 0),
    "maroon": (128, 0, 0),
    "silver": (192, 192, 192),
}

class CSSParser:
    """Parse the tiny CSS-like stylesheet language used by the terminal renderer.

    The parser handles comment removal, block extraction, declaration validation,
    and selector normalization. Its output is a nested style map keyed by the
    normalized selectors used throughout the rendering pipeline.
    """
    BLOCK_PATTERN = re.compile(r"([^{]+)\{([^}]*)\}", re.DOTALL)
    COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
    RGB_RE = re.compile(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)")

    def parse_file(self, path: str) -> StyleMap:
        """Read and parse a stylesheet from ``path``.

        This thin convenience wrapper keeps file I/O separate from string parsing so
        ``parse`` can also be reused in tests or by callers that already have the CSS
        content in memory.
        """
        with open(path, "r", encoding="utf-8") as f:
            return self.parse(f.read())

    def parse(self, css: str) -> StyleMap:
        """Convert raw stylesheet text into the renderer's normalized style map.

        The method first strips block comments, then iterates through each ``selector
        { declarations }`` block. Declarations are parsed once per block and merged
        into every selector listed in that block, matching the compact CSS-like syntax
        supported by the tool.
        """
        css = self.strip_comments(css)
        styles: StyleMap = {}

        for match in self.BLOCK_PATTERN.finditer(css):
            selectors_part = match.group(1).strip()
            body = match.group(2).strip()
            declarations = self.parse_declarations(body)

            for selector in selectors_part.split(","):
                normalized = SelectorParser.normalize_stylesheet_selector(selector)
                if normalized not in styles:
                    styles[normalized] = {}
                styles[normalized].update(declarations)

        return styles

    @classmethod
    def strip_comments(cls, text: str) -> str:
        """Remove ``/* ... */`` comments from stylesheet text.

        Comments are stripped before any selector or declaration parsing occurs so they
        cannot interfere with block matching or value parsing.
        """
        return cls.COMMENT_RE.sub("", text)

    def parse_declarations(self, body: str) -> Dict[str, object]:
        """Parse and validate the declaration list inside a single style block.

        Each supported property is converted into the internal representation expected
        by the renderer: colors become RGB tuples, shorthand padding expands into four
        explicit sides, and width/alignment values are validated. Unsupported or empty
        declarations are ignored, while malformed supported values raise ``ValueError``.
        """
        declarations: Dict[str, object] = {}

        for decl in body.split(";"):
            decl = decl.strip()
            if not decl or ":" not in decl:
                continue

            prop, value = decl.split(":", 1)
            prop = prop.strip().lower()
            value = value.strip()

            if prop == "color":
                rgb = self.parse_color(value)
                if rgb is None:
                    raise ValueError(f"Invalid color value: {value}")
                declarations["color"] = rgb

            elif prop == "background-color":
                rgb = self.parse_color(value)
                if rgb is None:
                    raise ValueError(f"Invalid background-color value: {value}")
                declarations["background-color"] = rgb

            elif prop == "name-color":
                rgb = self.parse_color(value)
                if rgb is None:
                    raise ValueError(f"Invalid name-color value: {value}")
                declarations["name-color"] = rgb

            elif prop == "padding":
                padding = self.parse_non_negative_int(value, "padding")
                declarations["padding-top"] = padding
                declarations["padding-bottom"] = padding
                declarations["padding-left"] = padding
                declarations["padding-right"] = padding

            elif prop in {
                "padding-top",
                "padding-bottom",
                "padding-left",
                "padding-right",
            }:
                declarations[prop] = self.parse_non_negative_int(value, prop)

            elif prop == "max-width":
                declarations["max-width"] = self.parse_positive_int(value, prop)

            elif prop == "text-align":
                normalized_value = value.lower()
                if normalized_value not in {"left", "right", "center"}:
                    raise ValueError(f"Invalid text-align value: {value}")
                declarations["text-align"] = normalized_value

        return declarations

    @staticmethod
    def parse_color(value: str) -> Optional[Tuple[int, int, int]]:
        """Parse a color string into an ``(r, g, b)`` tuple.

        Accepted formats are named colors from ``NAMED_COLORS``, hexadecimal values in
        ``#rgb`` or ``#rrggbb`` form, and ``rgb(r, g, b)`` syntax. Invalid values return
        ``None`` so the caller can decide how to report the error.
        """
        value = value.strip().lower()

        if value in NAMED_COLORS:
            return NAMED_COLORS[value]

        if value.startswith("#"):
            hex_value = value[1:]
            if len(hex_value) == 3:
                hex_value = "".join(ch * 2 for ch in hex_value)
            if len(hex_value) == 6 and all(c in "0123456789abcdef" for c in hex_value):
                return tuple(int(hex_value[i:i + 2], 16) for i in (0, 2, 4))

        match = CSSParser.RGB_RE.fullmatch(value)
        if match:
            r, g, b = map(int, match.groups())
            if all(0 <= x <= 255 for x in (r, g, b)):
                return (r, g, b)

        return None

    @staticmethod
    def parse_non_negative_int(value: str, prop_name: str) -> int:
        """Parse an integer property value that must be zero or greater.

        A descriptive ``ValueError`` is raised when the text is not an integer or when
        it represents a negative value.
        """
        try:
            n = int(value)
        except ValueError as e:
            raise ValueError(f"Invalid {prop_name} value: {value}") from e

        if n < 0:
            raise ValueError(f"{prop_name} cannot be negative: {value}")

        return n

    @staticmethod
    def parse_positive_int(value: str, prop_name: str) -> int:
        """Parse an integer property value that must be strictly positive.

        This is used for declarations such as ``max-width`` where zero is not a useful
        value for rendering.
        """
        try:
            n = int(value)
        except ValueError as e:
            raise ValueError(f"Invalid {prop_name} value: {value}") from e

        if n <= 0:
            raise ValueError(f"{prop_name} must be greater than zero: {value}")

        return n
