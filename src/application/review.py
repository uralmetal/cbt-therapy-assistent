import re
from functools import cache

from pymorphy3 import MorphAnalyzer

from src.domain.dialogue import FIELDS, QUESTIONS, Draft, Span, clearly_ambiguous
from src.domain.review import Clarification, QuotedValue

YES = {
    "да",
    "да, именно это",
    "верно",
    "это моя мысль",
    "да, это моя мысль",
    "оформи",
    "да, оформи",
}
NO = {"нет", "не надо", "не оформляй"}

_QUOTATION = re.compile(r'«[^»]+»|[„“][^“”]+[“”]|"[^"]+"')
_ADDRESSED_IMPERATIVE = re.compile(
    r"^(?:ты|вы)\b[^.!?;\n]*\bне\s+[а-яё]+(?:й|йте|ь|ьте)\b", re.IGNORECASE
)
_OWN_EXPERIENCE = re.compile(
    r"^(?:(?:вчера|сегодня|тогда|сначала|сразу|затем|потом|в (?:тот|этот) момент)\s+)*"
    r"(?:(?:после|до|во время)\s+(?:[а-яё-]+\s+){1,6}|(?:в|около)\s+\d{1,2}:\d{2}\s+)?"
    r"(?:я|мне|меня|у меня|мною)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[а-яё]+(?:-[а-яё]+)*", re.IGNORECASE)
_NON_ACTUAL = re.compile(r"\b(?:бы|б|если|представим|допустим|гипотетически)\b", re.IGNORECASE)
_INFERRED_EVENT = re.compile(
    r"\b(?:специально|нарочно|намеренно|назло|хотел[аи]?|проигнорировал[аи]?|"
    r"унизил[аи]?|манипулировал[аи]?|подставил[аи]?)\b",
    re.IGNORECASE,
)
_INTENTION_VERBS = frozenset(
    {"желать", "мочь", "намереваться", "планировать", "собираться", "хотеть"}
)
_BODY_PARTS = frozenset(
    {
        "грудь",
        "горло",
        "голова",
        "живот",
        "кисть",
        "колено",
        "ладонь",
        "лицо",
        "нога",
        "палец",
        "плечо",
        "пульс",
        "рука",
        "сердце",
        "спина",
        "шея",
        "челюсть",
    }
)
_SECTION = re.compile(
    r"(?<!\w)(?:(?P<s>с(?=\s*:)|(?:у меня произошла следующая )?ситуация|"
    r"случилась такая ситуация)|"
    r"(?P<m>м(?=\s*:)|(?:мои |моя )?мысл(?:и|ь)(?: в (?:этот|тот) момент)?)|"
    r"(?P<e>э(?=\s*:)|(?:мои |моя )?эмоци(?:и|я)|мои чувства)|"
    r"(?P<r>р(?=\s*:)|(?:мои |моя )?реакци(?:и|я)|мои действия))"
    r"\s*(?:(?:были такими|была такой|такие|такая)\s*)?[:—–-]",
    re.IGNORECASE,
)
_SECTION_FIELDS = dict(zip(("s", "m", "e", "r"), FIELDS, strict=True))
_INLINE_LABEL = re.compile(r"[смэр]\s*:", re.IGNORECASE)
_GENERIC_FEELING = re.compile(
    r"\b(?:ужасно|плохо|нехорошо|нормально|странно|неприятно|тяжело)\b", re.IGNORECASE
)
_FEELING_REPORT = re.compile(
    r"\b(?:я\s+)?(?:по)?чувствовал[аи]?\s+себя\s+" + _GENERIC_FEELING.pattern,
    re.IGNORECASE,
)
_EMOTION_PREFIX = re.compile(
    r"^\s*(?:(?:я\s+)?(?:испыт\w+|(?:по)?чувств\w+|ощут\w+)"
    r"(?:\s+себя)?|(?:мои\s+)?эмоции|мне|это(?:\s+чувство)?|чувство)\s*[:—–-]?\s+",
    re.IGNORECASE,
)
_DIRECT_EMOTION_ANSWER = re.compile(
    r"(?:(?:вчера|сегодня|тогда|сначала|сразу|затем|потом|неожиданно|"
    r"в (?:тот|этот) момент|после разговора(?: с коллегой)?|в \d{1,2}:\d{2})\s+)*"
    r"(?:я\s+)?(?:неожиданно\s+)?(?:испытал[аи]?|испытывал[аи]?|"
    r"(?:по)?чувствовал[аи]?|ощутил[аи]?|заметил[аи]?)\s*(?:[—–-]\s*)?(?P<value>.+)",
    re.IGNORECASE,
)
_EMOTION_EDIT = re.compile(
    r"^\s*(?:исправ\w+|поправ\w+|замени\w+|измени\w+)\s+(?:поле\s+)?"
    r"эмоци(?:ю|и|я|й)\s*[:—–-]\s*(?P<value>.+)$|"
    r"^(?P<before>.+?)[.!]\s*(?:разбери\s+(?:эту|это)\s+фразу\s+и\s+)?"
    r"(?:исправ\w+|поправ\w+|измени\w+)\s+эмоци(?:ю|и)[.!]?$",
    re.IGNORECASE | re.DOTALL,
)
_EMOTION_TERM = re.compile(
    r"(?:(?:сильн\w*|л[её]гк\w*|глубок\w*|небольш\w*)\s+)?"
    r"(?:стыд(?:а|ом|е|у)?|обид(?:а|у|е|ой|ы|ою)|тревог\w*|тревожн\w*|"
    r"страх(?:а|ом|е|у)?|страшно|злост\w*|"
    r"зол|зла|сердит\w*|раздраж\w*|досад\w*|вин[аыуое]|виноват\w*|"
    r"груст\w*|печал\w*|радост\w*|счаст\w*|восторг\w*|"
    r"паник\w*|испуг\w*|удивлен\w*|удивлён\w*|растерян\w*|"
    r"отвращен\w*|неприязн\w*|завист\w*|ревност\w*|"
    r"разочарован\w*|гореч\w*|бессили\w*|отчаяни\w*|"
    r"облегчен\w*|облегчён\w*|спокойств\w*|благодарност\w*|"
    r"смущен\w*|смущён\w*|волнени\w*|неловк\w*|воодушевлен\w*|умиротвор\w*)",
    re.IGNORECASE,
)
_DIRECT_EMOTION = re.compile(
    r"^(?:(?:я\s+)?(?:зол|зла|сердит\w*|раздраж[её]н\w*|расстроен\w*)\b|"
    r"(?:я\s+)?(?:испыт\w+|(?:по)?чувств\w+)\s+)",
    re.IGNORECASE,
)
_THOUGHT_QUALIFIER = re.compile(
    r"(?:^|[.!?]\s*)(?:наверное|вероятно|возможно|видимо|может быть)\s*,\s*$",
    re.IGNORECASE,
)
_DIRECT_THOUGHT = re.compile(
    r"^(?:(?:наверное|вероятно|возможно|видимо|может быть)\s*,\s*)?"
    r"(?:(?:я|мне|меня|мой|моя|моё|это|вс[её]|снова|прид[её]тся|надо|нужно|"
    r"нельзя|можно|как|что|почему|зачем)\b|(?:он|она) считает меня\b|"
    r"(?:не\s+)?[а-яё]+(?:аю|ею|яю|юсь|усь)[.!?]*$)",
    re.IGNORECASE,
)
_THOUGHT_INTRO = r"я\s+подумал[аи]?|мне\s+(?:показалось|пришло в голову)"
_THOUGHT_ATTRIBUTION = r"моя мысль|мои мысли|подумал[аи]? я|я подумал[аи]?"
_THOUGHT_STANCE = re.compile(
    r"^(?:(?:я\s+)?(?:думаю|решил[аи]?|не уверен[а]?|сомневаюсь)|"
    r"мне (?:кажется|показалось))\b",
    re.IGNORECASE,
)
_MISSING_THOUGHT = re.compile(
    r"^(?:я\s+)?(?:ничего\s+не\s+(?:думал|подумал|вспомнил)[аи]?|"
    r"не\s+(?:думал|подумал)[аи]?\b|(?:мыслей|мысли)\s+не\s+было\b)",
    re.IGNORECASE,
)
_COMPLEX_DIRECT_SCOPE = re.compile(
    r"[;\n—–]|(?<!\d):|:(?!\d)|\b(?:будто|дескать|якобы)\b", re.IGNORECASE
)
_DEPENDENT_STATEMENT = re.compile(r"\S,?\s+(?:что|как)\s+", re.IGNORECASE)
_REACTION_BOUNDARIES = re.compile(r"[,!?\.]")
_THOUGHT_REITERATION = re.compile(
    r"^я\s+(?:же\s+(?:уже\s+)?|уже\s+)(?:писал[аи]?|написал[аи]?|сказал[аи]?)\s*,\s*что\s+",
    re.IGNORECASE,
)
_LABEL = {"С": "Ситуация", "М": "Мысли", "Э": "Эмоции", "Р": "Реакции"}
_REASONS = {
    "interpretation": "Здесь есть оценка ситуации. Что конкретно вы увидели или услышали?",
    "author": "Пока неясно, чьи это слова. Какая мысль возникла у вас?",
    "mixed": "В этой фразе смешались разные части эпизода.",
}
_OWN_ANSWER = {
    "С": "Какое одно событие вы хотите разобрать? Опишите, что произошло.",
    "М": "Какая мысль или образ возникли у вас в тот момент? Напишите своими словами.",
    "Э": "Что вы сами почувствовали в тот момент? Назовите только свои эмоции.",
    "Р": "Что именно сделали или ощутили вы сами? Опишите свою реакцию целиком.",
}


def emotion_edit_value(text):
    match = _EMOTION_EDIT.fullmatch(text)
    return (match["value"] or match["before"]).strip() if match else None


def emotion_values(text, *, named_only=False):
    """Keep verbatim emotion names from a short value or a simple explicit list."""
    text = text.strip(" .!?«»")
    while (body := _EMOTION_PREFIX.sub("", text, count=1)) != text:
        text = body.strip()
    if not text or re.search(r"\b(?:не испытывал|не чувствовал|не|ни)\b", text, re.IGNORECASE):
        return []
    parts = [part.strip() for part in re.split(r"\s*(?:[,;•]|\bи\b)\s*", text) if part.strip()]
    if parts and all(_is_emotion_value(part) for part in parts):
        return parts
    if named_only or not parts:
        return []
    if all(_is_emotion_value(part) or _abstract_noun_phrase(part) for part in parts):
        return parts
    return []


@cache
def _morphology():
    return MorphAnalyzer(lang="ru")


def _abstract_noun_phrase(text):
    words = text.split()
    if not 0 < len(words) <= 4 or any(not _WORD.fullmatch(word) for word in words):
        return False
    morph = _morphology()
    *modifiers, head = [morph.parse(word.casefold())[0] for word in words]
    return (
        head.tag.POS == "NOUN"
        and head.tag.animacy == "inan"
        and head.normal_form.endswith(("ость", "ение", "ание", "ство", "ция", "ия", "ье"))
        and all(part.tag.POS in {"ADJF", "ADVB"} for part in modifiers)
    )


def _actual_reaction(text):
    own_subject = _OWN_EXPERIENCE.match(text)
    body = text[own_subject.end() :] if own_subject else text
    morph = _morphology()
    body_subject = False
    for word in _WORD.findall(body.casefold()):
        parsed = morph.parse(word)[0]
        part = parsed.tag
        if part.POS == "VERB":
            return bool(
                morph.word_is_known(word)
                and parsed.normal_form not in _INTENTION_VERBS
                and part.mood == "indc"
                and (
                    part.tense == "past"
                    or part.tense == "pres"
                    and (body_subject or part.person == "1per")
                )
            )
        if part.POS == "NPRO":
            return False
        if part.POS == "NOUN" and part.animacy == "anim":
            return False
        if part.POS == "NOUN" and part.case == "nomn":
            if parsed.normal_form not in _BODY_PARTS:
                return False
            body_subject = True
        elif part.POS == "NOUN" and parsed.normal_form in _BODY_PARTS:
            body_subject = True
    return body_subject


def _is_emotion_value(text):
    if _EMOTION_TERM.fullmatch(text):
        return True
    name, separator, target = text.partition(" на ")
    if not separator:
        name, separator, target = text.partition(" за ")
    return bool(
        separator
        and _EMOTION_TERM.fullmatch(name)
        and re.fullmatch(
            r"(?:себя|себе|него|не[её]|них|меня|тебя|нем|нём|ней)", target, re.IGNORECASE
        )
    )


def clarification_text(item, observation=None):
    if item.quote:
        return f"Отнести вашу фразу «{item.quote}» к полю «{_LABEL[item.field]}»?"
    if item.reason == "interpretation" and item.field == "С":
        return _REASONS["interpretation"]
    if item.reason == "author" and item.field == "М":
        return _REASONS["author"]
    if item.reason in {"author", "scope"}:
        return _OWN_ANSWER[item.field]
    if item.reason == "mixed":
        return _REASONS["mixed"] + " " + QUESTIONS[item.field]
    if observation:
        return f"Вы упомянули «{observation}». {QUESTIONS[item.field]}"
    return QUESTIONS[item.field]


def _unique_start(source, quote):
    start = source.find(quote)
    if start < 0 or source.find(quote, start + 1) >= 0:
        return None
    return start


def _quote_span(source, value):
    normalized = value.quote.casefold().strip(" .!?")
    if not normalized or normalized in YES | NO or clearly_ambiguous(value.quote, value.field):
        return
    if isinstance(value, QuotedValue):
        context_start = _unique_start(source, value.context_quote)
        relative_start = _unique_start(value.context_quote, value.quote)
        owner = "not_applicable" if value.field == "С" else "self"
        if (
            context_start is None
            or relative_start is None
            or value.owner != owner
            or value.assertion != "asserted"
        ):
            return
        start = context_start + relative_start
    else:
        start = _unique_start(source, value.quote)
        if start is None:
            return None
    end = start + len(value.quote)
    if (start > 0 and source[start - 1].isalnum() and source[start].isalnum()) or (
        end < len(source) and source[end - 1].isalnum() and source[end].isalnum()
    ):
        return None
    return Span(field=value.field, start=start, end=end, quote=value.quote)


def thought_confirmation(text):
    quote = _THOUGHT_REITERATION.sub("", text).strip()
    if (
        not 0 < len(quote) <= 160
        or not re.fullmatch(r"[^.!?:;\n]+[.!]?", quote)
        or _SECTION.search(quote)
        or not _DIRECT_THOUGHT.match(quote)
        or _COMPLEX_DIRECT_SCOPE.search(quote)
        or _MISSING_THOUGHT.match(quote)
        or _GENERIC_FEELING.fullmatch(quote.rstrip(".!"))
        or _is_emotional_sentence(quote)
        or emotion_values(quote, named_only=True)
    ):
        return None
    candidate = Clarification(field="М", reason="mixed", quote=quote)
    return candidate if _quote_span(text, candidate) else None


def _section_for(start, end, sections):
    """Return the active heading, or an empty string when the excerpt crosses a heading."""
    matching = None
    for section in sections:
        if section.start() >= end:
            break
        if start < section.end():
            return ""
        matching = _SECTION_FIELDS[section.lastgroup]
    return matching


def _sections(source):
    quoted = [match.span() for match in _QUOTATION.finditer(source)]
    headings = [
        match
        for match in _SECTION.finditer(source)
        if not any(start <= match.start() < end for start, end in quoted)
    ]
    complete_form = (
        len(headings) == len(FIELDS)
        and {match.lastgroup for match in headings} == _SECTION_FIELDS.keys()
        and not source[: headings[0].start()].strip()
    )
    sections = []
    for match in headings:
        prefix = source[: match.start()]
        separate_slot = not re.search(r"(?:[:—–]|\b(?:что|будто))\s*$", prefix, re.IGNORECASE)
        if (
            not prefix.strip()
            or re.search(r"[.!?;\n]\s*$", prefix)
            or (
                separate_slot
                and (
                    complete_form
                    or (
                        sections
                        and _INLINE_LABEL.fullmatch(match.group().strip())
                        and _INLINE_LABEL.fullmatch(sections[-1].group().strip())
                    )
                )
            )
            or (
                sections
                and sections[-1].lastgroup == "e"
                and _direct_emotions(source[sections[-1].end() : match.start()])
            )
        ):
            sections.append(match)
    return sections


def _source_scope(source, start, sections):
    scope_start = 0
    for section in sections:
        if section.start() > start:
            return source[scope_start : section.start()], scope_start
        scope_start = section.end()
    return source[scope_start:], scope_start


def _direct_emotions(scope):
    scope = scope.strip(" .!?\r\n\t")
    if _NON_ACTUAL.search(scope):
        return []
    if report := _DIRECT_EMOTION_ANSWER.fullmatch(scope):
        scope = report["value"]
    # This is a whole answer or one explicitly delimited slot, not a quoted substring.
    if any(mark in scope for mark in '\n:«»„“”"—–'):
        return []
    return emotion_values(scope)


def _allows_value(source, span, sections):
    original_scope, scope_start = _source_scope(source, span.start, sections)
    scope = original_scope.strip()
    whole_scope = span.quote.strip(" .!?\t\r\n") == scope.strip(" .!?\t\r\n")
    if span.field == "Э":
        if scope.endswith("?"):
            return False
        names = emotion_values(span.quote)
        return bool(names) and all(name in _direct_emotions(scope) for name in names)
    if span.field == "С":
        return _allows_situation(source, span, original_scope, scope_start, whole_scope)
    if span.field == "М":
        return _allows_thought(source, span, sections, scope, whole_scope)
    declared = _section_for(span.start, span.end, sections) == "Р"
    value = span.quote.strip(" .!?")
    if scope.endswith("?") or _NON_ACTUAL.search(scope):
        return False
    if declared and not whole_scope and not _QUOTATION.search(scope):
        entries = [part.strip() for part in re.split(r"[.;!?\n]+", scope)]
        if value in entries:
            scope = value
            whole_scope = True
    if (
        _COMPLEX_DIRECT_SCOPE.search(scope)
        or _DEPENDENT_STATEMENT.search(scope)
        or _REACTION_BOUNDARIES.search(scope.strip(" .!?"))
        or _QUOTATION.search(scope)
        or _is_emotional_sentence(scope)
    ):
        return False
    if whole_scope:
        return bool(_actual_reaction(scope) or (declared and _ADDRESSED_IMPERATIVE.match(scope)))
    return bool(
        _actual_reaction(scope)
        and re.fullmatch(r"я\s+" + re.escape(value), scope.strip(" .!?"), re.IGNORECASE)
    )


def _allows_situation(source, span, scope, scope_start, whole_scope):
    if any(match.start() <= span.start < match.end() for match in _QUOTATION.finditer(source)):
        return False
    statement = scope.rstrip()
    if not whole_scope:
        value = span.quote.strip(" .!?\r\n\t")
        for match in re.finditer(r"\S[^.!?\n]*[.!?]?", scope):
            clause = match.group().strip(" .!?")
            if scope_start + match.start() == span.start and (
                clause == value or clause.startswith(value + ",")
            ):
                statement = match.group().rstrip()
                break
        else:
            return False
    outside_quotes = _QUOTATION.sub("", statement)
    return not (
        statement.endswith("?")
        or _NON_ACTUAL.search(outside_quotes)
        or _INFERRED_EVENT.search(outside_quotes)
    )


def _allows_thought(source, span, sections, scope, whole_scope):
    value = span.quote.strip(" .!?")
    if _MISSING_THOUGHT.match(value):
        return False
    words = re.escape(value)
    if re.fullmatch(
        rf"(?:{_THOUGHT_INTRO})(?:\s*[:,—–]\s*|,?\s+что\s+)"
        rf"[«„“\"]?{words}[»“”\"]?[.!?]*|"
        rf"[«„“\"]{words}[»“”\"]\s*[,—– -]+(?:{_THOUGHT_ATTRIBUTION})[.!?]*",
        scope,
        re.IGNORECASE,
    ):
        return True
    if _THOUGHT_REITERATION.match(scope):
        return bool(
            _DIRECT_THOUGHT.match(value)
            and _THOUGHT_REITERATION.sub("", scope).strip(" .!?") == value
        )
    declared = _section_for(span.start, span.end, sections) == "М"
    if declared and _QUOTATION.fullmatch(scope.strip(" .!?")):
        return value.strip('«»„“”"') == scope.strip(' .!?«»„“”"')
    if _COMPLEX_DIRECT_SCOPE.search(scope) or _QUOTATION.search(scope):
        return False
    if whole_scope:
        return not _DEPENDENT_STATEMENT.search(scope) or bool(_THOUGHT_STANCE.match(scope))
    return any(
        (declared or _DIRECT_THOUGHT.match(sentence))
        and not _MISSING_THOUGHT.match(sentence)
        and (not _DEPENDENT_STATEMENT.search(sentence) or _THOUGHT_STANCE.match(sentence))
        and (
            sentence == value
            or (_THOUGHT_QUALIFIER.search(source[: span.start]) and sentence.endswith(value))
        )
        for sentence in (match.group().strip() for match in re.finditer(r"[^.!?\n]+", scope))
    )


def _emotion_in_thought_slot(source, span, sections):
    scope, _ = _source_scope(source, span.start, sections)
    return (
        _section_for(span.start, span.end, sections) == "М"
        and not _COMPLEX_DIRECT_SCOPE.search(scope.strip())
        and not _QUOTATION.search(scope)
        and span.quote.strip(" .!?") in (item.strip() for item in re.split(r"[.!?]", scope))
    )


def _overlaps(span, occupied):
    return any(span.start < end and span.end > start for start, end in occupied)


def _is_emotional_sentence(quote):
    return bool(
        _DIRECT_EMOTION.match(quote.strip())
        and not re.search(r"\b(?:по)?чувствовал[аи]?\s*,?\s+что\b", quote, re.IGNORECASE)
    )


def _thought_values(source, spans):
    thoughts = []
    for span in spans:
        lead = _THOUGHT_QUALIFIER.search(source[: span.start])
        start = lead.start() if lead else span.start
        text = source[start : span.end].lstrip(" .!?")
        thoughts.append((start, text))
    return list(dict.fromkeys(value for _, value in sorted(thoughts)))


def _observe(updated, field, quote, noticed):
    quote = quote.strip(" .!?")
    if quote and len(quote) <= 160 and field not in updated.fields:
        updated.observations.setdefault(field, quote)
        noticed.setdefault(field, quote)


def apply_story(draft, source, result, field, *, edit):
    """Apply grounded values for the active question and explicitly headed fields."""
    updated = draft.model_copy(deep=True)
    sections = _sections(source)
    values = {}
    occupied = []
    noticed = {}
    rejected = None
    emotion_correction = None
    primary = field or "С"
    if not edit and primary != "Э" and (feeling := _FEELING_REPORT.search(source)):
        _observe(updated, "Э", feeling.group(), noticed)
    for value in result.values:
        span = _quote_span(source, value)
        section = _section_for(span.start, span.end, sections) if span else None
        if not span or _overlaps(span, occupied) or section not in {None, value.field}:
            if value.field == primary or section == value.field:
                rejected = rejected or value.field
            continue
        if value.field == "М" and _is_emotional_sentence(span.quote):
            if not edit and _emotion_in_thought_slot(source, span, sections):
                emotion_correction = span.quote
            else:
                _observe(updated, "Э", span.quote, noticed)
            continue
        if value.field != primary and (edit or section != value.field):
            if not edit and _allows_value(source, span, sections):
                _observe(updated, value.field, span.quote, noticed)
            continue
        if not _allows_value(source, span, sections):
            if value.field == primary:
                rejected = primary
            continue
        occupied.append((span.start, span.end))
        values.setdefault(value.field, []).append(span)

    if not edit:
        for observation in result.observations:
            span = _quote_span(source, observation)
            if observation.field != primary and span and _allows_value(source, span, sections):
                _observe(updated, observation.field, observation.quote, noticed)

    for target, spans in values.items():
        spans.sort(key=lambda span: span.start)
        if target == "М":
            extracts = _thought_values(source, spans)
        elif target == "Э":
            extracts = [emotion for span in spans for emotion in emotion_values(span.quote)]
        else:
            extracts = [span.quote for span in spans]
        proposal = Draft(episode=draft.episode)
        if not proposal.put(target, extracts):
            rejected = rejected or target
        elif target in updated.fields and target != field:
            if updated.fields[target] != extracts:
                updated.conflicts[target] = extracts
        else:
            if not edit and target in updated.fields:
                extracts = [*updated.fields[target], *extracts]
            if not updated.put(target, extracts):
                rejected = rejected or target
        if target in updated.fields:
            updated.observations.pop(target, None)

    question = result.clarification
    if (
        question
        and question.field == "М"
        and question.quote
        and _is_emotional_sentence(question.quote)
    ):
        span = _quote_span(source, question)
        if span and not edit and _emotion_in_thought_slot(source, span, sections):
            emotion_correction = question.quote
        question = None
    if emotion_correction:
        question = Clarification(field="Э", reason="mixed", quote=emotion_correction)
    if question and (
        (edit and question.field != field)
        or question.field in updated.conflicts
        or (question.reason == "missing" and question.field in updated.fields)
    ):
        question = None
    if question and question.quote:
        span = _quote_span(source, question)
        if (
            question.reason != "mixed"
            or span is None
            or len(question.quote) > 160
            or _overlaps(span, occupied)
            or (
                not emotion_correction
                and not _allows_value(source, span, sections)
                and not (
                    question.field == "М"
                    and _DIRECT_THOUGHT.match(question.quote)
                    and source[: span.start].strip() == " ".join(updated.fields.get("С", []))
                    and not source[span.end :].strip()
                )
            )
            or (
                not emotion_correction
                and _section_for(span.start, span.end, sections) not in {None, question.field}
            )
            or question.quote in updated.fields.get(question.field, [])
            or (
                question.field == "Э"
                and not _is_emotional_sentence(question.quote)
                and not emotion_values(question.quote)
            )
        ):
            question = question.model_copy(update={"quote": None})
    if question and (
        (field is not None and question.field != field and not emotion_correction)
        or (question.field in values and not question.quote)
    ):
        question = None
    if question is None and rejected and rejected not in updated.fields:
        reason = "scope"
        if rejected == "С" and _INFERRED_EVENT.search(_QUOTATION.sub("", source)):
            reason = "interpretation"
        question = Clarification(field=rejected, reason=reason)
    if question is None and field is not None and field not in values:
        question = Clarification(field=field, reason="missing")
    if question is None and field is None and updated.next_field:
        question = Clarification(field=updated.next_field, reason="missing")

    if field is None or updated.fields.get(field) != draft.fields.get(field):
        updated.edit_field = None
    if question and field is None and updated.fields:
        updated.review = False
    notice = None
    noticed = {label: quote for label, quote in noticed.items() if label not in updated.fields}
    if field and updated.fields.get(field) != draft.fields.get(field) and updated.next_field:
        notice = f"Записано в поле «{_LABEL[field]}» — " + " • ".join(updated.fields[field])
    if noticed:
        fragments = ", ".join(
            f"«{quote}» ({_observation_label(label, quote)})" for label, quote in noticed.items()
        )
        observation = f"В реплике также есть {fragments}. Пока оставлю это вне карточки."
        notice = "\n\n".join(filter(None, [notice, observation]))
    return updated, question, notice


def _observation_label(field, quote):
    if field == "Э" and (_FEELING_REPORT.search(quote) or _GENERIC_FEELING.fullmatch(quote)):
        return "общее описание переживания"
    return _LABEL[field].lower()


def apply_confirmed_quote(draft, clarification):
    if not clarification or not clarification.quote:
        return False
    field = clarification.field
    additions = emotion_values(clarification.quote) if field == "Э" else [clarification.quote]
    if not additions and field == "Э" and _is_emotional_sentence(clarification.quote):
        additions = [clarification.quote]
    if not additions:
        return False
    return draft.put(field, [*draft.fields.get(field, []), *additions])
