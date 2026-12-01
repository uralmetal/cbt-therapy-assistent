from contextlib import AbstractAsyncContextManager
from typing import Protocol

from src.domain.dialogue import Draft, Extraction, SmerField
from src.domain.review import DialogueExtraction, StartIntent, StoryExtraction
from src.domain.state import Subject


class StorageUnavailable(RuntimeError):
    pass


class ProviderUnavailable(RuntimeError):
    pass


class Transaction(Protocol):
    state: Subject

    async def register(self, update_id: int, digest: str) -> tuple[bool, bool]:
        """Return whether this event is new and whether its ID already had another digest."""

    async def reserve_call(self, kind: str) -> bool: ...

    async def record_save(self, token: str, attempt_id: str) -> None: ...

    async def finish_save(self, token: str, outcome: str) -> None: ...

    async def save_status(self, token: str) -> str | None: ...

    async def insert_card(self, attempt_id: str, episode: str, fields: dict) -> None: ...


class Store(Protocol):
    def transaction(self, subject: str) -> AbstractAsyncContextManager[Transaction]: ...


class Model(Protocol):
    async def safety(self, text: str) -> bool: ...

    async def extract(self, text: str, field: SmerField, situation: str | None) -> Extraction: ...

    async def route_start(self, text: str) -> StartIntent: ...

    async def extract_story(
        self, text: str, field: SmerField | None, situation: str | None, *, edit: bool
    ) -> StoryExtraction: ...

    async def converse(self, text: str, draft: Draft) -> DialogueExtraction: ...


class Chat(Protocol):
    async def send(self, subject: int, text: str, buttons: list[tuple[str, str]]) -> int: ...
