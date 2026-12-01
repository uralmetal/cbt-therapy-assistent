from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from src.domain.dialogue import MAX_FIELD, SmerField

Quote = Annotated[str, StringConstraints(min_length=1, max_length=MAX_FIELD)]
Reason = Literal["mixed", "interpretation", "author", "missing"]


class StartIntent(BaseModel, extra="forbid", strict=True):
    kind: Literal["start", "suggest", "other"]
    prefix: Annotated[str, StringConstraints(max_length=220)]


class QuotedValue(BaseModel, extra="forbid", strict=True):
    field: SmerField
    quote: Quote


class Clarification(BaseModel, extra="forbid", strict=True):
    field: SmerField
    reason: Reason
    quote: Quote | None = None


class StoryExtraction(BaseModel, extra="forbid", strict=True):
    other_episode: bool
    values: list[QuotedValue] = Field(max_length=12)
    observations: list[QuotedValue] = Field(default_factory=list, max_length=4)
    clarification: Clarification | None


class DialogueExtraction(StoryExtraction):
    question: Annotated[str, StringConstraints(max_length=420)] | None
    question_field: SmerField | None
