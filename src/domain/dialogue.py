import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

SmerField = Literal["С", "М", "Э", "Р"]
FIELDS = ("С", "М", "Э", "Р")
QUESTIONS = {
    "С": "Что произошло или что стало триггером?",
    "М": "Какая мысль или образ возникли?",
    "Э": "Какую эмоцию вы заметили?",
    "Р": "Что вы ощутили в теле или сделали?",
}
MAX_FIELD = 650

_FOREIGN_SPEECH = re.compile(
    r"\b(?:сказал[аи]?|написал[аи]?|ответил[аи]?|подумал[аи]?)\b"
    r"(?:[\s,:—-]+[«„\"]|[\s,:—-]+что\b)",
    re.IGNORECASE,
)
_FIRST_PERSON_QUOTE = re.compile(
    r"^я\s+(?:сказал[аи]?|написал[аи]?|ответил[аи]?|подумал[аи]?)"
    r'\s*[:,—-]\s*[«„“"][^«»„“”"]+[»“”"]\s*[.!?]?$',
    re.IGNORECASE,
)
_SPEECH_VERB = re.compile(
    r"\b(?:сказал[аи]?|написал[аи]?|ответил[аи]?|подумал[аи]?|заметил[аи]?|произн[её]с(?:ла|ли)?)\b",
    re.IGNORECASE,
)
_QUOTE = re.compile(r'[«»„“”"]')
_UNCERTAIN = {"не знаю", "не помню", "не уверен", "не уверена", "мне нехорошо"}


_LABEL = re.compile(r"(?<!\w)([СМЭР])\s*:\s*", re.IGNORECASE)
_START_BOUNDARY = r"(?:[^\S\r\n]*\r?\n|\s*(?:$|[.!?:,;—–]|[СМЭР]\s*:))"
_NOMINAL_START = r"(?:новая\s+запись|новый\s+эпизод)(?:\s+в свободном формате)?"
_VERBAL_START = (
    r"(?:(?:я\s+)?хочу\s+)?(?:"
    r"(?:начать|сделать)\s+(?:(?:новую|другую)\s+)?запись(?:\s+в дневнике)?|"
    r"давайте\s+запишем\s+эпизод|вести\s+запись"
    r")(?:\s+в свободном формате)?"
)
START = re.compile(
    rf"^(?:{_VERBAL_START}|{_NOMINAL_START})(?={_START_BOUNDARY})",
    re.IGNORECASE,
)
_ROUTED_START = re.compile(
    r"(?:(?:привет|здравствуйте|добрый (?:день|вечер))\s*[,!.]?\s*)?"
    r"(?:(?:я\s+)?(?:хочу|хотел[аи]? бы)|давайте|можно|помогите)\s+"
    r"(?:разобрать|записать|оформить|зафиксировать)\s+"
    r"(?:(?:эту|этот|это|сво[юйеё]|мо[юйеё]|одну|один|новую|новый|ещ[её] один|"
    r"необычную|неприятную|недавнюю|сложную|конкретную|учебную|вымышленную)\s+){0,3}"
    r"(?:ситуацию|эпизод|событие|запись|карточку)"
    r"(?:\s+в\s+(?:дневнике|смэр))?",
    re.IGNORECASE,
)
_DIARY_REQUEST = re.compile(
    r"(?:пожалуйста\s*,?\s*)?(?:запиши(?:те)?|добавь(?:те)?|внеси(?:те)?)\s+"
    r"(?:(?:это|эпизод|ситуацию|(?:эту\s+)?запись)\s+)?в\s+"
    r"(?:(?:мой|свой)\s+)?(?:дневник(?:\s+смэр)?|смэр[- ]дневник)",
    re.IGNORECASE,
)


def verified_start_prefix(source: str, prefix: str) -> bool:
    if not source.startswith(prefix):
        return False
    delimiters = " .,:;!?—–-\n\t"
    request = prefix.strip(delimiters)
    if not (
        START.fullmatch(request)
        or _ROUTED_START.fullmatch(request)
        or _DIARY_REQUEST.fullmatch(request)
    ):
        return False
    return bool(re.match(_START_BOUNDARY, source[len(prefix.rstrip(delimiters)) :], re.IGNORECASE))


class DialogueTurn(BaseModel):
    user: str
    question: str | None


class Draft(BaseModel):
    episode: str
    version: int = 0
    fields_reviewed: bool = False
    fields: dict[SmerField, list[str]] = Field(default_factory=dict)
    skipped: set[SmerField] = Field(default_factory=set)
    conflicts: dict[SmerField, list[str]] = Field(default_factory=dict)
    observations: dict[SmerField, str] = Field(default_factory=dict)
    review: bool = False
    edit_field: SmerField | None = None
    dialogue: list[DialogueTurn] = Field(default_factory=list)
    dialogue_question: str | None = None
    dialogue_question_verified: bool = False
    dialogue_field: SmerField | None = None
    clarification_attempted: SmerField | None = None

    @classmethod
    def new(cls, episode: str) -> "Draft":
        return cls(episode=episode, fields_reviewed=True)

    @property
    def needs_fields_review(self) -> bool:
        return bool(self.fields) and not self.fields_reviewed

    def review_fields(self) -> None:
        if not self.fields_reviewed:
            self.fields_reviewed = True
            self.version += 1

    @property
    def next_field(self) -> SmerField | None:
        return next(
            (field for field in FIELDS if field not in self.fields and field not in self.skipped),
            None,
        )

    @property
    def complete(self) -> bool:
        return all(self.fields.get(field) for field in FIELDS)

    @property
    def has_situation(self) -> bool:
        return any(
            value.strip() and not clearly_ambiguous(value, "С")
            for value in self.fields.get("С", [])
        )

    def put(self, field: SmerField, values: list[str], *, manual: bool = False) -> bool:
        if any(
            not value.strip() or (not manual and clearly_ambiguous(value, field))
            for value in values
        ):
            return False
        values = list(dict.fromkeys(values))
        if sum(len(value.encode("utf-16-le")) // 2 for value in values) + len(values) > MAX_FIELD:
            return False
        if self.fields.get(field, []) != values or (values and field in self.skipped):
            self.version += 1
            self.skipped.discard(field)
            if values:
                self.fields[field] = values
            else:
                self.fields.pop(field, None)
        if values:
            self.observations.pop(field, None)
        self.conflicts.pop(field, None)
        return True

    def skip(self, field: SmerField) -> None:
        if field != "С" and field not in self.fields and field not in self.skipped:
            self.skipped.add(field)
            self.observations.pop(field, None)
            self.version += 1

    def snapshot(self) -> str:
        return "\n".join(
            f"{field}: {' • '.join(self.fields.get(field, [])) or 'пропуск'}" for field in FIELDS
        )


class Span(BaseModel, extra="forbid", strict=True):
    field: SmerField
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: Annotated[str, StringConstraints(min_length=1, max_length=MAX_FIELD)]


class Extraction(BaseModel, extra="forbid", strict=True):
    verdict: Literal["clear", "ambiguous", "other_episode"]
    spans: list[Span] = Field(max_length=8)


def clearly_ambiguous(text: str, field: SmerField) -> bool:
    normalized = text.casefold().strip(" .!?")
    if normalized in _UNCERTAIN:
        return True
    if field == "Э" and re.search(r"\b(?:чувствую|чувствовал[аи]?)\s*,?\s+что\b", normalized):
        return True
    if field == "С" or _FIRST_PERSON_QUOTE.fullmatch(normalized):
        return False
    return bool(
        _FOREIGN_SPEECH.search(normalized)
        or (_QUOTE.search(normalized) and _SPEECH_VERB.search(normalized))
    )


_ATTRIBUTION = {
    "С": r"(?:ситуация|событие|триггер)",
    "М": r"(?:моя мысль|мои мысли|я подумал[аи]?)",
    "Э": r"(?:моя эмоция|мои эмоции|я почувствовал[аи]?)",
    "Р": r"(?:моя реакция|мои действия|я сделал[аи]?)",
}


def explicitly_owns_span(text: str, span: Span) -> bool:
    phrase = _ATTRIBUTION[span.field]
    return bool(
        re.search(phrase + r'\s*[:,—-]\s*[«„"]?$', text[: span.start], re.IGNORECASE)
        or re.match(r'[»“"]?\s*[—–-]\s*' + phrase + r"\b", text[span.end :], re.IGNORECASE)
    )


def checked_spans(
    result: Extraction, source: str, expected: SmerField, *, allow_related: bool = True
) -> dict[SmerField, list[str]]:
    """Verify exact excerpts and explicit attribution of any additionally filled field."""
    if result.verdict != "clear":
        if result.spans:
            raise ValueError("unexpected spans")
        return {}
    previous_end = 0
    values = {}
    for span in result.spans:
        if (
            not previous_end <= span.start < span.end <= len(source)
            or source[span.start : span.end] != span.quote
            or not span.quote.strip()
            or clearly_ambiguous(span.quote, span.field)
            or (
                span.field != expected
                and (not allow_related or not explicitly_owns_span(source, span))
            )
        ):
            raise ValueError("unverified span")
        previous_end = span.end
        values.setdefault(span.field, []).append(span.quote)
    if expected not in values:
        raise ValueError("empty extraction")
    return values


def labeled_fields(text: str) -> dict[SmerField, str] | None:
    labels = list(_LABEL.finditer(text))
    if not labels or text[: labels[0].start()].strip():
        return None
    result = {}
    for index, label in enumerate(labels):
        field = label[1].upper()
        end = labels[index + 1].start() if index + 1 < len(labels) else len(text)
        value = text[label.end() : end].strip()
        if field in result or not value or len(value.encode("utf-16-le")) // 2 >= MAX_FIELD:
            raise ValueError("ambiguous labeled card")
        result[field] = value
    return result


def apply_labeled(draft: Draft, fields: dict[SmerField, list[str]]) -> bool:
    if draft.fields.get("С") and "С" in fields and fields["С"] != draft.fields["С"]:
        return False
    for field, values in fields.items():
        if field not in draft.fields:
            draft.put(field, values)
        elif draft.fields[field] != values:
            draft.conflicts[field] = values
    return True
