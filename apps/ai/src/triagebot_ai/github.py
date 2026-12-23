"""Read-only access to a public GitHub repository.

The AI service holds no GitHub write credentials by design: it proposes, and
the gateway writes. This client only ever issues GETs.

Rate limits are the thing to know, and there are two separate budgets.
Unauthenticated REST allows 60 requests an hour per IP; search allows 10 a
minute. Neither is the real constraint, because of where the requests go: one
call for the default branch, one for the whole file tree, one search call per
hundred issues, and file contents from raw.githubusercontent.com, which is a
CDN and off the budget entirely. A full ingest costs about five.
TRIAGEBOT_GITHUB_TOKEN raises the ceilings to 5000 an hour and 30 a minute.

Issues come from the search endpoint rather than /repos/{owner}/{repo}/issues,
which looks like the obvious choice and is a trap. That endpoint returns pull
requests mixed in with issues and offers no way to exclude them, and in
fastapi/fastapi roughly 96% of recent items are PRs. Worse, REST pagination
stops at 1000 items, so filtering client-side can never reach past about 40
real issues however long you are willing to wait. `is:issue` filters
server-side, which makes every returned item count.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

API_BASE = "https://api.github.com"
RAW_BASE = "https://raw.githubusercontent.com"

# GitHub rejects requests without a User-Agent. Generic on purpose: it
# identifies the tool and carries nothing about whoever is running it.
USER_AGENT = "triagebot-ingest"

# GitHub refuses any page past the thousandth result with a 422, on both the
# REST list endpoints and search. Checked rather than discovered: an
# unhandled 422 killed an ingest ten pages in.
RESULT_CAP = 1000

PER_PAGE = 100


class RateLimited(RuntimeError):
    """The hourly request budget is spent."""


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str

    @classmethod
    def parse(cls, slug: str) -> RepoRef:
        owner, _, name = slug.partition("/")

        if not owner or not name or "/" in name:
            raise ValueError(f"expected owner/name, got {slug!r}")

        return cls(owner=owner, name=name)

    def __str__(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass(frozen=True)
class Document:
    path: str
    text: str


@dataclass(frozen=True)
class Issue:
    number: int
    node_id: str
    title: str
    body: str
    # None where GitHub has no user to report: a deleted account comes back as
    # a null `user`, and the column is nullable for exactly that reason.
    author: str | None
    labels: tuple[str, ...]
    state: str
    created_at: str
    updated_at: str


def build_client(token: str | None = None, timeout: float = 30.0) -> httpx.Client:
    headers = {
        "accept": "application/vnd.github+json",
        "x-github-api-version": "2022-11-28",
        "user-agent": USER_AGENT,
    }

    if token:
        headers["authorization"] = f"Bearer {token}"

    return httpx.Client(headers=headers, timeout=timeout, follow_redirects=True)


def _to_issue(item: dict[str, Any]) -> Issue:
    labels = item.get("labels") or []

    return Issue(
        number=int(item["number"]),
        node_id=str(item.get("node_id") or ""),
        title=item.get("title") or "",
        # A body-less issue comes back as null, not "".
        body=item.get("body") or "",
        author=(item.get("user") or {}).get("login"),
        labels=tuple(label["name"] for label in labels if isinstance(label, dict)),
        state=item.get("state") or "open",
        created_at=item.get("created_at") or "",
        updated_at=item.get("updated_at") or "",
    )


class GitHubReader:
    """Reads docs and issues from one public repository."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def _get(self, url: str, **params: str | int) -> httpx.Response:
        response = self._client.get(url, params=params or None)

        if response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0":
            # Search and core are metered separately, and the advice differs:
            # one resets within the minute, the other within the hour.
            if response.headers.get("x-ratelimit-resource") == "search":
                raise RateLimited(
                    "GitHub's search budget is spent: 10 requests a minute "
                    "unauthenticated, 30 with a token. Wait a minute, or set "
                    "TRIAGEBOT_GITHUB_TOKEN in .env."
                )

            raise RateLimited(
                "GitHub's hourly request budget is spent. Set "
                "TRIAGEBOT_GITHUB_TOKEN in .env to raise it from 60 to 5000, "
                "or wait for the window to reset."
            )

        response.raise_for_status()

        return response

    def default_branch(self, repo: RepoRef) -> str:
        """Asked rather than assumed: fastapi/fastapi is on master, not main."""
        return str(self._get(f"{API_BASE}/repos/{repo}").json()["default_branch"])

    def list_paths(
        self, repo: RepoRef, ref: str, *, prefix: str = "", suffix: str = ""
    ) -> list[str]:
        """Every matching file path in one request, via the recursive tree API."""
        payload = self._get(f"{API_BASE}/repos/{repo}/git/trees/{ref}", recursive="1").json()

        if payload.get("truncated"):
            # GitHub caps the tree response. Worth knowing about rather than
            # silently ingesting a partial corpus.
            logger.warning("git tree for %s was truncated by GitHub; some paths are missing", repo)

        return sorted(
            str(item["path"])
            for item in payload.get("tree", [])
            if item.get("type") == "blob"
            and str(item["path"]).startswith(prefix)
            and str(item["path"]).endswith(suffix)
        )

    def fetch_document(self, repo: RepoRef, ref: str, path: str) -> Document:
        """Contents come from raw.githubusercontent, which is off the API budget."""
        response = self._client.get(f"{RAW_BASE}/{repo}/{ref}/{path}")
        response.raise_for_status()

        return Document(path=path, text=response.text)

    def list_issues(self, repo: RepoRef, *, limit: int, state: str = "all") -> list[Issue]:
        """Most recently updated issues first, pull requests excluded.

        Uses the search endpoint for the `is:issue` qualifier, which excludes
        pull requests server-side. See the module docstring for why the
        obvious endpoint cannot do this job.

        `state="all"` on purpose: a duplicate is nearly always a closed issue,
        so a corpus of open issues alone would be useless for duplicate
        detection.
        """
        qualifiers = [f"repo:{repo}", "is:issue"]

        if state in ("open", "closed"):
            qualifiers.append(f"is:{state}")

        issues: list[Issue] = []
        page = 1

        while len(issues) < limit:
            if page * PER_PAGE > RESULT_CAP:
                logger.warning(
                    "stopping at GitHub's %d-result ceiling with %d issues; "
                    "narrow the query to reach further back",
                    RESULT_CAP,
                    len(issues),
                )
                break

            payload = self._get(
                f"{API_BASE}/search/issues",
                q=" ".join(qualifiers),
                per_page=PER_PAGE,
                page=page,
                sort="updated",
                order="desc",
            ).json()

            if payload.get("incomplete_results"):
                # Search timed out internally and answered with what it had.
                logger.warning("GitHub returned incomplete search results for %s", repo)

            items = payload.get("items") or []

            if not items:
                break

            for item in items:
                # Belt and braces: `is:issue` should have excluded these, but
                # ingesting code review chatter into an issue-triage corpus is
                # a bad enough outcome to check twice.
                if "pull_request" in item:
                    continue

                issues.append(_to_issue(item))

                if len(issues) == limit:
                    break

            if len(items) < PER_PAGE:
                break

            page += 1

        return issues
