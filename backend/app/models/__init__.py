"""SQLAlchemy models.

Importing this package registers every model with the declarative metadata.
"""

from app.models.github_installation import GithubInstallation
from app.models.issue_analysis import IssueAnalysis
from app.models.repository import Repository
from app.models.user import User
from app.models.webhook_event import WebhookEvent

__all__ = [
    "GithubInstallation",
    "IssueAnalysis",
    "Repository",
    "User",
    "WebhookEvent",
]
