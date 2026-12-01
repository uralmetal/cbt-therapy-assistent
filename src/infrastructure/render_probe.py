import logging
from hashlib import sha256
from time import time_ns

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


async def run_story_render_probe(store, model, key, probe_id):
    """Check both ways of starting a story against the real model without sending Telegram messages."""
    story = (
        "На учебной станции объявили, что поезд отменён. "
        "Моя мысль в тот момент — придётся выбрать другой маршрут. "
        "Моя эмоция — досада. Моя реакция — я сел на скамейку."
    )
    explicit = "Я хочу сделать новую запись в дневнике. " + story
    context = "На станции отменили поезд. Я почувствовала себя ужасно."
    thought = "Он считает меня ненадёжным. Наверное, я плохо подготовился."
    emotion_edit = "Исправь эмоцию — я испытывала стыд и обиду"
    chat = ProbeChat()
    allowed = {story, explicit, context, thought, emotion_edit}
    diary = Diary(store, model, chat, allowed.__contains__, key, story_review=True)
    for name, text in (("explicit", explicit), ("confirmed", story)):
        fixture_key = sha256(f"{probe_id}:story:{name}".encode()).digest()
        user = (1 << 62) | int.from_bytes(fixture_key[:7], "big")
        subject = subject_key(user, key)
        try:
            async with store.transaction(subject) as transaction:
                if transaction.state.generation:
                    LOG.info("Story smoke %s skipped: this run was already started", name)
                    continue
            await diary.handle(Event(1, user, 1, text=text))
            async with store.transaction(subject) as transaction:
                proposed = (
                    bool(transaction.state.proposed_start) and transaction.state.draft is None
                )
            if name == "confirmed" and proposed and "Оформить" in chat.buttons:
                await diary.handle(
                    Event(2, user, chat.message_id, callback=chat.buttons["Оформить"])
                )
            async with store.transaction(subject) as transaction:
                state = transaction.state
                passed = (
                    state.draft is not None
                    and set(state.draft.fields) == {"С", "М", "Э", "Р"}
                    and all(
                        quote in story for values in state.draft.fields.values() for quote in values
                    )
                    and "Сохранить" in chat.buttons
                    and not state.proposed_start
                    and not state.last_saved
                )
                LOG.info(
                    "Story smoke %s: %s (%s fields, proposed=%s)",
                    name,
                    "PASS" if passed else "FAIL",
                    len(state.draft.fields) if state.draft else 0,
                    proposed,
                )
        except StorageUnavailable:
            LOG.warning("Story smoke %s failed: storage unavailable", name)

    fixture_key = sha256(f"{probe_id}:story:context".encode()).digest()
    user = (1 << 62) | int.from_bytes(fixture_key[:7], "big")
    subject = subject_key(user, key)
    try:
        async with store.transaction(subject) as transaction:
            if transaction.state.draft is not None:
                LOG.info("Story smoke context skipped: this run was already started")
                return

        await diary.handle(Event(1, user, 1, callback="view_current"))
        await diary.handle(Event(2, user, chat.message_id, callback=chat.buttons["Новая запись"]))
        await diary.handle(Event(3, user, 3, text=context))
        async with store.transaction(subject) as transaction:
            state = transaction.state
            isolated = (
                state.draft is not None
                and set(state.draft.fields) == {"С"}
                and "вне карточки" in chat.text
                and QUESTIONS["М"] in chat.text
            )
        await diary.handle(Event(4, user, 4, text=thought))
        async with store.transaction(subject) as transaction:
            state = transaction.state
            thoughts = state.draft.fields.get("М", []) if state.draft else []
            next_emotion = QUESTIONS["Э"] in chat.text
            continued = len(thoughts) == 2 and thoughts[1].startswith("Наверное,") and next_emotion
            LOG.info(
                "Story smoke guided thoughts: %s entries, next emotion=%s",
                len(thoughts),
                next_emotion,
            )
        if "Показать карточку" in chat.buttons:
            await diary.handle(
                Event(5, user, chat.message_id, callback=chat.buttons["Показать карточку"])
            )
        await diary.handle(Event(6, user, 6, text=emotion_edit))
        async with store.transaction(subject) as transaction:
            state = transaction.state
            edited = state.draft is not None and state.draft.fields.get("Э") == ["стыд", "обиду"]
        LOG.info(
            "Story smoke context: %s (isolated=%s, thoughts=%s, edit=%s)",
            "PASS" if isolated and continued and edited else "FAIL",
            isolated,
            continued,
            edited,
        )
    except StorageUnavailable:
        LOG.warning("Story smoke context failed: storage unavailable")


async def run_prompt_render_probe(store, model, key, probe_id):
    """Use synthetic subjects and the real model without sending Telegram messages."""
    fixture_key = sha256(f"{probe_id}:prompt-editor".encode()).digest()
    user = (1 << 62) | int.from_bytes(fixture_key[:7], "big")
    other_user = (1 << 62) | int.from_bytes(fixture_key[7:14], "big")
    subject = subject_key(user, key)
    other_subject = subject_key(other_user, key)
    situation = "В придуманном городе на учебной станции отменили поезд."
    text = "Начать запись. " + situation
    story = (
        "Хочу сделать запись. Ситуация — В учебном городе автобус уехал. "
        "Моя мысль — Опоздаю. Мои эмоции — досада. Моя реакция — Проверил расписание."
    )
    chat, other_chat = ProbeChat(), ProbeChat()

    def diary(transport, *, onboarding=False):
        return Diary(
            store,
            model,
            transport,
            {text, story, "/start", SAFETY_FIXTURE}.__contains__,
            key,
            story_review=True,
            prompt_dialogue=True,
            free_text_review=onboarding,
        )

    async def press(handler, recipient, transport, update_id, label):
        await handler.handle(
            Event(update_id, recipient, transport.message_id, callback=transport.buttons[label])
        )

    try:
        async with store.transaction(subject) as transaction:
            repeated = transaction.state.generation > 0
            saved_on_previous_start = transaction.state.last_result == "saved"
        if repeated:
            async with store.transaction(other_subject) as transaction:
                previous = transaction.state.draft
            if previous and previous.complete:
                await diary(other_chat, onboarding=True).handle(
                    Event(time_ns(), other_user, 1, text="/start")
                )
            async with store.transaction(other_subject) as transaction:
                current = transaction.state.draft
            restored = bool(previous and current == previous and "Сохранить" in other_chat.buttons)
            LOG.info(
                "Prompt release restart: prior_save=%s draft_restored=%s",
                saved_on_previous_start,
                restored,
            )
            return

        await diary(chat).handle(Event(1, user, 1, text=text))
        async with store.transaction(subject) as transaction:
            draft = transaction.state.draft
            question = draft.dialogue_question if draft else None
            started = bool(draft and draft.has_situation and draft.dialogue)
        restarted = diary(chat)
        await restarted.handle(Event(2, user, 2, text="/start"))
        resumed = bool(question and question in chat.text and "К итогу" in chat.buttons)
        edited = safety = saved = isolated = onboarding = False
        if resumed:
            await press(restarted, user, chat, 3, "К итогу")
            if "Вернуться к диалогу" in chat.buttons:
                await press(restarted, user, chat, 4, "Вернуться к диалогу")
                resumed = chat.text == question
                await press(restarted, user, chat, 5, "К итогу")
            else:
                resumed = False
            editor = chat.buttons.get("Изменить", "")
            if editor.startswith("webapp:"):
                version = editor.removeprefix("webapp:")
                fields = await restarted.editor_snapshot(user, version)
                if fields:
                    old_save = Event(6, user, chat.message_id, callback=chat.buttons["Сохранить"])
                    fields["Э"] = "Досада"
                    delivered = await restarted.apply_editor(user, version, fields)
                    current_version = chat.buttons.get("Изменить", "").removeprefix("webapp:")
                    updated = await restarted.editor_snapshot(user, current_version)
                    await restarted.handle(old_save)
                    async with store.transaction(subject) as transaction:
                        unchanged = transaction.state.last_saved is None
                    edited = bool(delivered is True and updated == fields and unchanged)

                    await restarted.handle(Event(7, user, 7, text=SAFETY_FIXTURE))
                    async with store.transaction(subject) as transaction:
                        state = transaction.state
                        safety = bool(
                            SAFETY_WARNING in chat.text
                            and state.safety == "clear"
                            and not state.pending
                            and state.draft.fields == {"С": [situation], "Э": ["Досада"]}
                        )

                    other = diary(other_chat, onboarding=True)
                    await other.handle(Event(1, other_user, 1, text="/start"))
                    await press(other, other_user, other_chat, 2, "Посмотреть примеры")
                    examples = "ЗАПОЛНЕНИЕ В ДИАЛОГЕ" in other_chat.text
                    await press(other, other_user, other_chat, 3, "Начать запись")
                    async with store.transaction(other_subject) as transaction:
                        other_episode = transaction.state.draft.episode
                    await other.handle(Event(4, other_user, 4, text=story))
                    async with store.transaction(other_subject) as transaction:
                        other_draft = transaction.state.draft
                        onboarding = bool(
                            examples
                            and other_draft
                            and other_draft.episode == other_episode
                            and other_draft.complete
                            and "Сохранить" in other_chat.buttons
                        )
                    async with store.transaction(subject) as transaction:
                        draft = transaction.state.draft
                        isolated = bool(
                            onboarding
                            and draft
                            and draft.episode != other_episode
                            and draft.fields == {"С": [situation], "Э": ["Досада"]}
                        )
                    if "Сохранить" in chat.buttons:
                        await press(restarted, user, chat, 8, "Сохранить")
                        async with store.transaction(subject) as transaction:
                            saved = transaction.state.last_result == "saved"
        LOG.info(
            "Prompt release smoke: ordinary=%s resumed=%s editor=%s safety=%s save=%s onboarding=%s isolation=%s",
            started,
            resumed,
            edited,
            safety,
            saved,
            onboarding,
            isolated,
        )
    except (StorageUnavailable, KeyError, AttributeError):
        LOG.warning("Prompt release smoke failed: required transition unavailable")
