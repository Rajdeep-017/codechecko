"""SQLAlchemy models.

Importing this package registers every model with the declarative metadata.
"""

from app.models.user import User

__all__ = ["User"]
