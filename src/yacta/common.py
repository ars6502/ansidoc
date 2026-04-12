from __future__ import annotations
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from hyphen import Hyphenator
from .ansi_builder import *
from .css_parser import *
from .command_block_processor import *

WORD_RE = re.compile(
    r"^(?P<lead>[^\w']*)(?P<core>[\w'-]+)(?P<trail>[^\w']*)$",
    re.UNICODE,
)

STYLE_TOKEN_RE = re.compile(
    r"^\*\*(?P<style>[A-Za-z][A-Za-z0-9_+]*):(?P<text>.+)\*\*$",
    re.DOTALL,
)


StyleMap = Dict[str, Dict[str, object]]

COLUMN_BLOCK_START = "<<<"
COLUMN_BLOCK_SEPARATOR = "==="
COLUMN_GAP = "  "



@dataclass(frozen=True)
class ParsedColumnBlock:
    """Represent one parsed two-column block from the content file.

    ``left_lines`` and ``right_lines`` each contain the raw source lines that belong
    to that side of the block, including any selector markup. The two lists are later
    rendered independently and then combined side by side.
    """
    left_lines: List[str]
    right_lines: List[str]







@dataclass
class Token:
    """A token of visible text plus any inline style tags applied to it.

    The renderer tokenizes input on whitespace. Each token retains its literal text
    and a list of style names such as ``BOLD`` or ``RED`` that are later translated
    into ANSI escape codes during rendering.
    """
    text: str
    styles: List[str] = field(default_factory=list)


@dataclass
class Line:
    """One wrapped output line produced by ``build_lines``.

    ``parts`` contains the token sequence assigned to the line. ``length`` stores
    the visible width of that line before additional justification padding is
    applied.
    """
    parts: List[Token]
    length: int




ansi = ANSIBuilder()


def build_hyphenator(language: str) -> Hyphenator:
    """Construct the hyphenator used for paragraph wrapping in ``language``.

    The renderer uses the concrete ``Hyphenator`` class directly because there is
    only one supported hyphenation implementation.
    """
    return Hyphenator(language)





def parse_style_token(raw: str) -> Token:
    """Parse an inline ``**STYLE:text**`` token into a ``Token`` object.

    If the token does not match the inline-style syntax, or if it references an
    unknown style name, the original text is preserved unchanged.
    """
    match = STYLE_TOKEN_RE.match(raw)
    if not match:
        return Token(raw)

    styles = [style.upper() for style in match.group("style").split("+")]
    if not all(style in ansi.STYLE_CODES for style in styles):
        return Token(raw)

    return Token(match.group("text"), styles)


def tokenize_text(text: str) -> List[Token]:
    """Split plain text into whitespace-delimited ``Token`` objects.

    Each raw token is passed through ``parse_style_token`` so inline style markup is
    recognized during tokenization rather than later in the rendering pipeline.
    """
    return [parse_style_token(raw) for raw in re.findall(r"\S+", text)]


def visible_plain_line(parts: List[Token]) -> str:
    """Join token texts with single spaces to produce the plain visible line.

    This helper mirrors how rendered lines are assembled, but without ANSI styling,
    so callers can use it for width calculations and alignment decisions.
    """
    return " ".join(part.text for part in parts)


def justify_visible_line(parts: List[Token], width: int) -> str:
    """Justify a plain-text token sequence to ``width`` visible columns.

    The algorithm matches ``ANSIBuilder.justify_rendered_line`` but works entirely
    on visible text, which makes it useful for alignment calculations and tests.
    """
    if not parts:
        return " " * width
    if len(parts) == 1:
        return parts[0].text

    total_chars = sum(len(part.text) for part in parts)
    gaps = len(parts) - 1
    total_spaces = width - total_chars
    base, extra = divmod(total_spaces, gaps)

    output: List[str] = []
    for index, part in enumerate(parts[:-1]):
        output.append(part.text)
        output.append(" " * (base + (1 if index < extra else 0)))
    output.append(parts[-1].text)
    return "".join(output)


def split_token_parts(token: Token) -> Tuple[str, str, str]:
    """Split a token into leading punctuation, word core, and trailing punctuation.

    Hyphenation should only be attempted on the word core. Surrounding punctuation
    is preserved and later reattached to the appropriate split piece.
    """
    match = WORD_RE.match(token.text)
    if not match:
        return "", "", token.text
    return match.group("lead"), match.group("core"), match.group("trail")


def try_hyphenate(
    token: Token,
    hyphenator: Hyphenator,
    available: int,
) -> Optional[Tuple[Token, Token]]:
    """Attempt to split one token so its prefix fits in the remaining line width.

    The function removes surrounding punctuation, delegates the actual split choice
    to the hyphenator, and then reconstructs two new ``Token`` objects that keep
    the original inline styles.
    """
    if available <= 1:
        return None

    lead, core, trail = split_token_parts(token)
    if not core:
        return None

    usable = available - len(lead)
    if usable <= 1:
        return None

    wrapped = hyphenator.wrap(core, usable)
    if not wrapped:
        return None

    prefix, suffix = wrapped
    return (
        Token(lead + prefix, token.styles[:]),
        Token(suffix + trail, token.styles[:]),
    )


def build_lines(
    tokens: List[Token],
    width: int,
    hyphenator: Optional[Hyphenator] = None,
    hard_split_suffix: str = "",
) -> List[Line]:
    """Wrap tokens into lines of at most ``width`` visible columns.

    The function greedily fills each line, optionally hyphenating the next token
    when it does not fit. If a single token is too wide for an empty line and
    hyphenation is unavailable or unsuccessful, the token is hard-split using
    ``hard_split_suffix``.
    """
    queue = tokens[:]
    lines: List[Line] = []

    while queue:
        parts: List[Token] = []
        current_len = 0

        while queue:
            token = queue[0]
            token_len = len(token.text)
            tentative = token_len if not parts else current_len + 1 + token_len

            if tentative <= width:
                parts.append(queue.pop(0))
                current_len = tentative
                continue

            available = width - current_len if not parts else width - current_len - 1

            if hyphenator is not None:
                split = try_hyphenate(token, hyphenator, available)
                if split:
                    prefix, remainder = split
                    if not parts:
                        current_len = len(prefix.text)
                    else:
                        current_len += 1 + len(prefix.text)
                    parts.append(prefix)
                    queue[0] = remainder
                    break

            if not parts:
                cut = max(1, width - len(hard_split_suffix))
                parts.append(Token(token.text[:cut] + hard_split_suffix, token.styles[:]))
                queue[0] = Token(token.text[cut:], token.styles[:])
                current_len = len(parts[0].text)
                break

            break

        lines.append(Line(parts, current_len))

    return lines


def format_wrapped_lines(
    text: str,
    width: Optional[int],
    block_prefix: str,
) -> Tuple[List[str], List[str]]:
    """Wrap text without paragraph justification and return rendered and visible forms.

    The function is used for headers and for narrow fallback cases. It returns two
    parallel lists: one containing ANSI-rendered lines and one containing the plain
    visible equivalents used for alignment and padding calculations.
    """
    if not text:
        return ([""], [""])

    tokens = tokenize_text(text)
    if not tokens:
        return ([""], [""])

    if width is None:
        visible = visible_plain_line(tokens)
        rendered = ansi.render_plain_line(tokens, block_prefix)
        return ([rendered], [visible])

    raw_lines = build_lines(tokens, width, hyphenator=None, hard_split_suffix="")
    rendered_lines = [ansi.render_plain_line(line.parts, block_prefix) for line in raw_lines]
    visible_lines = [visible_plain_line(line.parts) for line in raw_lines]
    return (rendered_lines or [""], visible_lines or [""])


def align_visible_line(text: str, width: Optional[int], alignment: str) -> str:
    """Align plain visible text within ``width`` using the requested alignment mode."""
    if width is None:
        return text

    visible = len(text)
    if visible >= width:
        return text

    if alignment == "right":
        return (" " * (width - visible)) + text
    if alignment == "center":
        left = (width - visible) // 2
        right = width - visible - left
        return (" " * left) + text + (" " * right)
    return text + (" " * (width - visible))


def align_block_lines(
    rendered_lines: List[str],
    visible_lines: List[str],
    width: Optional[int],
    alignment: str,
) -> Tuple[List[str], List[str]]:
    """Align rendered and visible line lists in parallel.

    Keeping both lists aligned ensures later padding calculations use the same line
    layout that is ultimately printed to the terminal.
    """
    if alignment not in {"left", "right", "center"}:
        alignment = "left"

    if width is None:
        return (rendered_lines, visible_lines)

    aligned_visible = [align_visible_line(line, width, alignment) for line in visible_lines]
    aligned_rendered = [
        ansi.align_rendered_line(rendered, visible, width, alignment)
        for rendered, visible in zip(rendered_lines, visible_lines)
    ]
    return (aligned_rendered, aligned_visible)


def format_paragraph_lines(
    language: str,
    text: str,
    width: Optional[int],
    block_prefix: str,
) -> Tuple[List[str], List[str]]:
    """Wrap paragraph text with hyphenation and full justification.

    All non-final lines are justified to the target width. The final line is left
    as-is, matching standard paragraph layout. The function returns both rendered
    and visible line representations for downstream block rendering.
    """
    if not text:
        return ([""], [""])

    if width is None:
        return format_wrapped_lines(text, None, block_prefix)

    if width < 2:
        return format_wrapped_lines(text, width, block_prefix)

    hyphenator = build_hyphenator(language)
    tokens = tokenize_text(text)
    if not tokens:
        return ([""], [""])

    raw_lines = build_lines(tokens, width, hyphenator=hyphenator, hard_split_suffix="-")
    rendered_lines: List[str] = []
    visible_lines: List[str] = []

    for index, line in enumerate(raw_lines):
        is_last = index == len(raw_lines) - 1
        if is_last:
            rendered_lines.append(ansi.render_plain_line(line.parts, block_prefix))
            visible_lines.append(visible_plain_line(line.parts))
        else:
            rendered_lines.append(ansi.justify_rendered_line(line.parts, width, block_prefix))
            visible_lines.append(justify_visible_line(line.parts, width))

    return (rendered_lines or [""], visible_lines or [""])


def render_description_block(text: str, style: Dict[str, object], language: str) -> str:
    """Render a description-list style block.

    The first word becomes the item name and is styled separately from the body.
    Continuation lines are indented so that wrapped description text aligns beneath
    the start of the body rather than beneath the leading bullet and name.
    """
    width = get_wrap_width(style)
    block_prefix = ansi.block_prefix(style)

    name, separator, body = text.strip().partition(" ")

    if not name:
        return ansi.render_single_block("", style)

    rendered_name = ansi.render_description_name(name, style, block_prefix)

    if not separator:
        visible_line = f"- {name}"
        rendered_line = f"- {rendered_name}"
        return ansi.render_lines_block([rendered_line], style, visible_lines=[visible_line])

    first_prefix_visible = f"- {name} "
    first_prefix_rendered = f"- {rendered_name} "
    continuation_prefix = " " * len(first_prefix_visible)

    if width is None or width <= len(first_prefix_visible):
        body_rendered, body_visible = format_wrapped_lines(body, None, block_prefix)
        visible_line = first_prefix_visible + body_visible[0]
        rendered_line = first_prefix_rendered + body_rendered[0]
        return ansi.render_lines_block([rendered_line], style, visible_lines=[visible_line])

    body_width = width - len(first_prefix_visible)
    body_rendered, body_visible = format_paragraph_lines(
        language,
        body,
        body_width,
        block_prefix,
    )

    visible_lines = [first_prefix_visible + body_visible[0]]
    rendered_lines = [first_prefix_rendered + body_rendered[0]]

    for rendered, visible in zip(body_rendered[1:], body_visible[1:]):
        visible_lines.append(continuation_prefix + visible)
        rendered_lines.append(continuation_prefix + rendered)

    return ansi.render_lines_block(rendered_lines, style, visible_lines=visible_lines)


def render_with_wrapping(
    selector: str,
    text: str,
    styles: Dict[str, Dict[str, object]],
    language: str,
) -> str:
    """Render one logical content line according to its selector and resolved style.

    Headers use simple wrapping plus optional alignment, description selectors use
    name/body formatting, and all other selectors are rendered as justified
    paragraphs.
    """
    base_style = styles.get(selector, {})
    block_prefix = ansi.block_prefix(base_style)

    if SelectorParser.is_description_selector(selector):
        return render_description_block(text, base_style, language)

    width = get_wrap_width(base_style)
    if selector in SelectorParser.HEADER_SELECTORS:
        rendered_lines, visible_lines = format_wrapped_lines(text, width, block_prefix)
        alignment = str(base_style.get("text-align", "left"))
        rendered_lines, visible_lines = align_block_lines(
            rendered_lines,
            visible_lines,
            width,
            alignment,
        )
    else:
        rendered_lines, visible_lines = format_paragraph_lines(language, text, width, block_prefix)

    if not rendered_lines:
        return ansi.render_single_block("", base_style)

    return ansi.render_lines_block(rendered_lines, base_style, visible_lines=visible_lines)


def render_content_line(
    raw_line: str,
    styles: Dict[str, Dict[str, object]],
    language: str,
) -> List[str]:
    """Render one raw input line into one or more physical terminal lines.

    Selector-prefixed lines are passed through the normal wrapping pipeline and may
    expand into multiple terminal lines because of padding or text wrapping. Blank
    lines and plain unmarked text lines are returned as-is.
    """
    parsed = SelectorParser.parse_content_line(raw_line)
    selector = parsed.selector
    text = parsed.text

    if selector is None and text == "":
        return [""]

    if selector is None:
        return [text]

    return render_with_wrapping(selector, text, styles, language).split("\n")


def render_content_lines(
    raw_lines: List[str],
    styles: Dict[str, Dict[str, object]],
    language: str,
) -> List[str]:
    """Render a sequence of raw content lines into physical terminal lines.

    The output is flattened so callers such as the two-column renderer can combine
    already-rendered lines without needing to know whether an original source line
    wrapped or added block padding.
    """
    rendered_lines: List[str] = []
    for raw_line in raw_lines:
        rendered_lines.extend(render_content_line(raw_line, styles, language))
    return rendered_lines


def parse_column_block(raw_lines: List[str], start_index: int) -> Tuple[ParsedColumnBlock, int]:
    """Parse a ``<<< ... === ... <<<`` two-column block starting at ``start_index``.

    The opening ``<<<`` line is not included in either column. All lines up to the
    first ``===`` marker belong to the left column. All following lines up to the
    closing ``<<<`` marker belong to the right column. A ``ValueError`` is raised if
    the separator or closing marker is missing.
    """
    left_lines: List[str] = []
    right_lines: List[str] = []
    current_side = left_lines
    saw_separator = False
    index = start_index + 1

    while index < len(raw_lines):
        raw_line = raw_lines[index]
        if SelectorParser.is_column_marker(raw_line, COLUMN_BLOCK_SEPARATOR):
            if saw_separator:
                raise ValueError("Invalid two-column block: multiple '===' separators")
            saw_separator = True
            current_side = right_lines
            index += 1
            continue

        if SelectorParser.is_column_marker(raw_line, COLUMN_BLOCK_START):
            if not saw_separator:
                raise ValueError("Invalid two-column block: missing '===' separator before closing '<<<'")
            return ParsedColumnBlock(left_lines, right_lines), index + 1

        current_side.append(raw_line)
        index += 1

    raise ValueError("Invalid two-column block: missing closing '<<<'")


def render_two_column_block(
    block: ParsedColumnBlock,
    styles: Dict[str, Dict[str, object]],
    language: str,
) -> List[str]:
    """Render a parsed two-column block into aligned terminal lines.

    Each source column is rendered independently using the normal line renderer so
    selectors, wrapping, padding, and ANSI styling remain unchanged. The two rendered
    columns are then padded to their own maximum visible widths and joined side by
    side with a fixed gap. If one column is shorter, blank space is inserted for the
    missing rows so both columns occupy a stable rectangular area.
    """
    left_rendered = render_content_lines(block.left_lines, styles, language)
    right_rendered = render_content_lines(block.right_lines, styles, language)

    left_width = max((ansi.visible_len(line) for line in left_rendered), default=0)
    right_width = max((ansi.visible_len(line) for line in right_rendered), default=0)
    left_blank = " " * left_width
    right_blank = " " * right_width
    height = max(len(left_rendered), len(right_rendered))

    combined: List[str] = []
    for index in range(height):
        if index < len(left_rendered):
            left_line = ansi.pad_rendered_line(left_rendered[index], left_width)
        else:
            left_line = left_blank

        if index < len(right_rendered):
            right_line = ansi.pad_rendered_line(right_rendered[index], right_width)
        else:
            right_line = right_blank

        combined.append(f"{left_line}{COLUMN_GAP}{right_line}")

    return combined


def render_file(stylesheet_path: str, text_path: str, language: str) -> None:
    """Render an entire marked-up text file to standard output.

    Before normal line parsing begins, the function expands any ``{{{ command`` ...
    ``}}}`` blocks by piping their multiline body to the declared command and
    reinserting the command's standard output into the source stream. After that
    preprocessing pass, the parser also recognizes the structural pattern ``<<<``
    followed by left-column lines, then ``===``, then right-column lines, and finally
    a closing ``<<<``. Such blocks are rendered as two aligned columns instead of as
    sequential sections.
    """
    styles = CSSParser().parse_file(stylesheet_path)

    with open(text_path, "r", encoding="utf-8") as f:
        raw_lines = CommandBlockProcessor.expand_blocks(f.readlines())

    index = 0
    while index < len(raw_lines):
        raw_line = raw_lines[index]

        if SelectorParser.is_column_marker(raw_line, COLUMN_BLOCK_START):
            block, index = parse_column_block(raw_lines, index)
            for line in render_two_column_block(block, styles, language):
                print(line)
            continue

        for line in render_content_line(raw_line, styles, language):
            print(line)
        index += 1
