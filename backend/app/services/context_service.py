"""Select bounded, safe repository context for issue analysis."""

from __future__ import annotations

import base64
import binascii
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.integrations.github.auth import create_installation_token
from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
    GitHubErrorCategory,
    normalize_repository_path,
)
from app.models.github_installation import GithubInstallation
from app.models.repository import Repository
from app.services.ai.schemas import ContextFile, IssueSnapshot
from app.services.github_service import (
    INSTALLATION_ACTIVE,
    InstallationNotFoundError,
    RepositoryInactiveError,
)

logger = logging.getLogger(__name__)

CONTEXT_PERMISSIONS = {"contents": "read"}
MAX_TOTAL_CONTEXT_CHARS = 200_000
MAX_CANDIDATE_MULTIPLIER = 2

SOURCE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".java",
        ".kt",
        ".kts",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".cs",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".m",
        ".mm",
        ".swift",
        ".scala",
        ".sh",
        ".bash",
        ".ps1",
        ".psm1",
        ".sql",
        ".html",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".vue",
        ".svelte",
        ".dart",
        ".lua",
        ".r",
        ".pl",
        ".ex",
        ".exs",
        ".erl",
        ".clj",
        ".fs",
        ".fsx",
        ".vb",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".xml",
        ".gradle",
        ".properties",
        ".md",
        ".rst",
        ".txt",
    }
)

EXTENSION_WEIGHTS = {
    ".py": 6,
    ".ts": 5,
    ".tsx": 5,
    ".js": 4,
    ".jsx": 4,
    ".go": 5,
    ".rs": 5,
    ".java": 5,
    ".kt": 4,
    ".rb": 4,
    ".php": 4,
    ".cs": 4,
    ".c": 4,
    ".h": 3,
    ".cpp": 4,
    ".hpp": 3,
    ".sql": 3,
    ".md": 1,
    ".json": 1,
    ".yaml": 2,
    ".yml": 2,
    ".toml": 2,
}

EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "vendor",
        "dist",
        "build",
        "target",
        "bin",
        "obj",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "coverage",
        "htmlcov",
        "site-packages",
        ".ssh",
        ".aws",
        ".gnupg",
        ".docker",
    }
)

EXCLUDED_FILENAMES = frozenset(
    {
        ".env",
        ".envrc",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials",
        "credentials.json",
        "secrets",
        "secrets.json",
        "secret",
        "auth.json",
        "token.json",
        "kubeconfig",
        "service-account.json",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "pipfile.lock",
        "cargo.lock",
        "go.sum",
        "composer.lock",
        "gemfile.lock",
    }
)

EXCLUDED_SUFFIXES = frozenset(
    {
        ".pem",
        ".key",
        ".crt",
        ".cer",
        ".pfx",
        ".p12",
        ".jks",
        ".keystore",
        ".der",
        ".p8",
        ".asc",
        ".gpg",
        ".kdbx",
        ".tfstate",
        ".tfvars",
        ".lock",
        ".min.js",
        ".min.css",
        ".map",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".pdf",
        ".zip",
        ".gz",
        ".tar",
        ".7z",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".class",
        ".pyc",
        ".woff",
        ".woff2",
        ".ttf",
        ".mp4",
        ".mp3",
    }
)

SPECIAL_SOURCE_FILENAMES = frozenset(
    {
        "dockerfile",
        "makefile",
        "procfile",
        "gemfile",
        "rakefile",
        "vagrantfile",
        "requirements.txt",
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "package.json",
        "tsconfig.json",
        "go.mod",
        "cargo.toml",
        "pom.xml",
        "build.gradle",
    }
)

STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "have",
        "has",
        "had",
        "was",
        "were",
        "are",
        "is",
        "not",
        "but",
        "when",
        "then",
        "than",
        "into",
        "onto",
        "over",
        "under",
        "after",
        "before",
        "while",
        "where",
        "which",
        "what",
        "why",
        "how",
        "can",
        "could",
        "should",
        "would",
        "will",
        "shall",
        "may",
        "might",
        "must",
        "does",
        "did",
        "doing",
        "error",
        "issue",
        "bug",
        "problem",
        "expected",
        "actual",
        "reproduce",
        "steps",
        "please",
        "thanks",
        "using",
        "use",
        "used",
        "get",
        "got",
        "gets",
        "getting",
        "make",
        "makes",
        "made",
        "new",
        "old",
        "one",
        "two",
        "all",
        "any",
        "some",
        "more",
        "most",
        "other",
        "only",
        "also",
        "just",
        "like",
        "want",
        "need",
        "needs",
        "file",
        "files",
        "code",
        "test",
        "tests",
        "running",
        "run",
    }
)


class ContextService:
    """Select and fetch a small, safe subset of repository files."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._db = db
        self._settings = settings or get_settings()
        self._transport = transport

    @contextmanager
    def _installation_client(
        self,
        installation_id: int,
    ) -> Iterator[GitHubClient]:
        installation_token = create_installation_token(
            installation_id,
            settings=self._settings,
            transport=self._transport,
            permissions=CONTEXT_PERMISSIONS,
        )
        client = GitHubClient(
            installation_token.token,
            api_version=self._settings.github_api_version,
            transport=self._transport,
        )
        try:
            yield client
        finally:
            client.close()

    def get_context(
        self,
        repository: Repository,
        issue: IssueSnapshot,
    ) -> list[ContextFile]:
        """Fetch up to the configured number of relevant, non-sensitive files."""
        installation = self._db.get(
            GithubInstallation,
            repository.installation_id,
        )
        if installation is None:
            raise InstallationNotFoundError("GitHub installation not found.")
        if installation.status != INSTALLATION_ACTIVE or not repository.is_active:
            raise RepositoryInactiveError("Repository is not active.")

        keywords = self._extract_keywords(issue)
        with self._installation_client(installation.installation_id) as client:
            branch = repository.default_branch
            if not branch:
                repository_payload = client.get_repository(
                    repository.owner,
                    repository.name,
                )
                branch_value = repository_payload.get("default_branch")
                if not isinstance(branch_value, str) or not branch_value.strip():
                    raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
                branch = branch_value.strip()

            tree_payload = client.get_repository_tree(
                repository.owner,
                repository.name,
                branch,
            )
            candidates = self._select_candidates(tree_payload, keywords)
            files: list[ContextFile] = []
            total_chars = 0

            for candidate in candidates:
                if len(files) >= self._settings.groq_max_input_files:
                    break
                try:
                    content_payload = client.get_file_content(
                        repository.owner,
                        repository.name,
                        candidate["path"],
                        ref=branch,
                    )
                except GitHubAPIError as exc:
                    if exc.category is GitHubErrorCategory.NOT_FOUND:
                        continue
                    raise
                text = self._decode_content(
                    content_payload,
                    max_size=self._settings.groq_max_file_size_bytes,
                )
                if text is None:
                    continue
                if total_chars + len(text) > MAX_TOTAL_CONTEXT_CHARS:
                    break
                files.append(
                    ContextFile(
                        path=candidate["path"],
                        size=len(text.encode("utf-8")),
                        sha=candidate["sha"],
                        content=text,
                    )
                )
                total_chars += len(text)

        logger.info(
            "Selected %d repository file(s) for issue #%d in %s.",
            len(files),
            issue.number,
            repository.full_name,
        )
        return files

    @staticmethod
    def _extract_keywords(issue: IssueSnapshot) -> list[str]:
        text = " ".join(
            [issue.title, issue.body, " ".join(issue.labels)]
        ).lower()
        tokens = re.findall(r"[a-z0-9_]{3,}", text)
        frequencies: dict[str, int] = {}
        for token in tokens:
            if token in STOPWORDS or token.isdigit():
                continue
            frequencies[token] = frequencies.get(token, 0) + 1
        ordered = sorted(frequencies.items(), key=lambda item: (-item[1], item[0]))
        return [token for token, _ in ordered[:30]]

    @staticmethod
    def _is_safe_path(path: str) -> bool:
        try:
            normalized = normalize_repository_path(path)
        except ValueError:
            return False
        if not normalized or "\x00" in normalized:
            return False

        parts = normalized.split("/")
        lower_parts = [part.lower() for part in parts]
        if any(part in EXCLUDED_DIRECTORIES for part in lower_parts[:-1]):
            return False

        filename = lower_parts[-1]
        if filename.startswith("."):
            return False
        if filename in EXCLUDED_FILENAMES:
            return False
        if ".env" in filename:
            return False
        if any(
            marker in part
            for part in lower_parts
            for marker in ("credential", "secret")
        ):
            return False
        if filename.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")):
            return False
        if any(filename.endswith(suffix) for suffix in EXCLUDED_SUFFIXES):
            return False
        return True

    @staticmethod
    def _is_source_path(path: str) -> bool:
        filename = path.rsplit("/", 1)[-1].lower()
        if filename in SPECIAL_SOURCE_FILENAMES:
            return True
        if "." not in filename:
            return False
        suffix = "." + filename.rsplit(".", 1)[-1]
        return suffix in SOURCE_EXTENSIONS

    @staticmethod
    def _score_candidate(path: str, keywords: list[str], size: int) -> int:
        lower_path = path.lower()
        filename = lower_path.rsplit("/", 1)[-1]
        stem = filename.rsplit(".", 1)[0]
        suffix = "." + filename.rsplit(".", 1)[-1] if "." in filename else ""

        score = EXTENSION_WEIGHTS.get(suffix, 0)
        for keyword in keywords:
            if keyword in lower_path:
                score += 6
            if keyword in stem:
                score += 4
        if lower_path.startswith(("src/", "app/", "lib/", "pkg/", "backend/")):
            score += 3
        if "/test" in lower_path or filename.startswith("test_"):
            score -= 3
        if lower_path.startswith(("docs/", "doc/")):
            score -= 4
        if size > 20_000:
            score -= 1
        return score

    def _select_candidates(
        self,
        tree_payload: dict[str, Any],
        keywords: list[str],
    ) -> list[dict[str, Any]]:
        tree_items = tree_payload.get("tree")
        if not isinstance(tree_items, list):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if tree_payload.get("truncated") is True:
            logger.warning(
                "GitHub returned a truncated repository tree; continuing with "
                "the available entries."
            )

        candidates: list[dict[str, Any]] = []
        for item in tree_items:
            if not isinstance(item, dict) or item.get("type") != "blob":
                continue
            path = item.get("path")
            size = item.get("size")
            sha = item.get("sha")
            if not isinstance(path, str) or not path.strip():
                continue
            if (
                not isinstance(size, int)
                or isinstance(size, bool)
                or size < 0
            ):
                continue
            if sha is not None and not isinstance(sha, str):
                continue
            if size > self._settings.groq_max_file_size_bytes:
                continue
            if not self._is_safe_path(path) or not self._is_source_path(path):
                continue

            candidates.append(
                {
                    "path": path.strip(),
                    "size": size,
                    "sha": sha,
                    "score": self._score_candidate(path, keywords, size),
                }
            )

        candidates.sort(key=lambda candidate: (-candidate["score"], candidate["path"]))
        limit = self._settings.groq_max_input_files * MAX_CANDIDATE_MULTIPLIER
        return candidates[:limit]

    @staticmethod
    def _decode_content(
        payload: dict[str, Any],
        *,
        max_size: int,
    ) -> str | None:
        if not isinstance(payload, dict):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if payload.get("type") != "file":
            return None

        size = payload.get("size")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
        ):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if size > max_size:
            return None
        if payload.get("encoding") != "base64":
            return None

        content = payload.get("content")
        if not isinstance(content, str):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        compact = "".join(content.split())
        try:
            raw = base64.b64decode(compact, validate=True)
        except (ValueError, binascii.Error):
            return None
        if len(raw) > max_size or b"\x00" in raw:
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if not text.strip():
            return None
        if "PRIVATE KEY-----" in text:
            return None
        return text
