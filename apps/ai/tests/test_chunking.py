"""The chunker. Determinism and the size ceiling are the two things that matter."""

from __future__ import annotations

import pytest

from triagebot_ai.chunking import (
    DEFAULT_MAX_CHARS,
    _split_sections,
    chunk_issue,
    chunk_markdown,
)

DOC = """\
Some preamble before any heading.

## Query Parameters

They are optional by default.

When you declare a default value, the parameter is not required.

## Response Models

You can declare the model used for the response.
"""


class TestEmptyInput:
    @pytest.mark.parametrize("text", ["", "   ", "\n\n\t\n"])
    def test_produces_no_chunks(self, text: str) -> None:
        assert chunk_markdown(text) == []


class TestSections:
    def test_splits_on_headings(self) -> None:
        chunks = chunk_markdown(DOC)

        assert len(chunks) == 3
        assert chunks[0].text.startswith("Some preamble")

    def test_every_chunk_carries_its_heading(self) -> None:
        chunks = chunk_markdown(DOC)

        assert chunks[1].text.startswith("## Query Parameters")
        assert chunks[2].text.startswith("## Response Models")

    def test_keeps_a_heading_that_has_no_body(self) -> None:
        chunks = chunk_markdown("# Tutorial\n\n## First Steps\n\nGo.\n")

        assert chunks[0].text == "# Tutorial"
        assert chunks[1].text.startswith("## First Steps")

    def test_loses_no_content(self) -> None:
        joined = "\n".join(chunk.text for chunk in chunk_markdown(DOC))

        for sentence in [
            "Some preamble before any heading.",
            "They are optional by default.",
            "When you declare a default value, the parameter is not required.",
            "You can declare the model used for the response.",
        ]:
            assert sentence in joined

    def test_indices_are_contiguous_from_zero(self) -> None:
        chunks = chunk_markdown(DOC)

        assert [chunk.index for chunk in chunks] == list(range(len(chunks)))


class TestFencedCode:
    """A `#` inside a code block is a comment, not a heading."""

    doc = """\
## Real Heading

Some prose.

```python
# Create an app
app = FastAPI()
```

More prose belonging to Real Heading.
"""

    def test_a_code_comment_does_not_start_a_section(self) -> None:
        sections = _split_sections(self.doc)

        assert [section.heading for section in sections] == ["## Real Heading"]

    def test_the_section_keeps_everything_after_the_code_block(self) -> None:
        (section,) = _split_sections(self.doc)

        assert "More prose belonging to Real Heading." in section.body

    def test_tilde_fences_count_too(self) -> None:
        doc = "## Heading\n\n~~~python\n# a comment\n~~~\n\nAfter.\n"

        assert [section.heading for section in _split_sections(doc)] == ["## Heading"]

    def test_an_indented_fence_counts(self) -> None:
        doc = "## Heading\n\n   ```py\n   # a comment\n   ```\n\nAfter.\n"

        assert [section.heading for section in _split_sections(doc)] == ["## Heading"]

    def test_a_longer_run_closes_the_fence(self) -> None:
        # CommonMark: the closing run may be longer than the opening one.
        doc = "## A\n\n```\n# not a heading\n````\n\n## B\n\nBody.\n"

        assert [section.heading for section in _split_sections(doc)] == ["## A", "## B"]

    def test_a_shorter_run_does_not_close_it(self) -> None:
        doc = "## A\n\n````\n# not a heading\n```\n# still not a heading\n````\n\n## B\n"

        assert [section.heading for section in _split_sections(doc)] == ["## A", "## B"]

    def test_a_fence_with_an_info_string_does_not_close_one(self) -> None:
        doc = "## A\n\n```python\n# inside\n```python\n# also inside\n```\n\n## B\n"

        assert [section.heading for section in _split_sections(doc)] == ["## A", "## B"]

    def test_headings_after_a_code_block_still_split(self) -> None:
        doc = "## A\n\n```\ncode\n```\n\n## B\n\nBody.\n"

        assert [section.heading for section in _split_sections(doc)] == ["## A", "## B"]

    def test_an_unclosed_fence_swallows_the_rest(self) -> None:
        # Correct, if unfortunate: in a document whose fence is never closed,
        # everything after it really is inside the block as far as any parser
        # can tell.
        doc = "## A\n\n```\n# looks like a heading\n\n## B\n"

        assert [section.heading for section in _split_sections(doc)] == ["## A"]


class TestSizeCeiling:
    long_doc = "## Heading\n\n" + "\n\n".join(f"Paragraph number {n}. " * 12 for n in range(40))

    def test_no_chunk_exceeds_the_budget(self) -> None:
        for chunk in chunk_markdown(self.long_doc):
            assert len(chunk.text) <= DEFAULT_MAX_CHARS

    def test_holds_for_a_small_budget_too(self) -> None:
        for chunk in chunk_markdown(self.long_doc, max_chars=300, overlap_chars=40):
            assert len(chunk.text) <= 300

    def test_splits_a_single_oversized_paragraph(self) -> None:
        paragraph = "word " * 1000
        chunks = chunk_markdown(paragraph)

        assert len(chunks) > 1
        for chunk in chunks:
            assert len(chunk.text) <= DEFAULT_MAX_CHARS

    def test_splits_an_unbroken_run_with_no_whitespace(self) -> None:
        # A long URL or a base64 blob: nowhere to break cleanly.
        chunks = chunk_markdown("x" * 3000)

        assert len(chunks) > 1
        for chunk in chunks:
            assert len(chunk.text) <= DEFAULT_MAX_CHARS

    def test_drops_a_heading_that_would_eat_the_budget(self) -> None:
        doc = f"## {'h' * 400}\n\nBody text here.\n"

        for chunk in chunk_markdown(doc, max_chars=300, overlap_chars=40):
            assert len(chunk.text) <= 300


class TestOverlap:
    def test_consecutive_windows_share_a_tail(self) -> None:
        doc = "\n\n".join(f"Sentence {n} with enough words to matter here." for n in range(60))
        chunks = chunk_markdown(doc, max_chars=400, overlap_chars=80)

        assert len(chunks) > 2
        # The start of the second window appears in the first.
        opening = chunks[1].text.split("\n\n")[0]
        assert opening in chunks[0].text

    def test_zero_overlap_is_respected(self) -> None:
        doc = "\n\n".join(f"Sentence {n} with enough words to matter here." for n in range(60))
        chunks = chunk_markdown(doc, max_chars=400, overlap_chars=0)

        opening = chunks[1].text.split("\n\n")[0]
        assert opening not in chunks[0].text


class TestDeterminism:
    def test_the_same_input_gives_byte_identical_chunks(self) -> None:
        # chunk_index is part of the unique key: drift here means a re-ingest
        # scatters duplicates instead of replacing rows.
        first = chunk_markdown(TestSizeCeiling.long_doc)
        second = chunk_markdown(TestSizeCeiling.long_doc)

        assert first == second

    def test_issues_are_deterministic_too(self) -> None:
        assert chunk_issue(1, "Title", "Body " * 500) == chunk_issue(1, "Title", "Body " * 500)


class TestIssues:
    def test_a_short_issue_is_one_chunk(self) -> None:
        chunks = chunk_issue(42, "Dependency override ignored", "It has no effect in tests.")

        assert len(chunks) == 1
        assert chunks[0].text == (
            "Issue #42: Dependency override ignored\n\nIt has no effect in tests."
        )

    def test_an_empty_body_still_yields_the_title(self) -> None:
        chunks = chunk_issue(42, "Dependency override ignored", "")

        assert len(chunks) == 1
        assert chunks[0].index == 0
        assert chunks[0].text == "Issue #42: Dependency override ignored"

    def test_every_chunk_repeats_the_title(self) -> None:
        chunks = chunk_issue(42, "Dependency override ignored", "Body sentence. " * 400)

        assert len(chunks) > 1
        for chunk in chunks:
            assert chunk.text.startswith("Issue #42: Dependency override ignored")

    def test_a_body_with_its_own_headings_keeps_the_title(self) -> None:
        body = "## Steps\n\nRun the app.\n\n## Expected\n\nIt works.\n"
        chunks = chunk_issue(7, "Crash on startup", body)

        for chunk in chunks:
            assert chunk.text.startswith("Issue #7: Crash on startup")
