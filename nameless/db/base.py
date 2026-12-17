import uuid

from sqlmodel import Field, SQLModel

metadata = SQLModel.metadata


def _gen_id() -> str:
    return uuid.uuid4().hex


class BaseModel(SQLModel):
    """Base model with integer ID (for Discord entities).

    ``Id`` is optional because the database assigns it on insert for an autoincrement
    primary key. Callers that need it as an ``int`` (a Discord id, a primary-key lookup)
    must supply it explicitly; the column itself is ``NOT NULL`` once written.
    """

    Id: int | None = Field(default=None, primary_key=True, index=True)


class BaseUUIDModel(BaseModel):
    UUID: str = Field(default_factory=_gen_id, index=True, unique=True)


__all__ = ["BaseModel", "BaseUUIDModel", "SQLModel", "metadata"]
