"""The corpus reader, against a mocked GitHub."""

from __future__ import annotations

import logging
from collections.abc import Callable

import httpx
import pytest

from triagebot_ai.github import GitHubReader, RateLimited, RepoRef

REPO = RepoRef("fastapi", "fastapi")

Handler = Callable[[httpx.Request], httpx.Response]


def reader_for(handler: Handler) -> GitHubReader:
    return GitHubReader(httpx.Client(transport=httpx.MockTransport(handler)))


class TestRepoRef:
    def test_parses_owner_and_name(self) -> None:
        assert RepoRef.parse("fastapi/fastapi") == RepoRef("fastapi", "fastapi")

    @pytest.mark.parametrize("slug", ["fastapi", "", "/fastapi", "a/b/c", "fastapi/"])
    def test_rejects_anything_else(self, slug: str) -> None:
        with pytest.raises(ValueError):
            RepoRef.parse(slug)

    def test_renders_back_to_a_slug(self) -> None:
        assert str(REPO) == "fastapi/fastapi"


class TestDefaultBranch:
    def test_is_asked_for_rather_than_assumed(self) -> None:
        # fastapi/fastapi is on master. Hardcoding "main" would 404 the tree.
        reader = reader_for(lambda _: httpx.Response(200, json={"default_branch": "master"}))

        assert reader.default_branch(REPO) == "master"


class TestListPaths:
    tree = {
        "truncated": False,
        "tree": [
            {"path": "docs/en/docs/index.md", "type": "blob"},
            {"path": "docs/en/docs/tutorial/first-steps.md", "type": "blob"},
            {"path": "docs/en/docs/img/logo.png", "type": "blob"},
            {"path": "docs/en/docs/tutorial", "type": "tree"},
            {"path": "docs/es/docs/index.md", "type": "blob"},
            {"path": "README.md", "type": "blob"},
        ],
    }

    def test_filters_by_prefix_suffix_and_type(self) -> None:
        reader = reader_for(lambda _: httpx.Response(200, json=self.tree))

        paths = reader.list_paths(REPO, "master", prefix="docs/en/docs/", suffix=".md")

        assert paths == [
            "docs/en/docs/index.md",
            "docs/en/docs/tutorial/first-steps.md",
        ]

    def test_asks_for_the_whole_tree_in_one_request(self) -> None:
        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            return httpx.Response(200, json=self.tree)

        reader_for(handler).list_paths(REPO, "master")

        assert len(seen) == 1
        assert seen[0].params["recursive"] == "1"

    def test_warns_when_github_truncates_the_tree(self, caplog: pytest.LogCaptureFixture) -> None:
        truncated = {**self.tree, "truncated": True}
        reader = reader_for(lambda _: httpx.Response(200, json=truncated))

        with caplog.at_level(logging.WARNING):
            reader.list_paths(REPO, "master")

        assert "truncated" in caplog.text


class TestFetchDocument:
    def test_reads_contents_from_the_raw_host(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, text="# First steps\n")

        document = reader_for(handler).fetch_document(REPO, "master", "docs/en/docs/index.md")

        assert document.text == "# First steps\n"
        assert document.path == "docs/en/docs/index.md"
        # Not api.github.com: raw contents are off the hourly budget.
        assert seen == [
            "https://raw.githubusercontent.com/fastapi/fastapi/master/docs/en/docs/index.md"
        ]


def issue_json(number: int, **overrides: object) -> dict[str, object]:
    return {
        "number": number,
        "node_id": f"I_node{number}",
        "title": f"Issue {number}",
        "body": "body text",
        "labels": [{"name": "question"}],
        "user": {"login": "octocat"},
        "state": "closed",
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-12-01T00:00:00Z",
        **overrides,
    }


def search_page(items: list[dict[str, object]], *, incomplete: bool = False) -> dict[str, object]:
    """The search endpoint answers with an envelope, not a bare array."""
    return {"total_count": len(items), "incomplete_results": incomplete, "items": items}


class TestListIssues:
    def test_drops_pull_requests(self) -> None:
        # The issues endpoint returns PRs too; GitHub models them as issues.
        payload = [
            issue_json(1),
            issue_json(2, pull_request={"url": "https://api.github.com/..."}),
            issue_json(3),
        ]
        reader = reader_for(lambda _: httpx.Response(200, json=search_page(payload)))

        issues = reader.list_issues(REPO, limit=10)

        assert [issue.number for issue in issues] == [1, 3]

    def test_asks_search_for_issues_only(self) -> None:
        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            return httpx.Response(200, json=search_page([issue_json(1)]))

        reader_for(handler).list_issues(REPO, limit=10)

        # `is:issue` is the whole reason this uses search rather than the
        # repository issues endpoint, which cannot exclude pull requests.
        assert seen[0].path == "/search/issues"
        assert seen[0].params["q"] == "repo:fastapi/fastapi is:issue"

    def test_does_not_restrict_state_by_default(self) -> None:
        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            return httpx.Response(200, json=search_page([issue_json(1)]))

        reader_for(handler).list_issues(REPO, limit=10)

        # Duplicates are nearly always closed, so searching open issues alone
        # would make duplicate detection useless.
        query = str(seen[0].params["q"])
        assert "is:open" not in query
        assert "is:closed" not in query

    def test_narrows_state_when_asked(self) -> None:
        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            return httpx.Response(200, json=search_page([issue_json(1)]))

        reader_for(handler).list_issues(REPO, limit=10, state="closed")

        assert "is:closed" in str(seen[0].params["q"])

    def test_stops_at_githubs_result_ceiling(self) -> None:
        """The bug this replaced: an unhandled 422 killed an ingest at page 11.

        GitHub refuses any page past the thousandth result, so asking for more
        than that has to end in a warning rather than an exception.
        """
        pages: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            page = int(request.url.params["page"])
            pages.append(page)
            start = (page - 1) * 100
            return httpx.Response(
                200, json=search_page([issue_json(start + i) for i in range(100)])
            )

        issues = reader_for(handler).list_issues(REPO, limit=5000)

        assert len(issues) == 1000
        assert pages == list(range(1, 11))

    def test_warns_when_search_results_are_incomplete(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        reader = reader_for(
            lambda _: httpx.Response(200, json=search_page([issue_json(1)], incomplete=True))
        )

        with caplog.at_level(logging.WARNING):
            reader.list_issues(REPO, limit=1)

        assert "incomplete" in caplog.text

    def test_pages_until_the_limit_is_reached(self) -> None:
        pages: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            page = int(request.url.params["page"])
            pages.append(page)
            start = (page - 1) * 100
            return httpx.Response(
                200, json=search_page([issue_json(start + i) for i in range(100)])
            )

        issues = reader_for(handler).list_issues(REPO, limit=150)

        assert len(issues) == 150
        assert pages == [1, 2]

    def test_stops_on_a_short_page(self) -> None:
        pages: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            pages.append(int(request.url.params["page"]))
            return httpx.Response(200, json=search_page([issue_json(1), issue_json(2)]))

        issues = reader_for(handler).list_issues(REPO, limit=500)

        assert len(issues) == 2
        assert pages == [1]

    def test_maps_a_null_body_to_empty_text(self) -> None:
        reader = reader_for(
            lambda _: httpx.Response(200, json=search_page([issue_json(1, body=None)]))
        )

        assert reader.list_issues(REPO, limit=1)[0].body == ""

    def test_reads_the_author_from_the_user_object(self) -> None:
        reader = reader_for(lambda _: httpx.Response(200, json=search_page([issue_json(1)])))

        assert reader.list_issues(REPO, limit=1)[0].author == "octocat"

    def test_has_no_author_when_github_reports_none(self) -> None:
        # A deleted account comes back as a null user. The webhook path stores
        # null for the same case, and the column is nullable to allow it.
        reader = reader_for(
            lambda _: httpx.Response(200, json=search_page([issue_json(1, user=None)]))
        )

        assert reader.list_issues(REPO, limit=1)[0].author is None

    def test_keeps_labels_as_names(self) -> None:
        payload = search_page([issue_json(1, labels=[{"name": "bug"}, {"name": "duplicate"}])])
        reader = reader_for(lambda _: httpx.Response(200, json=payload))

        assert reader.list_issues(REPO, limit=1)[0].labels == ("bug", "duplicate")


class TestRateLimiting:
    def test_distinguishes_the_search_budget(self) -> None:
        # Search is metered per minute, core per hour, so the advice differs.
        reader = reader_for(
            lambda _: httpx.Response(
                403,
                headers={"x-ratelimit-remaining": "0", "x-ratelimit-resource": "search"},
                json={"message": "rate limited"},
            )
        )

        with pytest.raises(RateLimited, match="minute"):
            reader.list_issues(REPO, limit=1)

    def test_says_what_to_do_when_the_budget_is_spent(self) -> None:
        reader = reader_for(
            lambda _: httpx.Response(
                403, json={"message": "rate limit"}, headers={"x-ratelimit-remaining": "0"}
            )
        )

        with pytest.raises(RateLimited, match="GITHUB_TOKEN"):
            reader.default_branch(REPO)

    def test_a_plain_403_is_not_mistaken_for_a_rate_limit(self) -> None:
        reader = reader_for(lambda _: httpx.Response(403, json={"message": "forbidden"}))

        with pytest.raises(httpx.HTTPStatusError):
            reader.default_branch(REPO)
