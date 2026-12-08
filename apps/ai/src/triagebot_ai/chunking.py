"""Splitting documents and issues into embeddable chunks.

Two constraints shape this.

Determinism. `chunk_index` is part of the unique key on `chunks`, so
re-ingesting an unchanged document has to produce exactly the same chunks in
exactly the same order. If it did not, the upsert would scatter duplicates
instead of replacing rows.

Size. bge-small truncates at 512 tokens and says nothing about having done
it, so an oversized chunk silently loses its tail. The budget here is counted
in characters rather than tokens, which keeps chunking independent of the
model and so testable without downloading one: 900 characters is roughly 225
tokens of prose, and still only about 360 of the token-dense code that fills
the FastAPI documentation.

Each chunk carries its section heading. A window that reads "they are
optional by default" embeds very differently depending on whether the heading
above it said "Query Parameters" or "Response Models", and retrieval has only
the chunk to go on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_MAX_CHARS = 900
DEFAULT_OVERLAP_CHARS = 120

# The smallest window we will shrink to when a heading is unusually long.
MIN_BODY_CHARS = 200

# A heading, matched one line at a time rather than with re.MULTILINE over the
# whole document. The document-wide version could not tell a heading from a
# `# comment` on the first line of a fenced Python block, and the FastAPI docs
# are full of those: it split the section there, truncated the real body, and
# then prefixed every window of the rest with a code comment as if it were the
# heading that gave them context.
_HEADING_LINE = re.compile(r"^#{1,6}[ \t]+\S")

# An opening or closing code fence: up to three spaces of indent, then at least
# three backticks or tildes, then an optional info string.
_FENCE_LINE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*(\S*)")


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str


@dataclass(frozen=True)
class _Section:
    heading: str
    body: str


def _split_sections(text: str) -> list[_Section]:
    """Splits on headings, ignoring anything inside a fenced code block.

    CommonMark closes a fence with the same character, at least as long as the
    opening run, and no info string. Tracking that is the whole reason this
    walks lines instead of running one regex over the document.
    """
    sections: list[_Section] = []
    heading = ""
    body: list[str] = []
    fence_char = ""
    fence_length = 0

    def flush() -> None:
        joined = "\n".join(body).strip()

        if heading or joined:
            sections.append(_Section(heading, joined))

    for line in text.split("\n"):
        fence = _FENCE_LINE.match(line)

        if fence:
            marker, info = fence.group(1), fence.group(2)

            if not fence_char:
                fence_char, fence_length = marker[0], len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_length and not info:
                fence_char, fence_length = "", 0

            body.append(line)
            continue

        if not fence_char and _HEADING_LINE.match(line):
            flush()
            heading = line.strip()
            body = []
            continue

        body.append(line)

    flush()

    return sections


def _hard_split(text: str, max_chars: int) -> list[str]:
    """Breaks a single oversized paragraph at whitespace near the budget."""
    pieces: list[str] = []
    remaining = text

    while len(remaining) > max_chars:
        cut = remaining.rfind(" ", 0, max_chars + 1)

        # No whitespace to break on — a long URL, or a base64 blob. Cut it
        # anyway; a chunk over budget would be truncated by the model instead.
        if cut <= 0:
            cut = max_chars

        pieces.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()

    if remaining:
        pieces.append(remaining)

    return pieces


def _tail(text: str, overlap_chars: int) -> str:
    """The trailing slice carried into the next window, cut at a word boundary."""
    if overlap_chars <= 0 or len(text) <= overlap_chars:
        return ""

    tail = text[-overlap_chars:]
    space = tail.find(" ")

    return tail[space + 1 :].strip() if space != -1 else tail.strip()


def _blocks(body: str) -> list[str]:
    """Paragraphs, with each fenced code block kept whole.

    Splitting on blank lines alone would cut a code block in half whenever it
    contains one, and the halves land in different chunks with the fence
    unclosed. Retrieval then returns something that reads as broken code.
    """
    blocks: list[str] = []
    current: list[str] = []
    fence_char = ""
    fence_length = 0

    def flush() -> None:
        text = "\n".join(current).strip()

        if text:
            blocks.append(text)

    for line in body.split("\n"):
        fence = _FENCE_LINE.match(line)

        if fence:
            marker, info = fence.group(1), fence.group(2)

            if not fence_char:
                flush()
                current = [line]
                fence_char, fence_length = marker[0], len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_length and not info:
                current.append(line)
                flush()
                current = []
                fence_char, fence_length = "", 0
            else:
                current.append(line)

            continue

        if not fence_char and not line.strip():
            flush()
            current = []
            continue

        current.append(line)

    flush()

    return blocks


def _windows(body: str, max_chars: int, overlap_chars: int) -> list[str]:
    pieces: list[str] = []

    for block in _blocks(body):
        if len(block) > max_chars:
            # A code block larger than the whole budget has to be cut
            # somewhere; nothing else fits.
            pieces.extend(_hard_split(block, max_chars))
        else:
            pieces.append(block)

    windows: list[str] = []
    current = ""

    for piece in pieces:
        candidate = f"{current}\n\n{piece}" if current else piece

        if len(candidate) <= max_chars or not current:
            current = candidate
            continue

        windows.append(current)
        tail = _tail(current, overlap_chars)
        carried = f"{tail}\n\n{piece}" if tail else piece

        # Only carry the overlap if it still fits; a window must stay in budget.
        current = carried if len(carried) <= max_chars else piece

    if current:
        windows.append(current)

    return windows


def _prefixed(heading: str, body: str, max_chars: int, overlap_chars: int) -> list[str]:
    prefix = f"{heading}\n\n" if heading else ""

    # An unusually long heading would eat the whole budget. Dropping it keeps
    # the size invariant, which matters more than the context it adds.
    if len(prefix) > max_chars - MIN_BODY_CHARS:
        prefix = ""

    budget = max_chars - len(prefix)

    return [f"{prefix}{window}" for window in _windows(body, budget, overlap_chars)]


def chunk_markdown(
    text: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> list[Chunk]:
    """Splits a markdown document on its headings, then into overlapping windows."""
    texts: list[str] = []

    for section in _split_sections(text):
        if section.body:
            texts.extend(_prefixed(section.heading, section.body, max_chars, overlap_chars))
        elif section.heading:
            # A heading with nothing under it — a parent of sub-headings.
            # Worth keeping: it names what follows.
            texts.append(section.heading)

    return [Chunk(index=index, text=value) for index, value in enumerate(texts)]


def chunk_issue(
    number: int,
    title: str,
    body: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> list[Chunk]:
    """Splits an issue, repeating its title on every chunk.

    The title is the strongest signal an issue has, and duplicate detection
    leans on it. A later chunk that carried only body text would be close to
    useless for matching one issue against another.
    """
    header = f"Issue #{number}: {title}".strip()
    stripped = body.strip()

    if not stripped:
        return [Chunk(index=0, text=header)]

    texts = _prefixed(header, stripped, max_chars, overlap_chars)

    return [Chunk(index=index, text=value) for index, value in enumerate(texts)]
