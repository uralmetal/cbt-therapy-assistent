from typing import Literal

from pydantic import BaseModel, Field

from src.domain.dialogue import Draft, SmerField
from src.domain.review import Clarification

SafetyStatus = Literal["clear", "pending", "unknown", "halted"]


class Claim(BaseModel):
    token: str
    deadline: float


class IncomingText(BaseModel):
    input_id: str
    text: str
    safety_only: bool
    safety: Literal["queued", "checking", "unknown", "clear"]
    epoch: int
    episode: str | None
    quota_limited: bool = False
    content_start: int = 0
    target_field: SmerField | None = None
    explicit_edit: bool = False
    whole_story: bool = False
    confirmation: Literal["start", "quote"] | None = None


class Presentation(BaseModel):
    token: str
    generation: int
    episode: str | None
    version: int | None
    actions: list[str]
    message_id: int | None = None


class PendingClarification(Clarification):
    source_input_id: str | None = None
    episode: str | None = None

    @classmethod
    def bind(cls, clarification: Clarification, input_id: str, episode: str):
        return cls(**clarification.model_dump(), source_input_id=input_id, episode=episode)


class SaveIntent(BaseModel):
    uncertain: bool = False
    deadline: float | None = None
    attempt_id: str
    token: str
    episode: str
    version: int
    generation: int


class Subject(BaseModel):
    generation: int = 0
    review_terms_accepted: bool = False
    halted: bool = False
    denied: bool = False
    draft: Draft | None = None
    proposed_start: str | None = None
    clarification: PendingClarification | None = None
    paused_clarification: PendingClarification | None = None
    safety_claim: Claim | None = None
    safety_input: str | None = None
    safety_notice: Literal["threat", "unavailable", "quota"] | None = None
    ordinary_claim: Claim | None = None
    pending: dict[str, IncomingText] = Field(default_factory=dict)
    ordinary_input: str | None = None
    presentation: Presentation | None = None
    saving: SaveIntent | None = None
    last_saved: str | None = None
    last_result: Literal["saved", "cancelled", "save_failed"] | None = None

    @property
    def safety(self) -> SafetyStatus:
        if self.halted:
            return "halted"
        if self.safety_claim or any(item.safety == "queued" for item in self.pending.values()):
            return "pending"
        if self.denied or any(item.safety == "unknown" for item in self.pending.values()):
            return "unknown"
        return "clear"
