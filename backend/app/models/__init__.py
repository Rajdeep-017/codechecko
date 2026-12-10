"""SQLAlchemy models.

Importing this package registers every model with the declarative metadata.
"""

from app.models.github_installation import GithubInstallation
from app.models.repository import Repository
from app.models.user import User

__all__ = ["GithubInstallation", "Repository", "User"]
