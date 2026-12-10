"""Tests for the reusable GitHub REST client."""

import httpx
import pytest

from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
    GitHubErrorCategory,
)


def _repository_stub(repository_id: int) -> dict[str, object]:
    return {"id": repository_id, "name": f"repo-{repository_id}"}


def test_installation_repositories_are_paginated() -> None:
    pages = {
        1: [_repository_stub(index) for index in range(100)],
        2: [_repository_stub(100)],
    }
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        requested_pages.append(page)
        assert request.url.params["per_page"] == "100"
        return httpx.Response(
            200,
            json={
                "total_count": 101,
                "repositories": pages[page],
            },
        )

    with GitHubClient(
        "ghs_test_token",
        transport=httpx.MockTransport(handler),
    ) as client:
        repositories = client.get_installation_repositories(42)

    assert len(repositories) == 101
    assert requested_pages == [1, 2]


@pytest.mark.parametrize(
    ("status_code", "headers", "expected_category"),
    [
        (401, {}, GitHubErrorCategory.UNAUTHORIZED),
        (403, {}, GitHubErrorCategory.FORBIDDEN),
        (404, {}, GitHubErrorCategory.NOT_FOUND),
        (422, {}, GitHubErrorCategory.UNPROCESSABLE),
        (500, {}, GitHubErrorCategory.SERVER_ERROR),
        (
            403,
            {"x-ratelimit-remaining": "0", "retry-after": "30"},
            GitHubErrorCategory.RATE_LIMITED,
        ),
        (
            403,
            {"retry-after": "10"},
            GitHubErrorCategory.RATE_LIMITED,
        ),
        (429, {"retry-after": "15"}, GitHubErrorCategory.RATE_LIMITED),
    ],
)
def test_github_api_errors_are_classified(
    status_code: int,
    headers: dict[str, str],
    expected_category: GitHubErrorCategory,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            headers=headers,
            json={"message": "raw GitHub error detail"},
        )

    with GitHubClient(
        "ghs_test_token",
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubAPIError) as exc_info:
            client.get_repository("octocat", "hello-world")

    error = exc_info.value
    assert error.category is expected_category
    assert error.status_code == status_code
    assert "raw GitHub error detail" not in str(error)
    if expected_category is GitHubErrorCategory.RATE_LIMITED:
        assert error.retry_after is not None


def test_network_failures_are_safe() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection failed", request=request)

    with GitHubClient(
        "ghs_test_token",
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubAPIError) as exc_info:
            client.get_repository("octocat", "hello-world")

    assert exc_info.value.category is GitHubErrorCategory.NETWORK
    assert "connection failed" not in str(exc_info.value)


def test_client_uses_fixed_github_host_and_headers() -> None:
    captured_request: httpx.Request | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_request
        captured_request = request
        return httpx.Response(200, json={"id": 1, "name": "hello-world"})

    with GitHubClient(
        "ghs_test_token",
        transport=httpx.MockTransport(handler),
    ) as client:
        client.get_repository("octocat", "hello-world")

    assert captured_request is not None
    assert captured_request.url.host == "api.github.com"
    assert captured_request.headers["accept"] == "application/vnd.github+json"
    assert captured_request.headers["authorization"] == "Bearer ghs_test_token"
    assert captured_request.headers["x-github-api-version"] == "2026-03-10"


def test_get_repository_returns_payload() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/octocat/hello-world"
        return httpx.Response(
            200,
            json={
                "id": 1,
                "name": "hello-world",
                "full_name": "octocat/hello-world",
            },
        )

    with GitHubClient(
        "ghs_test_token",
        transport=httpx.MockTransport(handler),
    ) as client:
        repository = client.get_repository("octocat", "hello-world")

    assert repository["id"] == 1
    assert repository["full_name"] == "octocat/hello-world"
