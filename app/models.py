from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Source:
    entity: Any
    source_id: int
    username: str | None
    title: str


def _has_media(message: Any) -> bool:
    if getattr(message, "photo", None) is not None:
        return True
    if getattr(message, "document", None) is not None:
        return True
    return False


@dataclass
class Unit:
    source: Source
    messages: list[Any] = field(default_factory=list)

    @classmethod
    def from_messages(cls, source: Source, messages: list[Any]) -> "Unit":
        ordered = sorted(messages, key=lambda message: message.id)
        return cls(source=source, messages=ordered)

    @property
    def msg_ids(self) -> list[int]:
        return [message.id for message in self.messages]

    @property
    def first_msg_id(self) -> int:
        return self.messages[0].id

    @property
    def grouped_id(self) -> int | None:
        for message in self.messages:
            grouped_id = getattr(message, "grouped_id", None)
            if grouped_id:
                return int(grouped_id)
        return None

    @property
    def text(self) -> str:
        parts = []
        for message in self.messages:
            raw = (getattr(message, "raw_text", None) or "").strip()
            if raw and raw not in parts:
                parts.append(raw)
        return "\n\n".join(parts).strip()

    @property
    def media(self) -> list[Any]:
        return [message for message in self.messages if _has_media(message)]

    @property
    def media_hash(self) -> str | None:
        unique_ids = []
        for message in self.media:
            file = getattr(message, "file", None)
            unique_id = getattr(file, "unique_id", None) if file else None
            if unique_id:
                unique_ids.append(str(unique_id))
        if not unique_ids:
            return None
        digest = hashlib.sha256("|".join(unique_ids).encode("utf-8")).hexdigest()
        return digest

    def __repr__(self) -> str:  # pragma: no cover - для логов
        return (
            f"<Unit source={self.source.source_id} ids={self.msg_ids} "
            f"media={len(self.media)} text_len={len(self.text)}>"
        )
