from __future__ import annotations

import asyncio
import logging
import random
import shutil
import tempfile
import time
from pathlib import Path

from .config import AppConfig
from .db import Database
from .errors import DailyLimitReached, PublishError
from .models import Unit
from .textutils import normalize_for_dedupe, split_for_limit

log = logging.getLogger(__name__)


class Publisher:
    TEXT_LIMIT = 4000
    CAPTION_LIMIT = 1000
    ALBUM_LIMIT = 10

    def __init__(self, client, cfg: AppConfig, db: Database):
        self.client = client
        self.cfg = cfg
        self.db = db
        self.target = None
        self._last_sent_at = 0.0

    async def publish(self, unit: Unit, text: str) -> int | None:
        if self.cfg.publish.dry_run:
            log.info(
                "[DRY-RUN] Пост %s (%s): %d символов, медиа: %d",
                unit.msg_ids,
                unit.source.title,
                len(text),
                len(unit.media),
            )
            log.info("[DRY-RUN] Текст:\n%s", text)
            return None

        if self.db.count_published_today() >= self.cfg.telegram.max_posts_per_day:
            raise DailyLimitReached(
                f"Суточный лимит {self.cfg.telegram.max_posts_per_day} постов исчерпан"
            )

        existing = await self._find_existing(text)
        if existing is not None:
            log.warning("Такой пост уже есть в канале (id=%s) — повторно не публикую", existing)
            return existing

        await self._rate_limit()
        message_id = await self._send_with_retry(unit, text)
        self._last_sent_at = time.monotonic()
        return message_id

    # ---------- guards ----------

    async def _find_existing(self, text: str) -> int | None:
        normalized = normalize_for_dedupe(text)
        if not normalized:
            return None
        try:
            async for message in self.client.iter_messages(self.target, limit=30):
                raw = getattr(message, "raw_text", None)
                if raw and normalize_for_dedupe(raw) == normalized:
                    return message.id
        except Exception as exc:  # noqa: BLE001 - не критично, просто пропускаем проверку
            log.warning("Не удалось проверить последние посты канала: %s", exc)
        return None

    async def _rate_limit(self) -> None:
        interval = self.cfg.telegram.min_interval_seconds
        elapsed = time.monotonic() - self._last_sent_at
        wait = interval - elapsed
        if wait > 0:
            wait += random.uniform(0, 3)
            log.info("Пауза %.1f c перед публикацией", wait)
            await asyncio.sleep(wait)

    # ---------- sending ----------

    async def _send_with_retry(self, unit: Unit, text: str) -> int | None:
        from telethon.errors import FloodWaitError, SlowModeWaitError

        last_error: Exception | None = None
        for attempt in range(6):
            try:
                return await self._send(unit, text)
            except FloodWaitError as exc:
                wait = int(getattr(exc, "seconds", 60)) + random.randint(2, 6)
                log.warning("Telegram FloodWait: жду %s c", wait)
                await asyncio.sleep(wait)
                last_error = exc
            except SlowModeWaitError as exc:
                wait = int(getattr(exc, "seconds", 30)) + 2
                log.warning("Slow mode: жду %s c", wait)
                await asyncio.sleep(wait)
                last_error = exc
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt >= 5:
                    break
                delay = min(180, 5 * (2**attempt)) + random.uniform(0, 2)
                log.warning("Ошибка отправки (%s), повтор через %.0f c", exc, delay)
                await asyncio.sleep(delay)
        raise PublishError(f"Не удалось отправить пост: {last_error}")

    async def _send(self, unit: Unit, text: str) -> int | None:
        from telethon.errors import FloodWaitError, SlowModeWaitError

        temp_dir = Path(tempfile.mkdtemp(prefix="tg-gemini-"))
        try:
            files = await self._download_media(unit, temp_dir)

            caption_parts = split_for_limit(text, self.CAPTION_LIMIT) if text else []
            caption = caption_parts[0] if caption_parts else None
            tail = caption_parts[1:]

            if not files and not text.strip():
                raise PublishError("нечего публиковать: медиа не скачалось, текста нет")

            first_id: int | None = None
            if files:
                try:
                    first_id = await self._send_media(files, caption)
                except (FloodWaitError, SlowModeWaitError):
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("Альбом не отправился (%s), пробую по одному файлу", exc)
                    try:
                        first_id = await self._send_media_sequential(files, caption)
                    except (FloodWaitError, SlowModeWaitError):
                        raise
                    except Exception as exc2:  # noqa: BLE001
                        log.warning("Медиа не отправилось (%s), отправляю только текст", exc2)
                        files = []

            if not files:
                parts = split_for_limit(text, self.TEXT_LIMIT)
                for index, part in enumerate(parts):
                    message = await self.client.send_message(
                        self.target, part, parse_mode=None, link_preview=True
                    )
                    first_id = first_id or message.id
                    if index < len(parts) - 1:
                        await asyncio.sleep(1.2)
                tail = []

            for part in tail:
                await asyncio.sleep(1.2)
                message = await self.client.send_message(
                    self.target, part, parse_mode=None, link_preview=True
                )
                first_id = first_id or message.id

            return first_id
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def _download_media(self, unit: Unit, temp_dir) -> list[str]:
        limit_bytes = self.cfg.telegram.max_file_mb * 1024 * 1024
        files: list[str] = []
        for message in unit.media:
            file_info = getattr(message, "file", None)
            size = getattr(file_info, "size", None) if file_info else None
            if size and size > limit_bytes:
                log.warning(
                    "Файл %s весит %.1f МБ — больше лимита %s МБ, пропускаю",
                    getattr(file_info, "name", message.id),
                    size / 1024 / 1024,
                    self.cfg.telegram.max_file_mb,
                )
                continue
            try:
                path = await asyncio.wait_for(
                    self.client.download_media(message, file=str(temp_dir)),
                    timeout=self.cfg.telegram.download_timeout_seconds,
                )
            except asyncio.TimeoutError:
                log.warning("Скачивание медиа %s не уложилось в таймаут", message.id)
                continue
            except Exception as exc:  # noqa: BLE001
                log.warning("Не удалось скачать медиа %s: %s", message.id, exc)
                continue
            if path:
                files.append(str(path))
        return files

    async def _send_media(self, files: list[str], caption: str | None) -> int | None:
        if len(files) == 1:
            message = await self.client.send_file(
                self.target, files[0], caption=caption, parse_mode=None
            )
            return message.id

        first_id: int | None = None
        for start in range(0, len(files), self.ALBUM_LIMIT):
            chunk = files[start : start + self.ALBUM_LIMIT]
            result = await self.client.send_file(
                self.target,
                chunk,
                caption=caption if first_id is None else None,
                parse_mode=None,
            )
            messages = result if isinstance(result, list) else [result]
            if first_id is None and messages:
                first_id = messages[0].id
            if start + self.ALBUM_LIMIT < len(files):
                await asyncio.sleep(1.5)
        return first_id

    async def _send_media_sequential(self, files: list[str], caption: str | None) -> int | None:
        first_id: int | None = None
        for index, path in enumerate(files):
            message = await self.client.send_file(
                self.target,
                path,
                caption=caption if index == 0 else None,
                parse_mode=None,
            )
            if first_id is None:
                first_id = message.id
            if index < len(files) - 1:
                await asyncio.sleep(1.2)
        return first_id
