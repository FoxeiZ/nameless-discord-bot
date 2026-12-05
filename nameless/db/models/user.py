"""User persistence."""

from sqlmodel import Field

from nameless.db.base import BaseModel


class User(BaseModel, table=True):
    """A Discord user."""

    MaimaiFriendCode: int = Field(default=0, nullable=False)
