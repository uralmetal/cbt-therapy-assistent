import re
from itertools import pairwise

from src.domain.dialogue import FIELDS, QUESTIONS, Draft, Span, clearly_ambiguous
from src.domain.review import Clarification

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
_REPORTED = re.compile(
    r"\b(?:сказал[аи]?|написал[аи]?|ответил[аи]?|сообщил[аи]?|прошептал[аи]?|"
    r"пробормотал[аи]?|воскликнул[аи]?|крикнул[аи]?|произн[её]с(?:ла|ли)?)\b",
    re.IGNORECASE,
)
_INDIRECT_SPEECH = re.compile(r"(?:\s*,?\s+что|\s*[:—–])\s*$", re.IGNORECASE)
_OWN_QUOTE_PREFIX = {
    "М": r"я\s+подумал[аи]?|мне\s+(?:показалось|пришло в голову)",
    "Э": r"я\s+(?:испытал[аи]?|(?:по)?чувствовал[аи]?)",
    "Р": r"я\s+(?:сделал[аи]?|отреагировал[аи]?)",
}
_OWN_QUOTE_SUFFIX = {
    "М": r"моя мысль|мои мысли|подумал[аи]? я|я подумал[аи]?",
    "Э": r"моя эмоция|мои эмоции|почувствовал[аи]? я",
    "Р": r"моя реакция|мои реакции|отреагировал[аи]? я",
}
_OTHER_ACTOR = re.compile(
    r"^\s*(?:(?:а|но|и)\s+)?(?:(?:мой|моя|наш|наша|этот|эта)\s+)?"
    r"(?:он|она|они|вы|ты|друг|подруга|коллег[аи]|сосед[аи]?|начальник|начальница|"
    r"собеседник|водитель|прохожий|мама|папа)\b",
    re.IGNORECASE,
)
_DROPPED_NEGATION = re.compile(r"\b(?:не\s+(?!только\b)|ни\s+)(?:[\w-]+\s+){0,2}$", re.IGNORECASE)
_NEGATED_EMOTION_PREDICATE = re.compile(
    r"\bне\s+(?:(?:по)?чувствовал|испытал|испытывал|ощутил|ощущал)[аи]?\s*$",
    re.IGNORECASE,
)
_ADDRESSED_IMPERATIVE = re.compile(
    r"^(?:ты|вы)\b[^.!?;\n]*\bне\s+[а-яё]+(?:й|йте|ь|ьте)\b", re.IGNORECASE
)
_EXPERIENCE_LEAD = re.compile(
    r"(?:(?:вчера|сегодня|тогда|сначала|сразу|затем|потом|просто|вдруг|"
    r"в тот момент|в этот момент|по итогу|я|мне|меня|у меня|мною|себя|"
    r"(?:по)?чувствовал[аи]?|испыт(?:ал|ывал)[аи]?|ощутил[аи]?|решил[аи]?|"
    r"было|стало|возникл[аио]?|чувство|и)\s+)*",
    re.IGNORECASE,
)
_OWN_EXPERIENCE = re.compile(
    r"^(?:(?:вчера|сегодня|тогда|сначала|сразу|затем|потом|в (?:тот|этот) момент)\s+)*"
    r"(?:(?:после|до|во время)\s+(?:[а-яё-]+\s+){1,6}|(?:в|около)\s+\d{1,2}:\d{2}\s+)?"
    r"(?:я|мне|меня|у меня|мною)\b",
    re.IGNORECASE,
)
_JOINED_CLAUSE = re.compile(r",|\s+(?:и|но|а|затем|потом)\s+", re.IGNORECASE)
_DEPENDENT_CLAUSE = re.compile(r"\b(?:что|будто|как)\b", re.IGNORECASE)
_ATTRIBUTION_BOUNDARY = re.compile(r"(?<!\d):|:(?!\d)|[—–]|(?<=\s)-|-(?=\s)")
# A general past-tense suffix is not enough to distinguish a predicate from a name.
_IMPLICIT_ACTION = re.compile(
    r"^(?:не\s+)?(?:(?:сел|встал|сжал|разжал|проверил|посмотрел|замолчал|"
    r"заплакал|выдохнул|вздохнул|ответил|вытер|почувствовал|испытал|"
    r"покраснел|замер|пош[её]л|уш[её]л)[аио]?|[а-яё]{2,}л(?:ся|ась|ись|ось))\b",
    re.IGNORECASE,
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
_THOUGHT_SENTENCE = re.compile(
    r"^(?:(?:он|она|они)\s+(?:счита\w+|дума\w+)\s+(?:меня|обо мне|что я)\b|"
    r"я\s+подумал[аи]?\s*[:,])",
    re.IGNORECASE,
)
_THOUGHT_QUALIFIER = re.compile(
    r"(?:^|[.!?]\s*)(?:наверное|вероятно|возможно|видимо|может быть)\s*,\s*$",
    re.IGNORECASE,
)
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
    # Rare emotion names returned by the model are allowed as concise fragments.
    if all(
        not _GENERIC_FEELING.fullmatch(part)
        and bool(re.fullmatch(r"[а-яё-]+", part, re.IGNORECASE))
        for part in parts
    ):
        return parts
    return []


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
    if item.reason == "mixed":
        return _REASONS["mixed"] + " " + QUESTIONS[item.field]
    if observation:
        return f"Вы упомянули «{observation}». {QUESTIONS[item.field]}"
    return QUESTIONS[item.field]


def _quote_spans(source, value, *, confirm_standalone=False):
    normalized = value.quote.casefold().strip(" .!?")
    if not normalized or normalized in YES | NO or clearly_ambiguous(value.quote, value.field):
        return
    for match in re.finditer(re.escape(value.quote), source):
        start, end = match.span()
        if value.field != "С" and _reported_excerpt(
            source, start, end, value.field, confirm_standalone=confirm_standalone
        ):
            continue
        yield Span(field=value.field, start=start, end=end, quote=value.quote)


def thought_confirmation(text):
    quote = _THOUGHT_REITERATION.sub("", text).strip()
    if (
        not 0 < len(quote) <= 160
        or not re.fullmatch(r"[^.!?:;\n]+[.!]?", quote)
        or _SECTION.search(quote)
        or _REPORTED.search(quote)
        or _GENERIC_FEELING.fullmatch(quote.rstrip(".!"))
        or _is_emotional_sentence(quote)
        or emotion_values(quote, named_only=True)
    ):
        return None
    candidate = Clarification(field="М", reason="mixed", quote=quote)
    return candidate if next(_quote_spans(text, candidate, confirm_standalone=True), None) else None


def _matching_heading(prefix, field):
    heading = next(reversed(list(_SECTION.finditer(prefix))), None)
    return (
        heading
        and _SECTION_FIELDS[heading.lastgroup] == field
        and not prefix[heading.end() :].strip()
    )


def _owns_joined_experience(parts, field):
    owned = True
    for part in parts:
        text = _SECTION.split(part)[-1].strip()
        if _OWN_EXPERIENCE.match(text):
            owned = True
        elif text and not (
            _IMPLICIT_ACTION.match(text)
            or _EXPERIENCE_LEAD.fullmatch(text + " ")
            or (field == "Э" and emotion_values(text, named_only=True))
        ):
            owned = False
    return owned


def _owns_introduction(introduction, field):
    if _matching_heading(introduction, field):
        return True
    clause = _JOINED_CLAUSE.split(introduction)[-1].lstrip()
    return bool(_OWN_EXPERIENCE.match(clause) and not _DEPENDENT_CLAUSE.search(clause))


def _inside_other_speaker_clause(sentence, boundaries, field):
    """Keep a detached first-person clause attached to its introducing speaker."""
    quotations = [match.span() for match in _QUOTATION.finditer(sentence)]
    boundaries = [
        boundary
        for boundary in boundaries
        if not any(start <= boundary.start() < end for start, end in quotations)
    ]
    clause_start = 0
    for boundary, next_boundary in pairwise(boundaries):
        introduction = sentence[clause_start : boundary.end()]
        clause_start = boundary.end()
        if _owns_introduction(introduction, field):
            continue
        # A closed quotation ends its own speech without binding the following clause.
        if _QUOTATION.match(sentence[clause_start:].lstrip()):
            continue
        continuation = sentence[clause_start : next_boundary.start()]
        parts = (part.strip() for part in _JOINED_CLAUSE.split(continuation) if part.strip())
        if _REPORTED.search(introduction) or any(
            _OWN_EXPERIENCE.match(part)
            or _IMPLICIT_ACTION.match(part)
            or _EXPERIENCE_LEAD.fullmatch(part + " ")
            for part in parts
        ):
            return True
    return False


def _reported_excerpt(source, start, end, field, *, confirm_standalone=False):
    excerpt = source[start:end]
    sentence = re.split(r"[.!?;\n]", source[:start])[-1]
    boundaries = list(_ATTRIBUTION_BOUNDARY.finditer(sentence))
    introduction, clause = "", sentence
    if boundaries:
        if len(boundaries) > 1 and _inside_other_speaker_clause(sentence, boundaries, field):
            return True
        # Use the immediate introduction to validate a detached clause locally.
        boundary = boundaries[-1].end()
        previous = boundaries[-2].end() if len(boundaries) > 1 else 0
        introduction, clause = sentence[previous:boundary], sentence[boundary:]
    preceding, *joined = _JOINED_CLAUSE.split(clause)
    before_conjunction = joined[-1] if joined else preceding
    subordinate = re.match(r"\s*(?:что|будто)\b", before_conjunction, re.IGNORECASE)
    attributed = clause if subordinate else before_conjunction
    attributed = _SECTION.split(attributed)[-1]
    spoken_reaction = (
        field == "Р" and _matching_heading(sentence, field) and _ADDRESSED_IMPERATIVE.match(excerpt)
    )
    # A dash can detach the object of a negated predicate without starting a new assertion.
    negated_emotion = (
        field == "Э"
        and _NEGATED_EMOTION_PREDICATE.search(introduction[:-1])
        and not _OWN_EXPERIENCE.match(before_conjunction.lstrip())
    )
    if (
        negated_emotion
        or _DROPPED_NEGATION.search(before_conjunction)
        or (
            not spoken_reaction
            and _OTHER_ACTOR.match(attributed + excerpt)
            and (field in {"Э", "Р"} or re.search(r"\b(?:что|будто)\b", attributed, re.IGNORECASE))
        )
    ):
        return True
    reiteration = _THOUGHT_REITERATION.match(source) if field == "М" else None
    own_prefix_pattern = r"^\s*(?:" + _OWN_QUOTE_PREFIX[field] + r")\b"
    quoted = False
    for quotation in _QUOTATION.finditer(source):
        if not (start < quotation.end() and end > quotation.start()):
            continue
        before = re.split(r"[.!?;»”\n]", source[: quotation.start()])[-1]
        after = source[quotation.end() :]
        own_suffix = re.match(
            r"^\s*(?:[,—–-]\s*)+(?:" + _OWN_QUOTE_SUFFIX[field] + r")\b", after, re.IGNORECASE
        )
        attribution = re.match(r"^\s*(?:[,—–-]\s*)+([^.!?;\n]+)", after)
        if (
            attribution
            and not own_suffix
            and (re.match(r"\s*,?\s*[—–-]", after) or _REPORTED.search(attribution[1]))
        ):
            return True
        reiterated = reiteration and reiteration.end() == quotation.start()
        own_prefix = re.match(own_prefix_pattern, before, re.IGNORECASE) or reiterated
        standalone = (
            confirm_standalone
            and not source[: quotation.start()].strip()
            and not after.strip(" .!?\n")
        )
        if not (own_prefix or _matching_heading(before, field) or own_suffix or standalone):
            return True
        if _REPORTED.search(before) and not reiterated:
            return True
        quoted = True
    if reiteration and start == reiteration.end():
        return False
    if not quoted:
        if introduction and not _owns_introduction(introduction, field):
            return True
        if dependent := _DEPENDENT_CLAUSE.search(clause):
            owner = _SECTION.split(clause[: dependent.start()])[-1].strip(" ,")
            if owner and not _OWN_EXPERIENCE.match(owner):
                return True
            complement = clause[dependent.end() :].strip()
            if (
                field in {"Э", "Р"}
                and complement
                and not (
                    _OWN_EXPERIENCE.match(complement)
                    or _EXPERIENCE_LEAD.fullmatch(complement + " ")
                )
            ):
                return True
        lead = _SECTION.split(before_conjunction)[-1].strip()
        if field in {"Э", "Р"} and not _OWN_EXPERIENCE.match(lead):
            if lead and not _EXPERIENCE_LEAD.fullmatch(lead + " "):
                return True
            if (
                joined
                and not _SECTION.search(before_conjunction)
                and not _owns_joined_experience([preceding, *joined[:-1]], field)
            ):
                return True

    attribution_context = source[:start] if quoted else clause
    before = re.split(r"[.!?;»”\n]", attribution_context)[-1].rstrip(' «„“"')
    own_intro = _matching_heading(before, field) or re.match(
        own_prefix_pattern, before, re.IGNORECASE
    )
    if _INDIRECT_SPEECH.search(before) and (
        _REPORTED.search(before)
        or not (own_intro or re.match(r"^\s*(?:я|мне|меня)\b", before, re.IGNORECASE))
    ):
        return True
    return any(
        re.match(r"\s*(?:,?\s+что\b|[:—–])", excerpt[verb.end() :], re.IGNORECASE)
        for verb in _REPORTED.finditer(excerpt)
    )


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


def _overlaps(span, occupied):
    return any(span.start < end and span.end > start for start, end in occupied)


def _is_emotional_sentence(quote):
    return bool(
        _DIRECT_EMOTION.match(quote.strip())
        and not re.search(r"\b(?:по)?чувствовал[аи]?\s*,?\s+что\b", quote, re.IGNORECASE)
    )


def _thought_values(source, spans, sections, *, complete):
    thoughts = []
    for span in spans:
        lead = _THOUGHT_QUALIFIER.search(source[: span.start])
        start = lead.start() if lead else span.start
        text = source[start : span.end].lstrip(" .!?")
        thoughts.append((start, text))
    if complete:
        for match in re.finditer(r"[^.!?\n]+", source):
            sentence = match.group().strip()
            if (
                _THOUGHT_SENTENCE.match(sentence)
                and _section_for(match.start(), match.end(), sections) in {None, "М"}
                and not clearly_ambiguous(sentence, "М")
                and not _reported_excerpt(source, match.start(), match.end(), "М")
                and not any(text.strip() in sentence for _, text in thoughts)
            ):
                thoughts.append((match.start(), sentence))
    return list(dict.fromkeys(value for _, value in sorted(thoughts)))


def _observe(updated, field, quote, noticed):
    quote = quote.strip(" .!?")
    if quote and len(quote) <= 160 and field not in updated.fields:
        updated.observations.setdefault(field, quote)
        noticed.setdefault(field, quote)


def apply_story(draft, source, result, field, *, edit):
    """Apply grounded values for the active question and explicitly headed fields."""
    updated = draft.model_copy(deep=True)
    sections = list(_SECTION.finditer(source))
    values = {}
    occupied = []
    noticed = {}
    rejected = None
    emotion_correction = None
    primary = field or "С"
    if not edit and primary != "Э" and (feeling := _FEELING_REPORT.search(source)):
        _observe(updated, "Э", feeling.group(), noticed)
    for value in result.values:
        candidates = (
            (span, _section_for(span.start, span.end, sections))
            for span in _quote_spans(source, value)
            if not _overlaps(span, occupied)
        )
        match = min(
            ((span, section) for span, section in candidates if section in {None, value.field}),
            key=lambda item: item[1] is None,
            default=None,
        )
        if match is None:
            if value.field == primary:
                rejected = primary
            continue
        span, section = match
        if value.field == "М" and _is_emotional_sentence(span.quote):
            if section == "М" and not edit:
                emotion_correction = span.quote
            else:
                _observe(updated, "Э", span.quote, noticed)
            continue
        if value.field != primary and (edit or section != value.field):
            if not edit:
                _observe(updated, value.field, span.quote, noticed)
            continue
        if value.field == "Э" and not emotion_values(span.quote):
            _observe(updated, "Э", span.quote, noticed)
            continue
        occupied.append((span.start, span.end))
        values.setdefault(value.field, []).append(span)

    if not edit:
        for observation in result.observations:
            if observation.field != primary and next(_quote_spans(source, observation), None):
                _observe(updated, observation.field, observation.quote, noticed)

    for target, spans in values.items():
        if target == "М":
            extracts = _thought_values(source, spans, sections, complete=field == "М")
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
        span = next(_quote_spans(source, question), None)
        if span and _section_for(span.start, span.end, sections) == "М" and not edit:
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
        span = next(_quote_spans(source, question), None)
        if (
            question.reason != "mixed"
            or span is None
            or len(question.quote) > 160
            or _overlaps(span, occupied)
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
        question = Clarification(field=rejected, reason="missing")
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
        observation = f"Ещё вы упомянули {fragments}. Пока оставлю это вне карточки."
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
    if not additions and field == "Э":
        additions = [
            match.group()
            for word in re.finditer(r"[а-яё]+", clarification.quote, re.IGNORECASE)
            if (match := _EMOTION_TERM.fullmatch(word.group()))
        ]
    if not additions:
        return False
    return draft.put(field, [*draft.fields.get(field, []), *additions])
