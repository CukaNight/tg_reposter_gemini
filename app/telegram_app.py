from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Iterable

from telethon import TelegramClient, events, utils
from telethon.errors import (
    FloodWaitError,
    InviteHashExpiredError,
    InviteHashInvalidError,
    InviteRequestSentError,
    UserAlreadyParticipantError,
)
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import ChatInviteAlready, ChatInvitePeek, User

from .config import AppConfig
from .db import Database
from .errors import FatalError, SourceError
from .gemini import GeminiClient
from .media import MediaFingerprinter
from .models import Source, Unit
from .pipeline import Pipeline
from .proxy import telethon_proxy_kwargs
from .publisher import Publisher

log = logging.getLogger(__name__)

INVITE_RE = re.compile(
    r"(?:https?://)?(?:t|telegram)\.me/(?:\+|joinchat/)([A-Za-z0-9_-]+)", re.IGNORECASE
)
USERNAME_RE = re.compile(
    r"(?:https?://)?(?:t|telegram)\.me/(?:s/)?([A-Za-z0-9_]{4,})", re.IGNORECASE
)
NUMERIC_RE = re.compile(r"-?\d+")


def parse_ref(ref: str) -> tuple[str, str | int]:
    """Возвращает ('invite'|'username'|'id', значение)."""
    value = (ref or "").strip()
    if not value:
        raise SourceError("Пустая ссылка на канал")
    match = INVITE_RE.search(value)
    if match:
        return "invite", match.group(1)
    match = USERNAME_RE.search(value)
    if match:
        return "username", match.group(1)
    if value.startswith("@"):
        return "username", value[1:]
    if NUMERIC_RE.fullmatch(value):
        return "id", int(value)
    return "username", value


def build_client(cfg: AppConfig) -> TelegramClient:
    session = cfg.telegram.session
    if session.startswith("string:"):
        from telethon.sessions import StringSession

        session_obj: Any = StringSession(session[len("string:") :].strip())
    else:
        session_obj = session

    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "device_model": "Desktop",
        "system_version": "Windows 10",
        "app_version": "1.0",
        "lang_code": "ru",
        "system_lang_code": "ru",
        "connection_retries": 10,
        "retry_delay": 3,
        "request_retries": 5,
        "timeout": 30,
        "auto_reconnect": True,
    }
    kwargs.update(telethon_proxy_kwargs(cfg.network.tg_proxy))
    return TelegramClient(session_obj, cfg.telegram.api_id, cfg.telegram.api_hash, **kwargs)


async def _close_quietly(client: TelegramClient) -> None:
    try:
        await client.disconnect()
    except Exception:  # noqa: BLE001
        pass


async def connect_client(client: TelegramClient, cfg: AppConfig) -> None:
    """Подключается с таймаутом и человеческой ошибкой вместо пяти минут ретраев."""
    timeout = cfg.telegram.connect_timeout_seconds
    try:
        await asyncio.wait_for(client.connect(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        await _close_quietly(client)
        raise FatalError(
            f"Не удалось подключиться к Telegram за {timeout:.0f} с. "
            "Если прокси уже задан — он может не пропускать Telegram data-center (DC). "
            "Проверь его командой proxytest.bat. "
            "Если прокси нет — провайдер блокирует Telegram: нужен MTProxy, "
            "SOCKS5 с доступом к Telegram DC или VPN."
        ) from exc
    except (ConnectionError, OSError) as exc:
        await _close_quietly(client)
        raise FatalError(
            f"Не удалось подключиться к Telegram: {exc}. "
            "Проверь интернет и прокси (TG_PROXY_URL в .env)."
        ) from exc


def group_messages(messages: Iterable[Any]) -> list[list[Any]]:
    groups: list[list[Any]] = []
    current: list[Any] = []
    current_gid: int | None = None
    for message in messages:
        gid = getattr(message, "grouped_id", None)
        if gid:
            if current_gid == gid:
                current.append(message)
            else:
                if current:
                    groups.append(current)
                current = [message]
                current_gid = int(gid)
        else:
            if current:
                groups.append(current)
                current = []
                current_gid = None
            groups.append([message])
    if current:
        groups.append(current)
    return groups


class Reposter:
    def __init__(self, cfg: AppConfig, db: Database, gemini: GeminiClient):
        self.cfg = cfg
        self.db = db
        self.gemini = gemini
        self.client = build_client(cfg)
        self.publisher = Publisher(self.client, cfg, db)
        self.media = MediaFingerprinter(
            self.client, timeout_seconds=min(60.0, cfg.telegram.download_timeout_seconds)
        )
        self.pipeline = Pipeline(cfg, db, gemini, self.publisher, self.media)
        self.target: Any = None
        self.sources: dict[int, Source] = {}
        self._by_peer: dict[int, Source] = {}
        self.queue: asyncio.Queue[Unit] = asyncio.Queue()
        self._albums: dict[tuple[int, int], dict[str, Any]] = {}
        self._album_tasks: set[asyncio.Task] = set()
        self.fatal: FatalError | None = None
        self._stopping = False

    # ---------- lifecycle ----------

    async def run(self, once: bool = False) -> None:
        worker: asyncio.Task | None = None
        retry_task: asyncio.Task | None = None
        try:
            await connect_client(self.client, self.cfg)
            if not await self.client.is_user_authorized():
                raise FatalError(
                    "Сессия Telegram не авторизована. Сначала выполни: python main.py login"
                )
            me = await self.client.get_me()
            log.info("Аккаунт: %s (@%s), id=%s", me.first_name or "", me.username or "", me.id)

            self.target = await self._resolve_target()
            log.info(
                "Целевой канал: %s (id=%s)",
                getattr(self.target, "title", "?"),
                getattr(self.target, "id", "?"),
            )
            await self._ensure_can_post()
            self.publisher.target = self.target

            sources = await self._load_sources()
            self._by_peer = {utils.get_peer_id(source.entity): source for source in sources}

            reset = self.db.reset_processing()
            if reset:
                log.info("Восстановил %d незавершённых постов", reset)

            worker = asyncio.create_task(self._worker(), name="pipeline-worker")
            retry_task = asyncio.create_task(self._retry_loop(), name="retry-loop")

            await self._bootstrap(sources)
            await self._catch_up(sources)

            if once:
                await self._process_due_retries()
                await self.queue.join()
                if self.fatal:
                    raise self.fatal
                log.info("Разовый проход завершён")
                return

            self.client.add_event_handler(
                self._on_new_message,
                events.NewMessage(chats=[source.entity for source in sources]),
            )
            log.info("Слушаю %d источник(ов). Ctrl+C — остановка.", len(sources))
            await self.client.run_until_disconnected()
            if self.fatal:
                raise self.fatal
        finally:
            self._stopping = True
            for task in list(self._album_tasks):
                task.cancel()
            for task in (retry_task, worker):
                if task is not None:
                    task.cancel()
            for task in (retry_task, worker):
                if task is None:
                    continue
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001
                    log.debug("Фоновая задача завершилась с ошибкой", exc_info=True)
            await self._safe_disconnect()

    async def preflight(self) -> None:
        try:
            await connect_client(self.client, self.cfg)
            if not await self.client.is_user_authorized():
                raise FatalError(
                    "Сессия Telegram не авторизована. Сначала выполни: python main.py login"
                )
            me = await self.client.get_me()
            print(f"Аккаунт: {me.first_name or ''} @{me.username or ''} (id {me.id})")

            self.target = await self._resolve_target()
            print(
                f"Целевой канал: {getattr(self.target, 'title', '?')} "
                f"(id {getattr(self.target, 'id', '?')})"
            )
            try:
                permissions = await self.client.get_permissions(self.target)
                can_post = getattr(permissions, "post_messages", None)
                if can_post is False:
                    print("  ! Нет права post_messages — выдай админку с правом публикации.")
                else:
                    print("  Право публикации: да")
            except Exception as exc:  # noqa: BLE001
                print(f"  ! Не удалось проверить права: {exc}")

            sources = await self._load_sources()
            for source in sources:
                print(
                    f"Источник: {source.title} "
                    f"(@{source.username or 'без username'}) id={source.source_id}"
                )
        finally:
            await self._safe_disconnect()

    async def _safe_disconnect(self) -> None:
        try:
            if self.client.is_connected():
                await self.client.disconnect()
        except Exception:  # noqa: BLE001
            log.debug("Не удалось корректно отключиться от Telegram", exc_info=True)

    # ---------- sources ----------

    async def _ensure_can_post(self) -> None:
        try:
            permissions = await self.client.get_permissions(self.target)
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось проверить права в целевом канале: %s", exc)
            return
        if getattr(permissions, "post_messages", None) is False:
            raise FatalError(
                "У аккаунта нет права публикации в целевом канале. "
                "Выдай админку с правом «Публикация сообщений» и повтори."
            )

    async def _resolve_target(self) -> Any:
        kind, value = parse_ref(self.cfg.telegram.target_channel)
        if kind == "invite":
            raise FatalError(
                "telegram.target_channel: укажи @username или id канала, инвайт-ссылка не подходит"
            )
        try:
            entity = await self.client.get_entity(value)
        except Exception as exc:  # noqa: BLE001
            raise FatalError(
                f"Не удалось открыть целевой канал {self.cfg.telegram.target_channel!r}: {exc}. "
                "Проверь username/id и что аккаунт состоит в канале."
            ) from exc
        if isinstance(entity, User):
            raise FatalError("telegram.target_channel указывает на пользователя, а не на канал")
        return entity

    async def _load_sources(self) -> list[Source]:
        sources: list[Source] = []
        seen: set[int] = set()
        for ref in self.cfg.telegram.sources:
            entity = None
            for attempt in range(3):
                try:
                    entity = await self._resolve_source(ref)
                    break
                except FloodWaitError as exc:
                    wait = int(getattr(exc, "seconds", 60)) + 2
                    log.warning("FloodWait при доступе к %s: жду %s c", ref, wait)
                    await asyncio.sleep(wait)
                except SourceError as exc:
                    log.error("Источник %s пропущен: %s", ref, exc)
                    entity = None
                    break
                except Exception as exc:  # noqa: BLE001
                    log.error("Не удалось открыть источник %s: %s", ref, exc)
                    entity = None
                    break
            if entity is None:
                continue
            source_id = int(getattr(entity, "id", 0))
            if not source_id or source_id in seen:
                continue
            seen.add(source_id)
            username = getattr(entity, "username", None)
            title = (
                getattr(entity, "title", None)
                or getattr(entity, "first_name", None)
                or str(source_id)
            )
            self.db.upsert_source(source_id, username, title)
            source = Source(
                entity=entity, source_id=source_id, username=username, title=str(title)
            )
            sources.append(source)
            self.sources[source_id] = source

        if not sources:
            raise FatalError(
                "Ни один источник не доступен. Проверь ссылки и прокси, затем: python main.py check"
            )
        return sources

    async def _resolve_source(self, ref: str) -> Any:
        kind, value = parse_ref(ref)
        if kind == "invite":
            return await self._join_invite(str(value))
        return await self.client.get_entity(value)

    async def _join_invite(self, invite_hash: str) -> Any:
        try:
            invite = await self.client(CheckChatInviteRequest(invite_hash))
        except FloodWaitError:
            raise
        except (InviteHashExpiredError, InviteHashInvalidError) as exc:
            raise SourceError(f"Инвайт-ссылка недействительна или устарела: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"Не удалось проверить инвайт-ссылку: {exc}") from exc

        if isinstance(invite, ChatInviteAlready):
            chat = getattr(invite, "chat", None)
            if chat is not None:
                return chat
        if isinstance(invite, ChatInvitePeek):
            raise SourceError(
                "Инвайт-ссылка истекла: канал виден, но вступить по ней уже нельзя. "
                "Попроси новую ссылку или добавь аккаунт вручную."
            )

        if not self.cfg.telegram.auto_join_sources:
            raise SourceError(
                "Это приватный канал, а telegram.auto_join_sources выключен. "
                "Вступи вручную или включи авто-вступление."
            )

        last_error: Exception | None = None
        for _ in range(3):
            try:
                updates = await self.client(ImportChatInviteRequest(invite_hash))
                chats = getattr(updates, "chats", None) or []
                if chats:
                    log.info("Вступил в приватный канал: %s", getattr(chats[0], "title", chats[0].id))
                    return chats[0]
                invite = await self.client(CheckChatInviteRequest(invite_hash))
                chat = getattr(invite, "chat", None)
                if chat is not None:
                    return chat
                break
            except UserAlreadyParticipantError:
                invite = await self.client(CheckChatInviteRequest(invite_hash))
                chat = getattr(invite, "chat", None)
                if chat is not None:
                    return chat
                break
            except InviteRequestSentError as exc:
                raise SourceError(
                    "Заявка на вступление отправлена, но канал её ещё не одобрил"
                ) from exc
            except FloodWaitError as exc:
                wait = int(getattr(exc, "seconds", 60)) + 2
                log.warning("FloodWait при вступлении: жду %s c", wait)
                last_error = exc
                await asyncio.sleep(wait)
            except (InviteHashExpiredError, InviteHashInvalidError) as exc:
                raise SourceError(f"Инвайт-ссылка недействительна: {exc}") from exc
            except Exception as exc:  # noqa: BLE001
                raise SourceError(f"Не удалось вступить в канал: {exc}") from exc

        raise SourceError(f"Не удалось вступить в канал: {last_error or 'неизвестная ошибка'}")

    # ---------- catch-up ----------

    async def _bootstrap(self, sources: list[Source]) -> None:
        if not self.cfg.telegram.bootstrap_skip_history:
            return
        for source in sources:
            if self.db.get_last_msg_id(source.source_id) > 0:
                continue
            try:
                latest = await self.client.get_messages(source.entity, limit=1)
            except Exception as exc:  # noqa: BLE001
                log.warning("Не удалось прочитать последний пост %s: %s", source.title, exc)
                continue
            last_id = latest[0].id if latest else 0
            self.db.bump_last_msg_id(source.source_id, last_id)
            log.info(
                "Первый запуск: %s — история пропущена, старт с id %s",
                source.title,
                last_id,
            )

    async def _catch_up(self, sources: list[Source]) -> None:
        for source in sources:
            last = self.db.get_last_msg_id(source.source_id)
            try:
                messages = await self._fetch_since(source.entity, last)
            except FloodWaitError as exc:
                wait = int(getattr(exc, "seconds", 60)) + 2
                log.warning("FloodWait при догоне %s: жду %s c", source.title, wait)
                await asyncio.sleep(wait)
                continue
            except Exception as exc:  # noqa: BLE001
                log.exception("Не удалось догнать %s: %s", source.title, exc)
                continue
            if not messages:
                continue
            log.info("Догоняю %s: %d сообщений", source.title, len(messages))
            for batch in group_messages(messages):
                await self.queue.put(Unit.from_messages(source, batch))

    async def _fetch_since(self, entity: Any, last_id: int) -> list[Any]:
        limit = self.cfg.telegram.catchup_limit
        messages: list[Any] = []
        if last_id <= 0:
            latest = await self.client.get_messages(entity, limit=limit)
            messages = list(reversed(latest or []))
        else:
            async for message in self.client.iter_messages(
                entity, min_id=last_id, reverse=True, limit=limit
            ):
                messages.append(message)

        if messages and getattr(messages[-1], "grouped_id", None):
            gid = messages[-1].grouped_id
            try:
                extra = await self.client.get_messages(
                    entity, min_id=messages[-1].id, reverse=True, limit=20
                )
            except Exception:  # noqa: BLE001
                extra = []
            for message in extra or []:
                if message and getattr(message, "grouped_id", None) == gid:
                    messages.append(message)
        return messages

    # ---------- live ----------

    async def _on_new_message(self, event: Any) -> None:
        message = event.message
        if message is None or getattr(message, "out", False):
            return
        if getattr(message, "action", None) is not None:
            return

        source = self._by_peer.get(event.chat_id)
        if source is None:
            try:
                chat = await event.get_chat()
                source = self._by_peer.get(utils.get_peer_id(chat))
            except Exception:  # noqa: BLE001
                source = None
        if source is None:
            return

        grouped_id = getattr(message, "grouped_id", None)
        if grouped_id:
            await self._buffer_album(source, event.chat_id, message)
        else:
            await self.queue.put(Unit.from_messages(source, [message]))

    async def _buffer_album(self, source: Source, chat_id: int, message: Any) -> None:
        key = (int(chat_id), int(message.grouped_id))
        entry = self._albums.get(key)
        if entry is None:
            entry = {
                "source": source,
                "msgs": [],
                "touched": time.monotonic(),
                "started": time.monotonic(),
                "task": None,
            }
            self._albums[key] = entry
            task = asyncio.create_task(self._flush_album(key))
            entry["task"] = task
            self._album_tasks.add(task)
            task.add_done_callback(self._album_tasks.discard)
        entry["msgs"].append(message)
        entry["touched"] = time.monotonic()

    async def _flush_album(self, key: tuple[int, int]) -> None:
        debounce = self.cfg.telegram.album_debounce_seconds
        while True:
            await asyncio.sleep(0.35)
            entry = self._albums.get(key)
            if entry is None:
                return
            if time.monotonic() - entry["touched"] >= debounce:
                break
            if time.monotonic() - entry["started"] >= 10:
                break
        entry = self._albums.pop(key, None)
        if not entry or not entry["msgs"]:
            return
        unit = Unit.from_messages(entry["source"], entry["msgs"])
        await self.queue.put(unit)

    # ---------- worker / retries ----------

    async def _worker(self) -> None:
        while True:
            unit = await self.queue.get()
            try:
                await self.pipeline.process(unit)
            except FatalError as exc:
                log.critical("Критическая ошибка, останавливаюсь: %s", exc)
                self.fatal = exc
                self._drain_queue()
                if self.client.is_connected():
                    await self.client.disconnect()
                return
            except Exception:  # noqa: BLE001
                log.exception("Необработанная ошибка при обработке %s", unit)
            finally:
                try:
                    self.db.bump_last_msg_id(unit.source.source_id, max(unit.msg_ids))
                except Exception:  # noqa: BLE001
                    log.exception("Не удалось сохранить last_msg_id")
                self.queue.task_done()

    def _drain_queue(self) -> None:
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            else:
                self.queue.task_done()

    async def _retry_loop(self) -> None:
        while not self._stopping:
            try:
                await asyncio.sleep(60)
                if self._stopping:
                    return
                await self._process_due_retries()
            except asyncio.CancelledError:
                return
            except FatalError as exc:
                log.critical("Критическая ошибка в retry-loop: %s", exc)
                self.fatal = exc
                if self.client.is_connected():
                    await self.client.disconnect()
                return
            except Exception:  # noqa: BLE001
                log.exception("Ошибка в retry-loop")

    async def _process_due_retries(self) -> None:
        rows = self.db.due_retries(limit=20)
        for row in rows:
            source = self.sources.get(int(row["source_id"]))
            if source is None:
                self.db.update_post(
                    int(row["id"]), status="failed", reason="источник больше не отслеживается"
                )
                continue
            try:
                ids = [int(value) for value in json.loads(row["msg_ids"])]
            except (TypeError, ValueError, json.JSONDecodeError):
                self.db.update_post(int(row["id"]), status="failed", reason="битые msg_ids")
                continue
            try:
                messages = await self.client.get_messages(source.entity, ids=ids)
            except FloodWaitError as exc:
                await asyncio.sleep(int(getattr(exc, "seconds", 60)) + 2)
                return
            messages = [message for message in (messages or []) if message is not None]
            if not messages:
                self.db.update_post(
                    int(row["id"]), status="failed", reason="сообщения удалены в источнике"
                )
                continue
            self.db.postpone(int(row["id"]), 600)
            await self.queue.put(Unit.from_messages(source, messages))
