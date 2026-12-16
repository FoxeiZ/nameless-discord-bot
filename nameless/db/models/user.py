from sqlmodel import Field

from nameless.db.base import BaseModel


class User(BaseModel, table=True):
    MaimaiFriendCode: int = Field(default=0, nullable=False)
