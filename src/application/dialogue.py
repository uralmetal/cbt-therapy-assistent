import re

from src.application.review import clarification_text, emotion_edit_value, emotion_values
from src.domain.dialogue import (
    FIELDS,
    QUESTIONS,
    START,
    Draft,
    apply_labeled,
    clearly_ambiguous,
    labeled_fields,
)

SAVE_WORDS = {"да", "сохрани", "сохранить", "сохрани запись", "подтверждаю", "пока не сохраняй"}
EDIT = re.compile(
    r"^(заменить|добавить|удалить)\s+([СМЭР])(?:\s*:\s*(.+))?$", re.IGNORECASE | re.DOTALL
)
CARD_HEADINGS = {"С": "СИТУАЦИЯ", "М": "МЫСЛИ", "Э": "ЭМОЦИИ", "Р": "РЕАКЦИЯ"}
ONBOARDING_INTRO = (
    "Дневник СМЭР\n\n"
    "Здесь можно разобрать один эпизод по четырём полям.\n\n"
    "Ситуация — что произошло.\n"
    "Мысли — что пришло вам в голову.\n"
    "Эмоции — что вы почувствовали.\n"
    "Реакция — что вы сделали или ощутили в теле.\n\n"
    "Расскажите всё сразу или по частям. ИИ соберёт черновик, уточнит недостающее "
    "и покажет карточку перед сохранением.\n\n"
    "Это учебный бот. Используйте вымышленные ситуации без личных или конфиденциальных "
    "данных. Для обработки текст передаётся в Gemini. Бот не оказывает экстренную помощь."
)


def card_preview(draft: Draft) -> str:
    sections = ["Карточка СМЭР"]
    for field in FIELDS:
        values = draft.fields.get(field, [])
        if len(values) > 1 and field in {"М", "Р"}:
            body = "\n".join(f"• {value}" for value in values)
        else:
            separator = ", " if field == "Э" else "\n"
            body = separator.join(values) or "Не заполнено"
        sections.append(f"{CARD_HEADINGS[field]}\n{body}")
    return "\n\n".join(sections)


def onboarding_intro(accepted):
    actions = [
        ("Начать запись", "new" if accepted else "review_accept"),
        ("Посмотреть примеры", "onboarding_examples"),
    ]
    if accepted:
        actions.append(("В главное меню", "onboarding_back"))
    return ONBOARDING_INTRO, actions


def onboarding_examples(accepted):
    example = Draft(
        episode="example",
        fields={
            "С": ["На станции отменили поезд."],
            "М": ["Придётся менять планы."],
            "Э": ["досада"],
            "Р": ["Проверил другие маршруты."],
        },
    )
    text = (
        "ВСЁ ОДНИМ СООБЩЕНИЕМ\n\n"
        "Вы — Хочу сделать запись. Ситуация — На станции отменили поезд. "
        "Моя мысль — Придётся менять планы. Мои эмоции — досада. "
        "Моя реакция — Проверил другие маршруты.\n\n"
        "Бот сразу показывает итог.\n\n"
        f"{card_preview(example)}\n\n"
        "ЗАПОЛНЕНИЕ В ДИАЛОГЕ\n\n"
        "Вы — Хочу сделать запись. На станции отменили поезд.\n\n"
        "Бот — Что вы подумали, когда узнали об отмене?\n\n"
        "Вы — Опоздаю.\n\n"
        "Бот — Записано в поле «Мысли» — Опоздаю. Что вы почувствовали в тот момент?"
    )
    return text, [
        ("Начать запись", "new" if accepted else "review_accept"),
        ("Назад", "onboarding_help" if accepted else "onboarding_back"),
    ]


def route_text(state, text, new_episode, *, story_review=False):
    command = text.casefold().strip(".!? ")
    draft = state.draft
    start = START.match(text)
    if command in {"/start", "/status", "/help"}:
        return None, None
    if start:
        if draft:
            return "Сначала сохраните или отмените текущую запись.", None
        state.draft = draft = Draft.new(new_episode)
        text = text[start.end() :].lstrip(" .,:—")
        if not text:
            return None, None
    if not draft:
        return "Начните запись кнопкой или фразой «Начать запись».", None
    if command in {"итог", "показать карточку", "закончить запись"} | SAVE_WORDS:
        draft.review = True
        draft.edit_field = None
        if command in SAVE_WORDS:
            return "Для сохранения нажмите кнопку на новом показе карточки.", None
        return None, None
    if command in {"отмена", "отменить запись", "отмени запись"}:
        return None, "cancel"
    if command == "пропустить":
        if draft.next_field == "С":
            return "Для сохранения нужно указать ситуацию или триггер.", None
        if draft.next_field:
            draft.skip(draft.next_field)
        return None, None
    if story_review and (value := emotion_edit_value(text)) is not None:
        emotions = emotion_values(value, named_only=True)
        if not emotions:
            draft.edit_field = "Э"
            draft.review = True
            return None, "Э"
        if not draft.put("Э", emotions):
            return "Сократите список эмоций.", None
        draft.review = True
        draft.edit_field = None
        return None, None
    match = EDIT.fullmatch(text)
    if match:
        operation, field, value = match[1].casefold(), match[2].upper(), match[3]
        values = draft.fields.get(field, [])
        if operation == "удалить":
            if value is None:
                values = []
            elif value not in values:
                return "Укажите точный текст фрагмента для удаления.", None
            else:
                values = [current for current in values if current != value]
        elif not value or not value.strip():
            return "После двоеточия укажите новый текст.", None
        elif operation == "добавить":
            values = [*values, value]
        else:
            values = [value]
        if story_review and field == "Э" and operation != "удалить":
            emotions = emotion_values(value, named_only=True)
            if not emotions:
                return "Перечислите названия эмоций или откройте «Правка Э».", None
            values = (
                [*draft.fields.get(field, []), *emotions] if operation == "добавить" else emotions
            )
        if not draft.put(field, values):
            return "Сократите текст этого поля.", None
        draft.review = True
        draft.edit_field = None
        return None, None
    try:
        fields = labeled_fields(text)
    except ValueError:
        return "Уточните разметку. Укажите каждое поле один раз.", None
    if fields is not None:
        for field, value in fields.items():
            if clearly_ambiguous(value, field):
                return QUESTIONS[field], None
        values = {field: [value] for field, value in fields.items()}
        if story_review and "Э" in fields:
            emotions = emotion_values(fields["Э"], named_only=True)
            if emotions:
                values["Э"] = emotions
            else:
                values.pop("Э")
                if len(fields["Э"]) <= 160:
                    draft.observations["Э"] = fields["Э"]
        if not apply_labeled(draft, values):
            return (
                "Уточните, относится ли ситуация к текущему эпизоду, или выберите правку С.",
                None,
            )
        return None, None
    clarification = state.clarification
    field = draft.edit_field or (clarification.field if clarification else draft.next_field)
    if (draft.review and not (draft.edit_field or clarification)) or field is None:
        return "Выберите поле для правки или передайте размеченные поля.", None
    if story_review and field == "Э" and (emotions := emotion_values(text, named_only=True)):
        if not draft.put("Э", emotions):
            return "Сократите список эмоций.", None
        draft.edit_field = None
        return "Записано в поле «Эмоции» — " + " • ".join(emotions), None
    return None, field


def reply_for(state, notice=None, mode=None, *, free_text_review=False, prompt_dialogue=False):
    if state.saving:
        text = (
            "Результат сохранения неизвестен."
            if state.saving.uncertain
            else "Результат сохранения уточняется."
        )
        return text, [("Проверить запись", "status")]
    draft = state.draft
    if not draft and state.proposed_start and not state.ordinary_input:
        return "Оформить этот рассказ как СМЭР-запись?", [
            ("Оформить", "start_yes"),
            ("Отмена", "start_no"),
        ]
    if not draft:
        intro = (
            "Учебный дневник СМЭР. Опишите вымышленную ситуацию своими словами."
            if free_text_review
            else "Учебный дневник СМЭР. Используйте согласованные вымышленные реплики."
        )
        text = notice or {
            "saved": "Запись сохранена.",
            "cancelled": "Черновик отменён.",
        }.get(state.last_result, intro)
        if state.ordinary_input:
            return text, [
                ("Повторить обработку", "continue"),
                ("Отказаться от реплики", "discard"),
            ]
        actions = [("Новая запись", "new"), ("Статус", "status")]
        if prompt_dialogue and free_text_review:
            actions.insert(1, ("Как это работает", "onboarding_help"))
        return text, actions
    if mode == "cancel":
        preview = card_preview(draft) if prompt_dialogue else draft.snapshot()
        return (
            "Отменить текущий черновик?\n\n" + preview,
            [("Подтвердить отмену", "cancel_yes"), ("Вернуться", "view")],
        )
    if prompt_dialogue:
        return prompt_reply(state, notice)
    actions = [("Отменить запись", "cancel"), ("Показать карточку", "view")]
    if state.ordinary_input:
        actions += [("Повторить обработку", "continue"), ("Отказаться от реплики", "discard")]
    if state.clarification and not state.ordinary_input and not draft.conflicts:
        question = state.clarification
        if question.quote:
            actions.extend([("Подтвердить", "quote_yes"), ("Пропустить фрагмент", "quote_no")])
        elif question.field != "С":
            actions.append(("Пропустить", "skip"))
        parts = [
            notice,
            draft.snapshot() if draft.fields else None,
            clarification_text(question, draft.observations.get(question.field)),
        ]
        return "\n\n".join(filter(None, dict.fromkeys(parts))), actions
    if draft.edit_field:
        if state.ordinary_input:
            actions.append(("Внести принятую реплику в это поле", "use_input"))
        return (
            "\n\n".join(filter(None, [notice, f"Введите новое значение поля {draft.edit_field}."])),
            actions + [("Вернуться к карточке", "view")],
        )
    if draft.review or draft.next_field is None or draft.conflicts:
        draft.review = True
        text = [notice, draft.snapshot()]
        if draft.conflicts:
            field, values = next(iter(draft.conflicts.items()))
            text.append(
                f"Заменить текущее значение поля {field} на предложенное?\n" + " • ".join(values)
            )
            actions.extend(
                [
                    (f"Принять {field}", f"accept_{FIELDS.index(field)}"),
                    (f"Оставить {field}", f"keep_{FIELDS.index(field)}"),
                ]
            )
        actions += [(f"Правка {field}", f"edit_{FIELDS.index(field)}") for field in FIELDS]
        if draft.needs_fields_review and not state.ordinary_input and not state.clarification:
            actions.insert(0, ("Подтвердить прежние поля", "review_fields"))
            text.insert(0, "Проверьте значения из прежней версии черновика.")
        if (
            draft.has_situation
            and not draft.needs_fields_review
            and not state.ordinary_input
            and not draft.conflicts
            and not state.clarification
        ):
            actions.insert(0, ("Сохранить", "save"))
        if not draft.has_situation and notice != QUESTIONS["С"]:
            text.append(QUESTIONS["С"])
        return "\n\n".join(filter(None, text)), actions
    field = draft.next_field
    if field != "С":
        actions.append(("Пропустить", "skip"))
    question = QUESTIONS[field]
    if observation := draft.observations.get(field):
        question = f"Вы упомянули «{observation}». {question}"
    if notice == question:
        notice = None
    return "\n\n".join(filter(None, [notice, question])), actions


def prompt_reply(state, notice):
    draft = state.draft
    if draft.review:
        actions = [("Изменить", "editor"), ("Отменить", "cancel")]
        if not draft.complete and not state.ordinary_input:
            actions.insert(1, ("Вернуться к диалогу", "resume_dialogue"))
        if draft.needs_fields_review:
            notice = "Проверьте прежние поля. Откройте «Изменить» и примените проверенные значения."
        elif draft.has_situation and not draft.conflicts and not state.clarification:
            actions.insert(0, ("Сохранить", "save"))
        else:
            notice = "Добавьте ситуацию, чтобы сохранить карточку."
        return "\n\n".join(filter(None, [notice, card_preview(draft)])), actions

    actions = [("Отменить запись", "cancel")]
    if state.ordinary_input:
        actions[:0] = [("Повторить обработку", "continue"), ("Отказаться от реплики", "discard")]
        text = notice or "Есть необработанная реплика. Повторите обработку или откажитесь от неё."
        return text, actions

    actions.insert(0, ("К итогу", "finish_dialogue"))
    if state.clarification and state.clarification.quote:
        if state.clarification.field == "М":
            text = f"«{state.clarification.quote}» — эта мысль возникла у вас в тот момент?"
        else:
            text = clarification_text(state.clarification)
        actions[:0] = [("Подтвердить", "quote_yes"), ("Пропустить фрагмент", "quote_no")]
    elif draft.dialogue_question and draft.dialogue_question_verified:
        text = draft.dialogue_question
        if (
            draft.clarification_attempted
            and draft.clarification_attempted != "С"
            and draft.dialogue_field == draft.clarification_attempted
        ):
            actions.insert(1, ("Пропустить поле", "skip"))
    elif draft.fields and draft.next_field:
        if (
            draft.dialogue_field not in FIELDS
            or draft.dialogue_field in draft.fields
            or draft.dialogue_field in draft.skipped
        ):
            draft.dialogue_field = draft.next_field
        text = QUESTIONS[draft.dialogue_field]
    else:
        text = "Какую ситуацию вы хотите разобрать? Можно рассказать всё одним сообщением."
    return "\n\n".join(filter(None, dict.fromkeys([notice, text]))), actions
