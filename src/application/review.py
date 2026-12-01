import re

from src.domain.dialogue import (
    QUESTIONS,
    Draft,
    Span,
    clearly_ambiguous,
    explicitly_owns_span,
)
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

_QUOTATION = re.compile(r'«[^»]+»|“[^”]+”|"[^"]+"')
_REPORTED = re.compile(
    r"\b(?:сказал[аи]?|написал[аи]?|ответил[аи]?|произн[её]с(?:ла|ли)?)\b",
    re.IGNORECASE,
)
_REASONS = {
    "interpretation": "Здесь есть оценка ситуации. Что конкретно вы увидели или услышали?",
    "author": "Пока неясно, чьи это слова. Какая мысль возникла у вас?",
    "mixed": "В этой фразе смешались разные части эпизода.",
}


def clarification_text(item):
    if item.quote:
        labels = {"С": "«Ситуация»", "М": "«Мысли»", "Э": "«Эмоции»", "Р": "«Реакции»"}
        return f"Отнести вашу фразу «{item.quote}» к полю {labels[item.field]}?"
    if item.reason == "interpretation" and item.field == "С":
        return _REASONS["interpretation"]
    if item.reason == "author" and item.field == "М":
        return _REASONS["author"]
    if item.reason == "mixed":
        return _REASONS["mixed"] + " " + QUESTIONS[item.field]
    return QUESTIONS[item.field]


def _quote_spans(source, value):
    normalized = value.quote.casefold().strip(" .!?")
    if not normalized or normalized in YES | NO or clearly_ambiguous(value.quote, value.field):
        return
    for match in re.finditer(re.escape(value.quote), source):
        start, end = match.span()
        if value.field == "М" and _reported_thought(source, start, end):
            continue
        yield Span(field=value.field, start=start, end=end, quote=value.quote)


def _reported_thought(source, start, end):
    for quotation in _QUOTATION.finditer(source):
        if start < quotation.end() and end > quotation.start():
            before = source[max(0, quotation.start() - 70) : quotation.start()]
            clause = re.split(r"[.!?;»”]", before)[-1]
            if _REPORTED.search(clause) and not re.search(
                r"\bя подумал[аи]?\b", clause, re.IGNORECASE
            ):
                return True
    before = source[max(0, start - 100) : start]
    return bool(
        re.search(
            r"\b(?:сказал[аи]?|написал[аи]?|ответил[аи]?)(?:\s*,?\s+что|\s*[:—])\s*$",
            before,
            re.IGNORECASE,
        )
    )


def apply_story(draft, source, result, field, *, edit):
    """Apply independently grounded values and keep at most one question outside the fields."""
    updated = draft.model_copy(deep=True)
    values = {}
    occupied = []
    rejected = None
    for value in result.values:
        if edit and value.field != field:
            continue
        span = next(
            (
                span
                for span in _quote_spans(source, value)
                if (field is None or value.field == field or explicitly_owns_span(source, span))
                and not any(span.start < end and span.end > start for start, end in occupied)
            ),
            None,
        )
        if span is None:
            rejected = rejected or value.field
            continue
        occupied.append((span.start, span.end))
        values.setdefault(value.field, []).append(span.quote)

    for target, extracts in values.items():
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

    question = result.clarification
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
            or any(span.start < end and span.end > start for start, end in occupied)
            or question.quote in updated.fields.get(question.field, [])
        ):
            question = question.model_copy(update={"quote": None})
    if question is None and rejected:
        question = Clarification(field=rejected, reason="missing")
    if question is None and field is not None and field not in values:
        question = Clarification(field=field, reason="missing")
    if question is None and field is None and updated.next_field:
        question = Clarification(field=updated.next_field, reason="missing")

    if field is None or updated.fields.get(field) != draft.fields.get(field):
        updated.edit_field = None
    if question and field is None and updated.fields:
        updated.review = False
    return updated, question


def apply_confirmed_quote(draft, clarification):
    if clarification and clarification.quote:
        values = [*draft.fields.get(clarification.field, []), clarification.quote]
        return draft.put(clarification.field, values)
    return False
