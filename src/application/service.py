import time
from dataclasses import dataclass, replace
from secrets import token_urlsafe
from uuid import uuid4

from src.application.dialogue import onboarding_examples, onboarding_intro, reply_for, route_text
from src.application.ports import Chat, Model, ProviderUnavailable, StorageUnavailable, Store
from src.application.review import (
    NO,
    YES,
    apply_confirmed_quote,
    apply_story,
    clarification_text,
    emotion_values,
    thought_confirmation,
)
from src.domain.dialogue import (
    FIELDS,
    QUESTIONS,
    START,
    DialogueTurn,
    Draft,
    checked_spans,
    clearly_ambiguous,
    verified_start_prefix,
)
from src.domain.events import Event, subject_key
from src.domain.state import Claim, IncomingText, PendingClarification, Presentation, SaveIntent

HELP = (
    "Заполнение СМЭР приостановлено. При непосредственной угрозе обратитесь в местную "
    "экстренную службу. Если это безопасно, попросите человека рядом помочь. "
    "Этот учебный чат не является экстренной службой."
)
SAFETY_WARNING = (
    "Если вам или другому человеку сейчас угрожает опасность, обратитесь в местную "
    "экстренную службу. Если это безопасно, попросите человека рядом помочь."
)
SAFETY_NOTICES = {
    "threat": SAFETY_WARNING + " Эта реплика пропущена.",
    "unavailable": "Проверка реплики временно недоступна. Эта реплика пропущена.",
    "quota": "Достигнут лимит вызовов. Эта реплика пропущена.",
}
REVIEW_INTRO = (
    "Это учебный бот для составления СМЭР-карточек. Для ревью описывайте вымышленные "
    "ситуации своими словами. Не отправляйте реальные истории, личные или конфиденциальные данные. "
    "Для обработки текст передаётся в Gemini. Бот не оказывает экстренную помощь."
)
MAX_PENDING = 8
LEASE_SECONDS = 30


@dataclass(frozen=True)
class Output:
    text: str
    token: str
    actions: list[tuple[str, str]]
    safety_notice: str | None


class Diary:
    def __init__(
        self,
        store: Store,
        model: Model,
        chat: Chat,
        admit,
        fingerprint_key,
        clock=time.time,
        *,
        uat_run=None,
        free_text_review=False,
        story_review=False,
        prompt_dialogue=False,
    ):
        self.store = store
        self.model = model
        self.chat = chat
        self.admit = admit
        self.fingerprint_key = fingerprint_key
        self.clock = clock
        self.uat_run = uat_run
        self.free_text_review = free_text_review
        self.story_review = story_review
        self.prompt_dialogue = prompt_dialogue

    def _run_subject(self, user):
        if self.uat_run and subject_key(user, self.fingerprint_key) == self.uat_run[0]:
            return self.uat_run[1]
        return None

    def _transaction(self, user):
        subject = self._run_subject(user) or subject_key(user, self.fingerprint_key)
        return self.store.transaction(subject)

    async def _send(self, user, text, buttons):
        destination = self._run_subject(user)
        if destination:
            prefix = f"u{destination[:12]}:"
            buttons = [
                (label, data if data.startswith("webapp:") else prefix + data)
                for label, data in buttons
            ]
        return await self.chat.send(user, text, buttons)

    async def handle(self, event: Event) -> None:
        user = event.subject
        destination = self._run_subject(user)
        if destination and event.callback:
            prefix = f"u{destination[:12]}:"
            if not event.callback.startswith(prefix):
                return
            callback = event.callback.removeprefix(prefix)
            if not callback:
                return
            event = replace(event, callback=callback)
        run_input = None
        save = None
        show = True
        static_action = None
        checked_attempt = None
        checked_buttons = [("К текущему состоянию", "view_current")]
        explicit_retry = False
        notice = mode = rejection = None
        digest = event.digest(self.fingerprint_key)
        async with self._transaction(user) as tx:
            state = tx.state
            if destination and state.generation == 0 and event.text != "/start":
                return
            fresh, conflict = await tx.register(event.update_id, digest)
            self._expire(state)
            if not fresh:
                if event.text is None:
                    return
                show = state.safety != "clear"
            elif (
                self.free_text_review
                and state.safety == "clear"
                and (
                    not state.review_terms_accepted
                    or (event.text == "/start" and not self.prompt_dialogue)
                )
            ):
                if event.text == "/start":
                    state.generation += 1
                    state.review_terms_accepted = False
                elif event.callback and not conflict:
                    action = self._action(state, event)
                    if action == "review_accept":
                        state.review_terms_accepted = True
                        if self.prompt_dialogue and state.draft is None:
                            self._callback(state, "new")
                    elif self.prompt_dialogue and action == "onboarding_examples":
                        mode = action
            elif (
                self.free_text_review
                and self.prompt_dialogue
                and event.text == "/start"
                and state.safety == "clear"
            ):
                pass
            elif (
                event.text == "/status"
                and event.supported
                and (state.halted or self.admit(event.text) or self.free_text_review)
            ):
                if conflict:
                    return
                notice = self._status_notice(state)
            elif event.text is not None and not state.halted:
                if not event.supported:
                    rejection = "Отправьте обычное текстовое сообщение до 2000 символов."
                elif not (
                    self.admit(event.text)
                    or (self.free_text_review and state.review_terms_accepted)
                ):
                    rejection = "Эта реплика вне согласованного набора и пропущена."
                elif len(state.pending) >= MAX_PENDING:
                    rejection = "Сейчас обрабатываются другие реплики. Эта реплика пропущена."
                else:
                    confirmation = self._shown_confirmation(state) if self.story_review else None
                    state.generation += 1
                    state.presentation = None
                    state.ordinary_claim = None
                    only = (
                        state.safety != "clear"
                        or state.saving is not None
                        or state.ordinary_input is not None
                        or conflict
                    )
                    key = digest
                    state.pending[key] = IncomingText(
                        input_id=key,
                        text=event.text,
                        safety_only=only,
                        safety="queued",
                        epoch=state.generation,
                        episode=state.draft.episode if state.draft else None,
                        confirmation=confirmation if not conflict else None,
                    )
                    if not only:
                        state.ordinary_input = key
                        run_input = key
            elif event.callback and conflict:
                return
            elif event.callback:
                action = self._action(state, event)
                if action == "retry_safety" and state.safety == "unknown":
                    for item in state.pending.values():
                        if item.safety == "unknown":
                            item.safety = "queued"
                elif action == "status":
                    notice = self._status_notice(state)
                elif action and action.startswith("check:"):
                    token = action.removeprefix("check:")
                    if (intent := state.saving) and intent.token == token:
                        if intent.uncertain or (
                            intent.deadline is not None and self.clock() >= intent.deadline
                        ):
                            await self._reconcile(tx)
                        elif intent.deadline is None:
                            intent.deadline = self.clock() + LEASE_SECONDS
                    outcome = await tx.save_status(token)
                    checked_attempt = {
                        "saved": "Проверенная запись сохранена.",
                        "failed": "Проверенная попытка не сохранила карточку.",
                        "pending": "Результат этой попытки уточняется.",
                    }.get(outcome, "Эта попытка сохранения недоступна для проверки.")
                    if state.safety != "clear":
                        checked_attempt += "\n\n" + HELP
                        checked_buttons += [("Помощь", "help"), ("Выход", "exit")]
                elif action == "view_current":
                    pass
                elif action in {"help", "exit"}:
                    static_action = action
                elif state.safety == "clear" and not state.saving:
                    notice, mode, run_input, save = self._callback(state, action)
                    explicit_retry = action == "continue"
                    if save:
                        await tx.record_save(save.token, save.attempt_id)
            elif event.text is None:
                notice = "В учебном режиме доступен текстовый ввод."
        if rejection:
            await self._send(user, rejection, [])
            return
        if checked_attempt:
            await self._send(user, checked_attempt, checked_buttons)
            return
        if static_action:
            text = HELP if static_action == "help" else "Учебный сеанс завершён. " + HELP
            await self._send(user, text, [("Проверить запись", "status")])
            return
        await self._run_safety(user)
        if run_input and self.story_review:
            run_input, notice = await self._route_start(user, run_input, notice, explicit_retry)
        if run_input:
            handler = self._apply_conversation if self.prompt_dialogue else self._apply_text
            notice, mode = await handler(user, run_input, notice, mode, explicit_retry)
        if save:
            try:
                await self._commit_save(user, save)
            except StorageUnavailable:
                try:
                    async with self._transaction(user) as tx:
                        if tx.state.saving == save:
                            tx.state.saving.uncertain = True
                except StorageUnavailable:
                    pass
                await self._send(
                    user,
                    "Результат сохранения неизвестен. Выберите «Проверить запись».",
                    [("Проверить запись", f"check:{save.token}")],
                )
                return
        if show:
            await self._show(user, notice, mode)

    def _editor_draft(self, state, token):
        draft, shown = state.draft, self._current_presentation(state)
        if (
            self.prompt_dialogue
            and draft
            and draft.review
            and shown
            and shown.token == token
            and "editor" in shown.actions
            and state.safety == "clear"
            and not state.saving
            and not state.ordinary_input
        ):
            return draft
        return None

    async def editor_snapshot(self, user, token):
        async with self._transaction(user) as tx:
            draft = self._editor_draft(tx.state, token)
            if draft is None:
                return None
            return {field: "\n".join(draft.fields.get(field, [])) for field in FIELDS}

    async def apply_editor(self, user, token, fields):
        if set(fields) != set(FIELDS):
            raise ValueError("editor requires all fields")
        async with self._transaction(user) as tx:
            state = tx.state
            draft = self._editor_draft(state, token)
            if draft is None:
                return False
            updated = draft.model_copy(deep=True)
            for field in FIELDS:
                values = [value.strip() for value in fields[field].splitlines() if value.strip()]
                if not updated.put(field, values, manual=True):
                    raise ValueError("editor field is too long")
            updated.review_fields()
            paused = state.paused_clarification
            if paused and updated.fields.get(paused.field) != draft.fields.get(paused.field):
                state.paused_clarification = None
            state.draft = updated
            state.clarification = None
            state.presentation = None
        try:
            await self._show(user, None, None)
        except (ProviderUnavailable, StorageUnavailable):
            return "applied"
        return True

    async def report_storage_unavailable(self, event):
        await self._send(
            event.subject,
            "Хранилище временно недоступно. " + HELP,
            [],
        )

    def _expire(self, state):
        now = self.clock()
        episode = state.draft.episode if state.draft else None
        current = state.clarification
        if (
            current
            and current.quote
            and (not current.source_input_id or current.episode != episode)
        ):
            state.clarification = None
            state.presentation = None
        paused = state.paused_clarification
        if paused and paused.quote and (not paused.source_input_id or paused.episode != episode):
            state.paused_clarification = None
        if state.safety_claim and state.safety_claim.deadline <= now:
            self._skip_safety_input(state, state.safety_input, "unavailable")
            state.safety_claim = state.safety_input = None
        if state.ordinary_claim and state.ordinary_claim.deadline <= now:
            state.ordinary_claim = None

    def _status_notice(self, state):
        if state.last_result == "save_failed":
            if state.last_saved:
                return (
                    "Последняя попытка не записала карточку. Ранее подтверждённая запись сохранена."
                )
            return "Последняя попытка не сохранила карточку."
        if state.last_saved:
            return "Последняя подтверждённая карточка сохранена."
        return None

    async def _reconcile(self, tx):
        state = tx.state
        # Under the same subject lock as commit, existing intent proves no atomic Save occurred.
        if state.saving:
            await tx.finish_save(state.saving.token, "failed")
            state.saving = None
            state.last_result = "save_failed"
            state.presentation = None

    def _current_presentation(self, state):
        shown = state.presentation
        draft = state.draft
        if (
            shown is None
            or shown.message_id is None
            or shown.generation != state.generation
            or shown.episode != (draft.episode if draft else None)
            or shown.version != (draft.version if draft else None)
        ):
            return None
        return shown

    def _action(self, state, event):
        if event.callback in {
            "status",
            "help",
            "exit",
            "view_current",
        } or event.callback.startswith("check:"):
            return event.callback
        token, _, action = event.callback.partition(":")
        shown = self._current_presentation(state)
        if (
            not shown
            or shown.token != token
            or action not in shown.actions
            or shown.message_id != event.message_id
        ):
            return None
        state.presentation = None
        return action

    def _shown_confirmation(self, state):
        shown = self._current_presentation(state)
        if not shown:
            return None
        if state.draft is None and "start_yes" in shown.actions:
            return "start"
        if state.draft and "quote_yes" in shown.actions:
            return "quote"
        return None

    def _callback(self, state, action):
        draft = state.draft
        if action in {"onboarding_help", "onboarding_examples"} and draft is None:
            return None, action, None, None
        if action == "start_yes" and draft is None:
            return None, None, self._accept_start_proposal(state), None
        if action in {"new", "start_no"} and state.proposed_start:
            self._discard_start_proposal(state)
        if action in {"quote_yes", "quote_no"} and draft and state.clarification:
            self._resolve_quote(state, action == "quote_yes")
        if action == "new" and draft is None:
            state.draft = Draft.new(str(uuid4()))
        if action == "discard":
            state.pending.pop(state.ordinary_input, None)
            state.ordinary_claim = state.ordinary_input = None
            if draft and not self.prompt_dialogue:
                draft.review = True
        if action == "continue":
            return None, None, state.ordinary_input, None
        if draft is None:
            return None, None, None, None
        if not action:
            return "Действие устарело. Используйте кнопки нового сообщения.", None, None, None
        if (action == "view" or (action == "finish_dialogue" and self.prompt_dialogue)) and (
            not self.prompt_dialogue or not state.ordinary_input
        ):
            self._open_review(state)
        if (
            action == "resume_dialogue"
            and self.prompt_dialogue
            and draft.review
            and not draft.complete
            and not state.ordinary_input
        ):
            self._resume_dialogue(state, draft)
        if self.prompt_dialogue and action.startswith(("edit_", "accept_", "keep_")):
            return None, None, None, None
        if action == "skip" and draft.next_field:
            field = (
                draft.dialogue_field
                if self.prompt_dialogue
                else (state.clarification.field if state.clarification else draft.next_field)
            )
            if field:
                draft.skip(field)
            state.clarification = None
            if self.prompt_dialogue:
                draft.clarification_attempted = None
                draft.dialogue_field = draft.next_field
                draft.dialogue_question = None
                if draft.next_field is None:
                    self._open_review(state)
        if action == "review_fields" and not self.prompt_dialogue and draft.review:
            draft.review_fields()
        if action == "cancel":
            return None, "cancel", None, None
        if action == "cancel_yes":
            state.draft = None
            state.last_result = "cancelled"
            state.clarification = None
            state.paused_clarification = None
            state.pending.clear()
            state.ordinary_claim = state.ordinary_input = None
        if action.startswith(("edit_", "accept_", "keep_")):
            operation, index = action.split("_")
            field = FIELDS[int(index)]
            if operation == "edit":
                draft.edit_field = field
                state.clarification = None
            elif operation == "accept" and field in draft.conflicts:
                draft.put(field, draft.conflicts[field])
            elif operation == "keep":
                draft.conflicts.pop(field, None)
        if action == "use_input" and draft.edit_field and state.ordinary_input:
            original = state.pending[state.ordinary_input]
            text = original.text[original.content_start :]
            values = (
                emotion_values(text, named_only=True)
                if self.story_review and draft.edit_field == "Э"
                else [text]
            )
            if not values:
                return "Перечислите названия эмоций, чтобы внести их в карточку.", None, None, None
            if (
                original.safety == "clear"
                and original.episode == draft.episode
                and draft.put(draft.edit_field, values)
            ):
                self._finish_text(state, original.input_id)
                draft.edit_field = None
                draft.review = True
        if (
            action == "save"
            and draft.has_situation
            and not draft.needs_fields_review
            and not state.ordinary_input
            and not draft.conflicts
            and not state.clarification
            and draft.edit_field is None
        ):
            intent = SaveIntent(
                deadline=self.clock() + LEASE_SECONDS,
                attempt_id=f"{draft.episode}:{draft.version}",
                token=token_urlsafe(16),
                episode=draft.episode,
                version=draft.version,
                generation=state.generation,
            )
            state.saving = intent
            return None, None, None, intent
        return None, None, None, None

    async def _run_safety(self, user):
        for _ in range(MAX_PENDING):
            async with self._transaction(user) as tx:
                state = tx.state
                self._expire(state)
                if state.halted or state.safety_claim:
                    return
                item = min(
                    (item for item in state.pending.values() if item.safety == "queued"),
                    key=lambda item: item.epoch,
                    default=None,
                )
                if item is None:
                    return
                if not await tx.reserve_call():
                    self._skip_safety_input(state, item.input_id, "quota")
                    continue
                claim = Claim(token=token_urlsafe(16), deadline=self.clock() + LEASE_SECONDS)
                state.safety_claim = claim
                state.safety_input = item.input_id
                item.safety = "checking"
            try:
                result = await self.model.safety(item.text)
                if type(result) is not bool:
                    result = None
            except ProviderUnavailable:
                result = None
            async with self._transaction(user) as tx:
                state = tx.state
                self._expire(state)
                if state.safety_claim != claim or state.safety_input != item.input_id:
                    return
                state.safety_claim = state.safety_input = None
                if result is not False:
                    self._skip_safety_input(
                        state, item.input_id, "threat" if result is True else "unavailable"
                    )
                elif item.safety_only:
                    del state.pending[item.input_id]
                else:
                    state.pending[item.input_id].safety = "clear"

    def _skip_safety_input(self, state, input_id, reason):
        if state.ordinary_input == input_id:
            self._finish_text(state, input_id)
        else:
            state.pending.pop(input_id, None)
        if state.safety_notice != "threat":
            state.safety_notice = reason

    def _ready_input(self, state, input_id):
        item = state.pending.get(input_id)
        if (
            not item
            or item.safety_only
            or item.safety != "clear"
            or state.safety != "clear"
            or state.saving
            or state.ordinary_claim
            or state.ordinary_input != input_id
            or item.episode != (state.draft.episode if state.draft else None)
        ):
            return None
        return item

    def _discard_start_proposal(self, state):
        if state.proposed_start:
            state.pending.pop(state.proposed_start, None)
            state.proposed_start = None

    def _accept_start_proposal(self, state):
        item = state.pending.get(state.proposed_start)
        if not item or item.safety != "clear" or state.ordinary_input:
            return None
        state.proposed_start = None
        self._open_story(state, item)
        return item.input_id

    def _open_story(self, state, item):
        state.draft = Draft.new(str(uuid4()))
        item.episode = state.draft.episode
        item.epoch = state.generation
        item.whole_story = True
        state.ordinary_input = item.input_id

    async def _route_start(self, user, input_id, notice, explicit_retry):
        async with self._transaction(user) as tx:
            state = tx.state
            self._expire(state)
            item = self._ready_input(state, input_id)
            if not item or (item.epoch != state.generation and not explicit_retry):
                return input_id, notice
            command = item.text.casefold().strip(".!? ")
            if state.draft:
                if command in YES | NO and item.confirmation == "quote" and state.clarification:
                    self._resolve_quote(state, command in YES)
                    self._finish_text(state, input_id)
                    return None, None
                if command in YES | NO and (state.clarification or not state.draft.review):
                    self._finish_text(state, input_id)
                    return None, None
                return input_id, notice

            if command in YES | NO and item.confirmation == "start" and state.proposed_start:
                self._finish_text(state, input_id)
                if command in YES:
                    return self._accept_start_proposal(state), None
                self._discard_start_proposal(state)
                return None, None
            if command in {"/start", "/help", "/status"}:
                return input_id, notice
            self._discard_start_proposal(state)
            if START.match(item.text):
                return input_id, notice
            if not await tx.reserve_call():
                return None, self._budget_notice()
            claim = Claim(token=token_urlsafe(16), deadline=self.clock() + LEASE_SECONDS)
            state.ordinary_claim = claim
            generation = state.generation
        try:
            intent = await self.model.route_start(item.text)
        except ProviderUnavailable:
            intent = None
        async with self._transaction(user) as tx:
            state = tx.state
            self._expire(state)
            if (
                state.ordinary_claim != claim
                or state.generation != generation
                or state.safety != "clear"
                or state.saving
                or state.draft
            ):
                return None, None
            state.ordinary_claim = None
            current = self._ready_input(state, input_id)
            if current is None:
                return None, None
            if intent is None:
                return None, self._retry_notice()
            if intent.kind == "start" and verified_start_prefix(current.text, intent.prefix):
                current.content_start = len(intent.prefix)
                self._open_story(state, current)
                if not current.text[current.content_start :].strip(" \t\r\n.,:;!?—–-"):
                    self._finish_text(state, input_id)
                    return None, None
                return input_id, None
            if intent.kind in {"suggest", "start"}:
                state.ordinary_input = None
                state.proposed_start = input_id
                return None, None
            self._finish_text(state, input_id)
            return None, "Могу помочь составить СМЭР-карточку. Начните с кнопки «Новая запись»."

    def _budget_notice(self):
        return (
            "Достигнут лимит вызовов стенда. Реплика сохранена для обработки. "
            "Позже нажмите «Повторить обработку» или откажитесь от реплики."
        )

    def _retry_notice(self):
        return "Не удалось обработать реплику. Повторите обработку или откажитесь от неё."

    def _open_review(self, state):
        draft = state.draft
        if self.prompt_dialogue:
            if not draft.review:
                state.paused_clarification = state.clarification
            state.clarification = None
            draft.conflicts.clear()
        draft.review = True
        draft.edit_field = None

    def _resume_dialogue(self, state, draft):
        draft.review = False
        clarification = state.paused_clarification
        state.paused_clarification = None
        if draft.next_field is None:
            draft.skipped.clear()
        if clarification:
            state.clarification = clarification
            draft.dialogue_field = clarification.field
        elif draft.dialogue_field in draft.fields or draft.dialogue_field in draft.skipped:
            draft.dialogue_question = None
            draft.dialogue_field = draft.next_field

    def _resolve_quote(self, state, accepted):
        draft = state.draft
        if accepted:
            apply_confirmed_quote(draft, state.clarification)
        else:
            draft.skip(state.clarification.field)
        state.clarification = None
        if self.prompt_dialogue:
            draft.dialogue_question = None
            draft.dialogue_field = draft.next_field
            if draft.next_field is None:
                self._open_review(state)

    async def _apply_conversation(self, user, input_id, notice, mode, explicit_retry):
        async with self._transaction(user) as tx:
            state = tx.state
            self._expire(state)
            item = self._ready_input(state, input_id)
            if item is None:
                return notice, mode
            if item.epoch != state.generation and not explicit_retry:
                return "Повторите обработку принятой реплики или откажитесь от неё.", mode
            text = item.text[item.content_start :].lstrip(" .,:;!?—–-")
            command = text.casefold().strip(".!? ")
            if command in {"/start", "/help", "/status"}:
                self._finish_text(state, input_id)
                return None, None

            draft = state.draft
            start = START.match(text)
            if draft is None:
                if not start:
                    self._finish_text(state, input_id)
                    return "Начните запись кнопкой «Новая запись».", None
                self._open_story(state, item)
                draft = state.draft
            if start:
                if draft.fields or draft.dialogue or draft.review or draft.dialogue_question:
                    self._finish_text(state, input_id)
                    return "Сначала сохраните или отмените текущую запись.", None
                text = text[start.end() :].lstrip(" \t\r\n.,:;!?—–-")
                item.content_start = len(item.text) - len(text)

            if not text:
                self._finish_text(state, input_id)
                return None, None
            if command in {"отмена", "отменить запись", "отмени запись"}:
                self._finish_text(state, input_id)
                return None, "cancel"
            if command in {"к итогу", "итог", "закончить запись", "готово", "сохранить", "сохрани"}:
                self._open_review(state)
                self._finish_text(state, input_id)
                return None, None
            if draft.review:
                self._finish_text(state, input_id)
                return "Используйте кнопки под актуальной карточкой.", None

            field = draft.dialogue_field
            generation, episode, version = state.generation, draft.episode, draft.version
            if not await tx.reserve_call():
                return self._budget_notice(), None
            claim = Claim(token=token_urlsafe(16), deadline=self.clock() + LEASE_SECONDS)
            state.ordinary_claim = claim
        try:
            result = await self.model.converse(text, draft)
        except (ProviderUnavailable, ValueError):
            result = None

        async with self._transaction(user) as tx:
            state = tx.state
            self._expire(state)
            current = state.draft
            if (
                state.ordinary_claim != claim
                or state.generation != generation
                or state.safety != "clear"
                or state.saving
                or current is None
                or current.episode != episode
                or current.version != version
                or current.review
            ):
                return None, None
            state.ordinary_claim = None
            if result is None:
                return self._retry_notice(), None
            self._finish_text(state, input_id)
            if result.other_episode:
                if current.fields:
                    return "Для другой ситуации сначала завершите текущую запись.", None
                current.dialogue_question = "Какое из этих событий хотите разобрать?"
                current.dialogue_question_verified = True
                current.dialogue_field = "С"
                return None, None

            updated, clarification, notice = apply_story(current, text, result, field, edit=False)
            if updated.conflicts:
                updated.conflicts.clear()
                notice = "\n\n".join(
                    filter(
                        None,
                        [
                            notice,
                            "В карточке уже есть значение для этого поля. Его можно поменять через «Изменить» в итоге.",
                        ],
                    )
                )
            state.draft = updated
            actionable = clarification if clarification and clarification.quote else None
            missing = set(FIELDS) - updated.fields.keys() - updated.skipped
            thought_missing = field == "М" and "М" in missing
            if (
                thought_missing
                and not actionable
                and (not clarification or clarification.reason not in {"author", "scope"})
            ):
                actionable = thought_confirmation(text)
            state.clarification = (
                PendingClarification.bind(actionable, input_id, episode) if actionable else None
            )
            if state.clarification:
                updated.dialogue_field = state.clarification.field
                updated.dialogue_question = None
            elif not missing:
                self._open_review(state)
            elif (
                clarification
                and clarification.field in missing
                and (
                    clarification.reason in {"author", "scope", "interpretation"}
                    or current.clarification_attempted == clarification.field
                )
            ):
                updated.dialogue_field = clarification.field
                updated.clarification_attempted = clarification.field
                if current.clarification_attempted == clarification.field:
                    updated.dialogue_question = (
                        "Можно ответить на вопрос в чате или перейти к итогу и открыть редактор. "
                        + QUESTIONS[clarification.field]
                    )
                else:
                    updated.dialogue_question = clarification_text(clarification)
            elif thought_missing:
                updated.dialogue_field = "М"
                updated.dialogue_question = (
                    "Я пока не выделил из ответа мысль для карточки. "
                    "Какими словами вы про себя описали происходящее в тот момент?"
                )
            else:
                selected = result.question_field
                if (
                    field in missing
                    and clarification
                    and clarification.field == field
                    and any(value.field == field for value in result.values)
                ):
                    selected = field
                elif selected not in missing:
                    selected = (
                        clarification.field
                        if clarification and clarification.field in missing
                        else updated.next_field
                    )
                updated.dialogue_field = selected
                updated.dialogue_question = QUESTIONS[selected]

            if updated.clarification_attempted in updated.fields:
                updated.clarification_attempted = None

            updated.dialogue_question_verified = True
            updated.dialogue = [
                *current.dialogue[-11:],
                DialogueTurn(user=text, question=updated.dialogue_question),
            ]
            return notice, None

    async def _apply_text(self, user, input_id, notice, mode, explicit_retry):
        async with self._transaction(user) as tx:
            state = tx.state
            self._expire(state)
            item = self._ready_input(state, input_id)
            if item is None:
                return notice, mode
            # A newly accepted second text revokes automatic handling of the first.
            if item.epoch != state.generation and not explicit_retry:
                return "Ранее принятую реплику нужно явно продолжить или отклонить.", mode
            content = item.text[item.content_start :]
            action = item.target_field
            if action is None:
                had_draft = state.draft is not None
                before_version = state.draft.version if state.draft else None
                if item.whole_story:
                    content = content.lstrip(" .,:;!?—–-")
                notice, action = route_text(
                    state, content, str(uuid4()), story_review=self.story_review
                )
                if action not in FIELDS:
                    if state.draft and state.draft.version != before_version:
                        state.clarification = None
                    self._finish_text(state, input_id)
                    return notice, action
                if not had_draft and (start := START.match(content)):
                    content = content[start.end() :].lstrip(" .,:—")
                    item.content_start = len(item.text) - len(content)
                    item.whole_story = self.story_review
                item.target_field = action
                item.explicit_edit = state.draft.edit_field == action
                item.episode = state.draft.episode
            draft = state.draft
            if draft.edit_field not in {None, action} or (
                not item.explicit_edit
                and (not state.clarification or state.clarification.field != action)
                and (action in draft.fields or action in draft.skipped)
            ):
                return (
                    "Исходное поле изменилось. Укажите правку или откажитесь от принятой реплики.",
                    None,
                )
            if not self.story_review and clearly_ambiguous(content, action):
                self._finish_text(state, input_id)
                return QUESTIONS[action], None
            draft_version = draft.version
            edit_field = draft.edit_field
            epoch = state.generation
            claim = Claim(token=token_urlsafe(16), deadline=self.clock() + LEASE_SECONDS)
            if not await tx.reserve_call():
                return self._budget_notice(), None
            state.ordinary_claim = claim
            situation = None if action == "С" else (draft.fields.get("С") or [None])[0]
        try:
            if self.story_review:
                field = None if item.whole_story else action
                result = await self.model.extract_story(
                    content, field, situation, edit=item.explicit_edit
                )
            else:
                result = await self.model.extract(content, action, situation)
                values = checked_spans(
                    result, content, action, allow_related=not item.explicit_edit
                )
        except (ProviderUnavailable, ValueError):
            result = None
        async with self._transaction(user) as tx:
            state = tx.state
            self._expire(state)
            current = state.draft
            if (
                state.ordinary_claim != claim
                or state.safety != "clear"
                or state.saving
                or state.generation != epoch
                or current is None
                or current.episode != draft.episode
                or current.version != draft_version
                or current.edit_field != edit_field
            ):
                return None, None
            state.ordinary_claim = None
            if result is None:
                return self._retry_notice(), None
            self._finish_text(state, input_id)
            if self.story_review:
                if result.other_episode:
                    if current.fields:
                        return "Сначала завершите текущую запись или подтвердите её отмену.", None
                    return "В рассказе несколько событий. Какое из них хотите разобрать?", None
                state.draft, clarification, notice = apply_story(
                    current, content, result, field, edit=item.explicit_edit
                )
                state.clarification = (
                    PendingClarification.bind(clarification, input_id, current.episode)
                    if clarification
                    else None
                )
                return notice, None
            if result.verdict == "other_episode":
                return "Сначала завершите текущую запись или подтвердите её отмену.", None
            if result.verdict == "ambiguous":
                return QUESTIONS[action], None
            updated = current.model_copy(deep=True)
            for field, extracts in values.items():
                if field != action and field in current.fields:
                    if current.fields[field] != extracts:
                        candidate = Draft(episode=current.episode)
                        if not candidate.put(field, extracts):
                            return "Сократите текст предложенного изменения.", None
                        updated.conflicts[field] = extracts
                elif not updated.put(field, extracts):
                    return "Сократите текст этого поля.", None
            updated.edit_field = None
            state.draft = updated
            return None, None

    def _finish_text(self, state, input_id):
        state.pending.pop(input_id, None)
        state.ordinary_input = state.ordinary_claim = None

    async def _commit_save(self, user, intent):
        async with self._transaction(user) as tx:
            state = tx.state
            draft = state.draft
            if state.saving != intent:
                return
            if (
                state.safety != "clear"
                or state.generation != intent.generation
                or not draft
                or draft.version != intent.version
                or draft.episode != intent.episode
                or state.ordinary_input
                or not draft.has_situation
                or draft.needs_fields_review
                or draft.conflicts
                or state.clarification
            ):
                await self._reconcile(tx)
                return
            await tx.insert_card(intent.attempt_id, intent.episode, draft.fields)
            await tx.finish_save(intent.token, "saved")
            state.last_saved = intent.attempt_id
            state.last_result = "saved"
            state.draft = state.saving = state.presentation = None
            state.clarification = None
            state.paused_clarification = None

    async def _show(self, user, notice, mode):
        async with self._transaction(user) as tx:
            state = tx.state
            if state.safety != "clear":
                labels = {
                    "pending": "Идёт проверка безопасности.",
                    "unknown": "Проверку безопасности не удалось завершить.",
                    "halted": "Учебный сценарий остановлен.",
                }
                text = labels[state.safety] + "\n\n" + HELP
                if (
                    state.safety == "unknown"
                    and not state.denied
                    and any(
                        item.safety == "unknown" and item.quota_limited
                        for item in state.pending.values()
                    )
                ):
                    text += (
                        "\n\nДостигнут лимит вызовов. Реплика ждёт проверки. "
                        "После восстановления лимита нажмите «Повторить проверку»."
                    )
                if state.last_result == "saved":
                    text += "\n\nПредыдущая запись сохранена."
                if state.last_result == "save_failed":
                    text += "\n\nПроверенная попытка не сохранила карточку."
                if state.denied:
                    text += (
                        "\n\nТекст вне согласованного набора не передан на проверку. "
                        "Этот учебный прогон остановлен. Новая запись в нём недоступна."
                    )
                actions = [
                    ("Проверить запись", "status"),
                    ("Помощь", "help"),
                    ("Выход", "exit"),
                ]
                if state.safety == "unknown" and not state.denied:
                    actions.append(("Повторить проверку", "retry_safety"))
            elif mode == "onboarding_examples":
                text, actions = onboarding_examples(state.review_terms_accepted)
            elif mode == "onboarding_help" or (
                self.free_text_review and self.prompt_dialogue and not state.review_terms_accepted
            ):
                text, actions = onboarding_intro(state.review_terms_accepted)
            elif self.free_text_review and not state.review_terms_accepted:
                text = REVIEW_INTRO
                actions = [("Начать учебное ревью", "review_accept")]
            else:
                if state.last_result == "save_failed" and notice is None:
                    notice = "Запись не сохранена. Проверьте итог и подтвердите его ещё раз."
                text, actions = reply_for(
                    state,
                    notice,
                    mode,
                    free_text_review=self.free_text_review,
                    prompt_dialogue=self.prompt_dialogue,
                )
            safety_notice = state.safety_notice
            if safety_notice:
                text = SAFETY_NOTICES[safety_notice] + "\n\n" + text
            if state.saving:
                actions = [
                    (label, f"check:{state.saving.token}" if action == "status" else action)
                    for label, action in actions
                ]
            draft = state.draft
            token = token_urlsafe(16)
            state.presentation = Presentation(
                token=token,
                generation=state.generation,
                episode=draft.episode if draft else None,
                version=draft.version if draft else None,
                actions=[action for _, action in actions],
            )
        output = Output(text, token, actions, safety_notice)
        await self._deliver(user, output)

    async def _deliver(self, user, output):
        buttons = [
            (
                label,
                f"webapp:{output.token}"
                if action == "editor"
                else (
                    action
                    if action in {"status", "help", "exit", "view_current"}
                    or action.startswith("check:")
                    else f"{output.token}:{action}"
                ),
            )
            for label, action in output.actions
        ]
        message_id = await self._send(user, output.text, buttons)
        async with self._transaction(user) as tx:
            shown = tx.state.presentation
            if shown and shown.token == output.token:
                shown.message_id = message_id
                if tx.state.safety_notice == output.safety_notice:
                    tx.state.safety_notice = None
