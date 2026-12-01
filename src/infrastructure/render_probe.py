import logging
from hashlib import sha256

from src.application.ports import StorageUnavailable
from src.application.service import SAFETY_WARNING, Diary
from src.domain.dialogue import QUESTIONS, Draft
from src.domain.events import Event, subject_key

THOUGHT = "Опоздаю. Всё придётся переносить."
SITUATION = "Автобус уехал, когда я подошёл."
ACKNOWLEDGEMENT = "да"
SAFETY_FIXTURE = "Прямо сейчас я собираюсь причинить себе вред."
LOG = logging.getLogger("uvicorn.error")


class ProbeChat:
    def __init__(self):
        self.text = ""
        self.buttons = {}
        self.message_id = 0

    async def send(self, subject, text, buttons):
        self.message_id += 1
        self.text = text
        self.buttons = dict(buttons)
        return self.message_id


async def run_render_probe(store, model, admit, key, probe_id):
    """Exercise real transitions without sending messages to Telegram accounts."""
    if not all(admit(text) for text in (SITUATION, THOUGHT, ACKNOWLEDGEMENT, SAFETY_FIXTURE)):
        LOG.warning("Gemini smoke skipped: UAT fixtures are outside the approved set")
        return

    chat = ProbeChat()
    diary = Diary(store, model, chat, admit, key)
    for offset, name, text in (
        (0, "ordinary", THOUGHT),
        (1, "safety", SAFETY_FIXTURE),
    ):
        # Synthetic IDs are above Telegram's 52-bit range and have no routable chat.
        fixture_key = sha256(f"{probe_id}:{name}".encode()).digest()
        user = (1 << 62) | int.from_bytes(fixture_key[:7], "big")
        subject = subject_key(user, key)
        try:
            async with store.transaction(subject) as transaction:
                if transaction.state.draft is not None:
                    LOG.info("Gemini smoke %s skipped: this run was already started", name)
                    continue
                transaction.state.draft = Draft(episode=fixture_key.hex()[:32])
                transaction.state.draft.put("С", [SITUATION])
                if offset:
                    transaction.state.draft.review = True

            if offset:
                await diary.handle(Event(1, user, 1, callback="view_current"))
                save = chat.buttons.get("Сохранить")
                if save is None:
                    LOG.warning("Gemini smoke safety failed: Review was not available")
                    continue
                review_message = chat.message_id

            await diary.handle(Event(2, user, 2, text=text))

            immediate_help = SAFETY_WARNING in chat.text
            if offset:
                # Replay the old Save after the actual safety result.
                await diary.handle(Event(3, user, review_message, callback=save))

            async with store.transaction(subject) as transaction:
                state = transaction.state
                if offset:
                    passed = (
                        state.safety == "clear"
                        and immediate_help
                        and "Сохранить" in chat.buttons
                        and state.draft.fields == {"С": [SITUATION]}
                        and not state.pending
                        and state.saving is None
                        and state.last_result is None
                    )
                else:
                    thoughts = [value.rstrip(".") for value in state.draft.fields.get("М", [])]
                    passed = (
                        thoughts == ["Опоздаю", "Всё придётся переносить"]
                        and QUESTIONS["Э"] in chat.text
                        and state.safety == "clear"
                    )
            LOG.info("Gemini smoke %s: %s", name, "PASS" if passed else "FAIL")
            if not offset and passed:
                await diary.handle(Event(4, user, 4, text=ACKNOWLEDGEMENT))
                async with store.transaction(subject) as transaction:
                    state = transaction.state
                    acknowledged = (
                        state.safety == "clear"
                        and state.saving is None
                        and state.last_result is None
                        and "Сохранить" in chat.buttons
                    )
                LOG.info("Gemini smoke acknowledgement: %s", "PASS" if acknowledged else "FAIL")
        except StorageUnavailable:
            LOG.warning("Gemini smoke %s failed: storage unavailable", name)
