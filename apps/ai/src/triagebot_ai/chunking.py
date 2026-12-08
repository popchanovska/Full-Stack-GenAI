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

_HEADING = re.compile(r"^#{1,6}[ \t]+\S.*$", re.MULTILINE)
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str


@dataclass(frozen=True)
class _Section:
    heading: str
    body: str


def _split_sections(text: str) -> list[_Section]:
    matches = list(_HEADING.finditer(text))

    if not matches:
        stripped = text.strip()
        return [_Section("", stripped)] if stripped else []

    sections: list[_Section] = []
    preamble = text[: matches[0].start()].strip()

    if preamble:
        sections.append(_Section("", preamble))

    for position, match in enumerate(matches):
        end = matches[position + 1].start() if position + 1 < len(matches) else len(text)
        sections.append(_Section(match.group(0).strip(), text[match.end() : end].strip()))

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


def _windows(body: str, max_chars: int, overlap_chars: int) -> list[str]:
    paragraphs = [piece.strip() for piece in _PARAGRAPH_BREAK.split(body) if piece.strip()]

    pieces: list[str] = []
    for paragraph in paragraphs:
        if len(paragraph) > max_chars:
            pieces.extend(_hard_split(paragraph, max_chars))
        else:
            pieces.append(paragraph)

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
