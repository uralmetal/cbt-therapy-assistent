import hmac
import json
import re
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Event:
    update_id: int
    subject: int
    message_id: int
    text: str | None = None
    callback: str | None = None
    callback_id: str | None = None
    supported: bool = True

    def digest(self, key: bytes) -> str:
        encoded = json.dumps(asdict(self), ensure_ascii=False, sort_keys=True).encode()
        return hmac.digest(key, encoded, "sha256").hex()


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def parse_update(raw: object, allowlist: frozenset[int]) -> Event | None:
    if not isinstance(raw, dict) or not _positive(raw.get("update_id")):
        return None
    message = raw.get("message")
    callback = raw.get("callback_query")
    if set(raw) == {"update_id", "callback_query"} and isinstance(callback, dict):
        sender = callback.get("from")
        message = callback.get("message")
        data = callback.get("data")
        callback_id = callback.get("id")
        if (
            not isinstance(data, str)
            or not re.fullmatch(r"[A-Za-z0-9_:-]{1,64}", data)
            or not isinstance(callback_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", callback_id)
        ):
            return None
    elif set(raw) == {"update_id", "message"} and isinstance(message, dict):
        sender = message.get("from")
        data = callback_id = None
    else:
        return None
    if not isinstance(message, dict) or not isinstance(sender, dict):
        return None
    user = sender.get("id")
    chat = message.get("chat")
    if (
        not _positive(user)
        or sender.get("is_bot") is not False
        or user not in allowlist
        or not isinstance(chat, dict)
        or chat.get("type") != "private"
        or chat.get("id") != user
        or not _positive(message.get("message_id"))
    ):
        return None
    if data is not None:
        return Event(
            raw["update_id"], user, message["message_id"], callback=data, callback_id=callback_id
        )
    text = message.get("text")
    caption = message.get("caption")
    if text is None:
        text = caption
    if isinstance(text, str) and text.strip():
        return Event(
            raw["update_id"],
            user,
            message["message_id"],
            text=text,
            supported=caption is None and len(text) <= 2000,
        )
    return Event(raw["update_id"], user, message["message_id"], supported=False)


def subject_key(user: int, key: bytes) -> str:
    """Derive an internal subject without persisting the Telegram route."""
    return hmac.digest(key, f"subject:{user}".encode("ascii"), "sha256").hex()
