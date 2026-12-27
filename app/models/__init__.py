"""Tables of the gatra_budget_ai database (from Segmen 5 on, Alembic creates them).

There are no foreign keys to the backend's users: they live in another database.
Every row that belongs to a user carries user_id and every query filters on it.

Importing this package registers every table on Base.metadata, which create_all, Alembic and
the string foreign keys ("conversations.id") need.
"""

from app.models.base import Base
from app.models.conversation import Conversation
from app.models.import_job import ImportJob
from app.models.import_mapping import ImportMapping
from app.models.message import Message
from app.models.stored_file import StoredFile
from app.models.token_usage import TokenUsage

__all__ = [
    "Base",
    "Conversation",
    "ImportJob",
    "ImportMapping",
    "Message",
    "StoredFile",
    "TokenUsage",
]
