"""Reusable GitHub REST API client with a fixed API base URL."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from urllib.parse import quote

import httpx

GITHUB_API_BASE_URL = "https://api.github.com"
GITHUB_ACCEPT = "application/vnd.github+json"
DEFAULT_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
REPOSITORIES_PER_PAGE = 100
MAX_REPOSITORY_PAGES = 100
COMMENTS_PER_PAGE = 100
MAX_COMMENT_PAGES = 10


class GitHubErrorCategory(str, Enum):
    """Safe classifications for GitHub API failures."""

    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    UNPROCESSABLE = "unprocessable"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    NETWORK = "network"
    INVALID_RESPONSE = "invalid_response"
    REQUEST_FAILED = "request_failed"


_ERROR_MESSAGES = {
    GitHubErrorCategory.UNAUTHORIZED: "GitHub authentication failed.",
    GitHubErrorCategory.FORBIDDEN: "GitHub denied the request.",
    GitHubErrorCategory.NOT_FOUND: "GitHub resource not found.",
    GitHubErrorCategory.UNPROCESSABLE: "GitHub rejected the request.",
    GitHubErrorCategory.RATE_LIMITED: "GitHub API rate limit exceeded.",
    GitHubErrorCategory.SERVER_ERROR: "GitHub API is unavailable.",
    GitHubErrorCategory.NETWORK: "GitHub API could not be reached.",
    GitHubErrorCategory.INVALID_RESPONSE: "GitHub returned an invalid response.",
    GitHubErrorCategory.REQUEST_FAILED: "GitHub API request failed.",
}


class GitHubAPIError(Exception):
    """A safe, classified GitHub API error."""

    def __init__(
        self,
        category: GitHubErrorCategory,
        *,
        status_code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        self.category = category
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(_ERROR_MESSAGES[category])


def normalize_repository_path(path: str) -> str:
    """Validate and normalize a repository-relative path.

    Leading and trailing slashes are removed. Traversal segments,
    backslashes, NUL bytes, and empty segments are rejected.
    """
    if not isinstance(path, str) or "\x00" in path or "\\" in path:
        raise ValueError("Invalid repository path.")

    normalized = path.strip().strip("/")
    if not normalized:
        return ""

    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Invalid repository path.")
    return normalized


def _quoted_segment(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid repository {label}.")
    return quote(value.strip(), safe="")


class GitHubClient:
    """Synchronous GitHub REST client.

    The base URL is fixed; callers can only supply validated path segments,
    never arbitrary outbound URLs. The client owns its HTTPX connection pool
    and should be used as a context manager or closed explicitly.
    """

    def __init__(
        self,
        token: str,
        *,
        api_version: str = "2026-03-10",
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        if not isinstance(token, str) or not token.strip():
            raise ValueError("A GitHub API token is required.")

        self._client = httpx.Client(
            base_url=GITHUB_API_BASE_URL,
            headers={
                "Accept": GITHUB_ACCEPT,
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": api_version,
            },
            timeout=timeout or DEFAULT_TIMEOUT,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
    ) -> Any:
        try:
            response = self._client.request(
                method,
                path,
                params=params,
                json=json,
            )
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            raise GitHubAPIError(GitHubErrorCategory.NETWORK) from exc

        if response.is_success:
            if not response.content:
                return None
            try:
                return response.json()
            except ValueError as exc:
                raise GitHubAPIError(
                    GitHubErrorCategory.INVALID_RESPONSE,
                    status_code=response.status_code,
                ) from exc

        category = self._categorize_error(response)
        retry_after = (
            self._retry_after(response)
            if category is GitHubErrorCategory.RATE_LIMITED
            else None
        )
        raise GitHubAPIError(
            category,
            status_code=response.status_code,
            retry_after=retry_after,
        )

    @staticmethod
    def _categorize_error(response: httpx.Response) -> GitHubErrorCategory:
        status_code = response.status_code
        if status_code == 401:
            return GitHubErrorCategory.UNAUTHORIZED
        if status_code == 429:
            return GitHubErrorCategory.RATE_LIMITED
        if status_code == 403:
            if (
                response.headers.get("x-ratelimit-remaining") == "0"
                or "retry-after" in response.headers
            ):
                return GitHubErrorCategory.RATE_LIMITED
            return GitHubErrorCategory.FORBIDDEN
        if status_code == 404:
            return GitHubErrorCategory.NOT_FOUND
        if status_code == 422:
            return GitHubErrorCategory.UNPROCESSABLE
        if status_code >= 500:
            return GitHubErrorCategory.SERVER_ERROR
        return GitHubErrorCategory.REQUEST_FAILED

    @staticmethod
    def _retry_after(response: httpx.Response) -> int | None:
        retry_after = response.headers.get("retry-after")
        if retry_after and retry_after.isdigit():
            return max(0, int(retry_after))

        reset = response.headers.get("x-ratelimit-reset")
        if reset and reset.isdigit():
            now = int(datetime.now(timezone.utc).timestamp())
            return max(0, int(reset) - now)
        return None

    @staticmethod
    def _expect_dict(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        return payload

    def verify_installation(self, installation_id: int) -> dict[str, Any]:
        """Fetch an installation using an App JWT."""
        if installation_id <= 0:
            raise ValueError("Invalid installation ID.")
        payload = self._request("GET", f"/app/installations/{installation_id}")
        return self._expect_dict(payload)

    def create_installation_token(
        self,
        installation_id: int,
        *,
        permissions: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Exchange an App JWT for an installation access token.

        The default keeps Phase 2/3 behavior. Phase 4 requests additional
        read-only permissions explicitly.
        """
        if installation_id <= 0:
            raise ValueError("Invalid installation ID.")

        requested_permissions = (
            {"contents": "read"} if permissions is None else dict(permissions)
        )
        if not requested_permissions or any(
            not isinstance(key, str)
            or not key.strip()
            or value != "read"
            for key, value in requested_permissions.items()
        ):
            raise ValueError("Only read-only installation permissions are allowed.")

        payload = self._request(
            "POST",
            f"/app/installations/{installation_id}/access_tokens",
            json={"permissions": requested_permissions},
        )
        return self._expect_dict(payload)

    def get_installation_repositories(
        self,
        installation_id: int,
    ) -> list[dict[str, Any]]:
        """Fetch every repository visible to an installation token."""
        if installation_id <= 0:
            raise ValueError("Invalid installation ID.")

        repositories: list[dict[str, Any]] = []
        page = 1
        while page <= MAX_REPOSITORY_PAGES:
            payload = self._expect_dict(
                self._request(
                    "GET",
                    "/installation/repositories",
                    params={"per_page": REPOSITORIES_PER_PAGE, "page": page},
                )
            )
            page_items = payload.get("repositories")
            if not isinstance(page_items, list):
                raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
            if any(not isinstance(item, dict) for item in page_items):
                raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
            repositories.extend(page_items)

            total_count = payload.get("total_count")
            if len(page_items) < REPOSITORIES_PER_PAGE:
                break
            if isinstance(total_count, int) and len(repositories) >= total_count:
                break
            page += 1
        else:
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        return repositories

    def get_repository(self, owner: str, repo: str) -> dict[str, Any]:
        """Fetch metadata for one repository."""
        owner_segment = _quoted_segment(owner, "owner")
        repo_segment = _quoted_segment(repo, "name")
        payload = self._request(
            "GET",
            f"/repos/{owner_segment}/{repo_segment}",
        )
        return self._expect_dict(payload)

    def get_repository_contents(
        self,
        owner: str,
        repo: str,
        path: str = "",
    ) -> dict[str, Any] | list[dict[str, Any]]:
        """Fetch file or directory information without exposing file contents."""
        owner_segment = _quoted_segment(owner, "owner")
        repo_segment = _quoted_segment(repo, "name")
        normalized_path = normalize_repository_path(path)
        suffix = (
            f"/contents/{quote(normalized_path, safe='/')}"
            if normalized_path
            else "/contents"
        )

        payload = self._request(
            "GET",
            f"/repos/{owner_segment}/{repo_segment}{suffix}",
        )
        if isinstance(payload, dict):
            return payload
        if isinstance(payload, list) and all(isinstance(item, dict) for item in payload):
            return payload
        raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

    def get_issue(
        self,
        owner: str,
        repo: str,
        issue_number: int,
    ) -> dict[str, Any]:
        """Fetch one issue or pull request by number."""
        if (
            not isinstance(issue_number, int)
            or isinstance(issue_number, bool)
            or issue_number <= 0
        ):
            raise ValueError("Invalid issue number.")

        owner_segment = _quoted_segment(owner, "owner")
        repo_segment = _quoted_segment(repo, "name")
        payload = self._request(
            "GET",
            f"/repos/{owner_segment}/{repo_segment}/issues/{issue_number}",
        )
        return self._expect_dict(payload)

    def get_issue_comments(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Fetch a bounded number of comments for one issue."""
        if (
            not isinstance(issue_number, int)
            or isinstance(issue_number, bool)
            or issue_number <= 0
        ):
            raise ValueError("Invalid issue number.")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ValueError("Invalid issue comment limit.")
        if limit == 0:
            return []

        owner_segment = _quoted_segment(owner, "owner")
        repo_segment = _quoted_segment(repo, "name")
        per_page = min(COMMENTS_PER_PAGE, limit)
        comments: list[dict[str, Any]] = []
        page = 1

        while page <= MAX_COMMENT_PAGES and len(comments) < limit:
            payload = self._request(
                "GET",
                f"/repos/{owner_segment}/{repo_segment}/issues/{issue_number}/comments",
                params={"per_page": per_page, "page": page},
            )
            if not isinstance(payload, list) or any(
                not isinstance(item, dict) for item in payload
            ):
                raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

            comments.extend(payload)
            if len(payload) < per_page:
                break
            page += 1

        return comments[:limit]

    def get_repository_tree(
        self,
        owner: str,
        repo: str,
        ref: str,
    ) -> dict[str, Any]:
        """Fetch a recursive Git tree for a branch, tag, or commit."""
        owner_segment = _quoted_segment(owner, "owner")
        repo_segment = _quoted_segment(repo, "name")
        ref_segment = _quoted_segment(ref, "ref")
        payload = self._request(
            "GET",
            f"/repos/{owner_segment}/{repo_segment}/git/trees/{ref_segment}",
            params={"recursive": "1"},
        )
        return self._expect_dict(payload)

    def get_file_content(
        self,
        owner: str,
        repo: str,
        path: str,
        *,
        ref: str | None = None,
    ) -> dict[str, Any]:
        """Fetch one repository file, including GitHub's base64 content."""
        owner_segment = _quoted_segment(owner, "owner")
        repo_segment = _quoted_segment(repo, "name")
        normalized_path = normalize_repository_path(path)
        if not normalized_path:
            raise ValueError("A file path is required.")

        payload = self._request(
            "GET",
            f"/repos/{owner_segment}/{repo_segment}/contents/"
            f"{quote(normalized_path, safe='/')}",
            params={"ref": ref} if ref else None,
        )
        return self._expect_dict(payload)
