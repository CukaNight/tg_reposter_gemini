from __future__ import annotations


class FatalError(RuntimeError):
    """Останавливает приложение: дальше работать бессмысленно (ключ, модель, сессия)."""


class DailyLimitReached(RuntimeError):
    """Достигнут суточный лимит публикаций."""


class PublishError(RuntimeError):
    """Не удалось опубликовать пост после всех повторов."""


class SourceError(RuntimeError):
    """Источник недоступен или ссылка недействительна."""


class SkipPost(Exception):
    """Пост нужно пропустить по правилам (реклама, дубль и т.п.)."""

    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason
