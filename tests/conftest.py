import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy

import pytest

from src.domain.review import QuotedValue


def quoted_value(field, quote, context_quote=None):
    return QuotedValue(
        field=field,
        quote=quote,
        context_quote=context_quote or quote,
        owner="not_applicable" if field == "С" else "self",
        assertion="asserted",
    )


from src.application.ports import ProviderUnavailable, StorageUnavailable
from src.application.service import Diary
from src.domain.dialogue import Extraction
from src.domain.events import Event, subject_key
from src.domain.state import Subject


class MemoryTransaction:
    def __init__(self, state, seen, cards, attempts, commit_fault):
        self.state = state
        self.seen = seen
        self.cards = cards
        self.attempts = attempts
        self.commit_fault = commit_fault
        self.inserted = False

    async def register(self, update_id, digest):
        seen = self.seen.setdefault(update_id, set())
        result = digest not in seen, bool(seen)
        seen.add(digest)
        return result

    async def reserve_call(self):
        return True

    async def record_save(self, token, attempt_id):
        self.attempts[token] = "pending"

    async def finish_save(self, token, outcome):
        self.attempts[token] = outcome

    async def save_status(self, token):
        return self.attempts.get(token)

    async def insert_card(self, attempt_id, episode, fields):
        if self.commit_fault == "before":
            raise StorageUnavailable
        self.inserted = True
        assert attempt_id not in self.cards
        self.cards[attempt_id] = deepcopy(fields)


class MemoryStore:
    def __init__(self):
        self.locks = {}
        self.subjects = {}
        self.fail = False
        self.commit_fault = None

    @asynccontextmanager
    async def transaction(self, user):
        if self.fail:
            raise StorageUnavailable
        async with self.locks.setdefault(user, asyncio.Lock()):
            state, seen, cards, attempts = deepcopy(
                self.subjects.get(user, (Subject(), {}, {}, {}))
            )
            tx = MemoryTransaction(state, seen, cards, attempts, self.commit_fault)
            yield tx
            self.subjects[user] = state, seen, cards, attempts
            if tx.inserted and self.commit_fault == "after":
                raise StorageUnavailable


class TestModel:
    def __init__(self):
        self.safety_seen = []
        self.ordinary_seen = []
        self.safety_results = {}
        self.ordinary_result = None

    async def safety(self, text):
        self.safety_seen.append(text)
        result = self.safety_results.get(text, False)
        if isinstance(result, asyncio.Future):
            result = await result
        if result is None:
            raise ProviderUnavailable
        return result

    async def extract(self, text, field, situation):
        self.ordinary_seen.append((text, field, situation))
        if self.ordinary_result is False:
            raise ProviderUnavailable
        if isinstance(self.ordinary_result, asyncio.Future):
            return await self.ordinary_result
        if self.ordinary_result:
            return self.ordinary_result
        return Extraction.model_validate(
            {
                "verdict": "clear",
                "spans": [{"field": field, "start": 0, "end": len(text), "quote": text}],
            }
        )


class TestChat:
    def __init__(self):
        self.messages = []
        self.fail = False

    async def send(self, subject, text, buttons):
        if self.fail:
            raise ProviderUnavailable
        message_id = len(self.messages) + 1
        self.messages.append((subject, message_id, text, dict(buttons)))
        return message_id

    def latest(self, user=1):
        return next(message for message in reversed(self.messages) if message[0] == user)


TEST_KEY = b"local-test-fixture-key"


class Session:
    def __init__(self):
        self.store = MemoryStore()
        self.model = TestModel()
        self.chat = TestChat()
        self.now = 1000
        self.restart()
        self.seq = 100

    def restart(self):
        self.diary = Diary(
            self.store,
            self.model,
            self.chat,
            lambda text: text != "denied",
            TEST_KEY,
            lambda: self.now,
        )

    def event(self, text, user=1):
        self.seq += 1
        return Event(self.seq, user, self.seq, text=text)

    def callback(self, label, user=1):
        self.seq += 1
        _, message_id, _, buttons = self.chat.latest(user)
        return Event(self.seq, user, message_id, callback=buttons[label])

    async def say(self, text, user=1):
        await self.diary.handle(self.event(text, user))

    async def press(self, label, user=1):
        await self.diary.handle(self.callback(label, user))

    def subject(self, user):
        return subject_key(user, TEST_KEY)

    def state(self, user=1):
        return self.store.subjects[self.subject(user)][0]

    def cards(self, user=1):
        return self.store.subjects[self.subject(user)][2]


@pytest.fixture
def session():
    return Session()
