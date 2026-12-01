from __future__ import annotations

import asyncio
import logging
import re

from .config import AppConfig
from .db import Database, TERMINAL_STATUSES, decode_embedding, encode_embedding
from .errors import DailyLimitReached, FatalError, SkipPost
from .gemini import GeminiClient, GeminiError
from .media import MediaFingerprinter, hamming_hex
from .models import Unit
from .publisher import Publisher
from .textutils import (
    clean_rewrite,
    cosine,
    polish_format,
    sequence_ratio,
    strip_source_refs,
    text_fingerprint,
    validate_format,
    validate_rewrite,
)

log = logging.getLogger(__name__)


class Pipeline:
    def __init__(
        self,
        cfg: AppConfig,
        db: Database,
        gemini: GeminiClient,
        publisher: Publisher,
        media: MediaFingerprinter | None = None,
    ):
        self.cfg = cfg
        self.db = db
        self.gemini = gemini
        self.publisher = publisher
        self.media = media
        self._lock = asyncio.Lock()
        self._dry_seen: set[str] = set()
        self._dry_phashes: list[str] = []
        self._ad_regexes: list[tuple[str, re.Pattern[str]]] = []
        for pattern in cfg.filters.ad_patterns:
            try:
                self._ad_regexes.append((pattern, re.compile(pattern, re.IGNORECASE | re.MULTILINE)))
            except re.error as exc:
                log.warning("Плохой regex в filters.ad_patterns (%r): %s", pattern, exc)

    async def process(self, unit: Unit) -> None:
        async with self._lock:
            if self.cfg.publish.dry_run:
                await self._process_dry(unit)
                return

            norm_text, norm_hash = text_fingerprint(unit.text)
            row = self.db.claim_post(
                source_id=unit.source.source_id,
                source_username=unit.source.username,
                first_msg_id=unit.first_msg_id,
                msg_ids=unit.msg_ids,
                grouped_id=unit.grouped_id,
                original_text=unit.text,
                norm_text=norm_text,
                norm_hash=norm_hash or None,
                media_hash=unit.media_hash,
            )
            post_id = int(row["id"])
            status = str(row["status"])

            if status in TERMINAL_STATUSES:
                log.debug("Пост %s уже обработан (%s)", unit.msg_ids, status)
                return
            if status == "processing":
                log.debug("Пост %s уже в работе", unit.msg_ids)
                return

            if status == "ready" or (status == "retry" and row["rewritten_text"]):
                self.db.update_post(post_id, status="processing", reason=None)
                await self._publish(unit, str(row["rewritten_text"] or ""), post_id)
                return

            self.db.update_post(post_id, status="processing", reason=None)
            try:
                await self._process_fresh(unit, post_id, norm_text, norm_hash)
            except FatalError:
                raise
            except DailyLimitReached as exc:
                self.db.update_post(post_id, status="retry", reason=str(exc))
                self.db.postpone(post_id, 3600)
                log.warning("%s — вернусь через час", exc)
            except SkipPost as exc:
                self._skip(post_id, exc.status, exc.reason)
            except GeminiError as exc:
                if exc.fatal:
                    raise FatalError(str(exc)) from exc
                if exc.retryable:
                    self.db.mark_retry(post_id, str(exc), self.cfg.publish.max_attempts)
                else:
                    self.db.update_post(post_id, status="failed", reason=str(exc)[:900])
                log.error("Gemini не смог обработать пост %s: %s", unit.msg_ids, exc)
            except Exception as exc:  # noqa: BLE001
                log.exception("Ошибка обработки поста %s", unit.msg_ids)
                self.db.mark_retry(post_id, str(exc), self.cfg.publish.max_attempts)

    # ---------- fresh post ----------

    async def _process_fresh(self, unit: Unit, post_id: int, norm_text: str, norm_hash: str) -> None:
        text = unit.text
        filters = self.cfg.filters

        if not text and not unit.media:
            self._skip(post_id, "skipped_filter", "нет ни текста, ни медиа")
            return
        if not text:
            if not filters.allow_media_only:
                self._skip(post_id, "skipped_filter", "медиа без подписи")
                return
        elif len(text) < filters.min_text_length and not unit.media:
            self._skip(post_id, "skipped_filter", f"слишком короткий текст ({len(text)} символов)")
            return

        ad_hit = self._ad_hit(text)
        if ad_hit:
            self._skip(post_id, "skipped_ad", f"маркер рекламы: {ad_hit!r}")
            return

        if norm_hash:
            duplicate = self.db.find_by_hash(
                norm_hash, filters.dedupe_window_days, exclude_id=post_id
            )
            if duplicate is not None:
                self._skip(post_id, "skipped_dup", f"точный дубль поста #{duplicate['id']}")
                return

        if unit.media_hash:
            duplicate = self.db.find_by_media(
                unit.media_hash, filters.media_dedupe_days, exclude_id=post_id
            )
            if duplicate is not None:
                self._skip(post_id, "skipped_dup", f"такое же медиа в посте #{duplicate['id']}")
                return

        media_phash = await self._media_phash(unit, post_id)
        if media_phash:
            duplicate = self._find_media_similar(media_phash, post_id)
            if duplicate is not None:
                other, distance = duplicate
                self._skip(
                    post_id,
                    "skipped_dup",
                    f"похожее медиа в посте #{other['id']} (dHash {distance}/64)",
                )
                return

        embedding: list[float] | None = None
        if text:
            embedding = await self.gemini.embed(text)
            if embedding:
                duplicate = self._find_similar(embedding, norm_text, post_id)
                if duplicate is not None:
                    other, score = duplicate
                    self._skip(
                        post_id,
                        "skipped_dup",
                        f"похоже на пост #{other['id']} (близость {score:.3f})",
                    )
                    return

        rewritten = ""
        if text:
            rewritten = await self._rewrite(unit, text)
            if rewritten is None:
                self._skip(post_id, "skipped_filter", "Gemini счёл пост нерелевантным")
                return

        final_text = self._compose(unit, rewritten)
        self.db.update_post(
            post_id,
            status="ready",
            rewritten_text=final_text,
            norm_hash=norm_hash or None,
            norm_text=norm_text,
            embedding=encode_embedding(embedding),
            media_hash=unit.media_hash,
            media_phash=media_phash,
            reason=None,
        )
        await self._publish(unit, final_text, post_id)

    async def _rewrite(self, unit: Unit, text: str) -> str | None:
        analysis = await self.gemini.analyze(
            text=text,
            source_title=unit.source.title,
            source_username=unit.source.username or "",
            language=self.cfg.rewrite.language,
            extra_instructions=self.cfg.rewrite.extra_instructions,
        )
        if analysis.is_ad:
            log.info("Реклама от Gemini: %s", analysis.ad_reason or "без причины")
            raise SkipPost("skipped_ad", analysis.ad_reason or "Gemini определил рекламу")
        if not analysis.relevant:
            log.info("Нерелевантный пост: %s", analysis.skip_reason or "без причины")
            return None

        rewritten = clean_rewrite(analysis.rewritten_text)
        content_problem = validate_rewrite(text, rewritten, self.cfg.rewrite.banned_phrases)
        format_problem = validate_format(rewritten, text)
        problem = content_problem or format_problem

        if problem:
            log.info("Рерайт отклонён (%s), прошу второй вариант", problem)
            second = await self.gemini.analyze(
                text=text,
                source_title=unit.source.title,
                source_username=unit.source.username or "",
                language=self.cfg.rewrite.language,
                extra_instructions=self.cfg.rewrite.extra_instructions,
                rejection_reason=problem,
                temperature=0.4,
            )
            rewritten = clean_rewrite(second.rewritten_text)
            content_problem = validate_rewrite(
                text, rewritten, self.cfg.rewrite.banned_phrases
            )
            format_problem = validate_format(rewritten, text)

        if content_problem:
            if self.cfg.rewrite.fallback_to_original:
                log.warning("Оставляю очищенный оригинал: %s", content_problem)
                return polish_format(text, text)
            raise GeminiError(
                f"Рерайт не прошёл проверку: {content_problem}", retryable=False
            )

        if format_problem:
            # Не выбрасываем пост из-за эмодзи/абзацев: чиним детерминированно.
            log.warning("Слабый формат рерайта (%s), добавляю эмодзи/абзацы", format_problem)
            rewritten = polish_format(rewritten, text)

        return rewritten

    def _compose(self, unit: Unit, rewritten: str) -> str:
        usernames = [unit.source.username] if unit.source.username else []
        value = strip_source_refs(rewritten, usernames).strip()
        if not value and rewritten.strip():
            value = rewritten.strip()

        if self.cfg.publish.add_source_link and unit.source.username:
            value = f"{value}\n\nИсточник: https://t.me/{unit.source.username.lstrip('@')}"
        if self.cfg.publish.signature:
            value = f"{value}\n\n{self.cfg.publish.signature}"
        return value.strip()

    # ---------- publish ----------

    async def _publish(self, unit: Unit, text: str, post_id: int) -> None:
        try:
            published_id = await self.publisher.publish(unit, text)
        except DailyLimitReached as exc:
            self.db.update_post(post_id, status="retry", reason=str(exc))
            self.db.postpone(post_id, 3600)
            log.warning("%s — отложил на час", exc)
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("Не удалось опубликовать пост %s", unit.msg_ids)
            status = self.db.mark_retry(post_id, str(exc), self.cfg.publish.max_attempts)
            log.warning("Пост #%s переведён в статус %s", post_id, status)
            return

        self.db.mark_published(post_id, published_id)
        log.info(
            "Опубликовано: %s (%s) -> msg_id=%s",
            unit.msg_ids,
            unit.source.title,
            published_id,
        )

    # ---------- helpers ----------

    def _skip(self, post_id: int, status: str, reason: str) -> None:
        self.db.update_post(post_id, status=status, reason=reason)
        log.info("Пропуск [%s]: %s", status, reason)

    def _ad_hit(self, text: str) -> str | None:
        if not text:
            return None
        for pattern, regex in self._ad_regexes:
            if regex.search(text):
                return pattern
        return None

    async def _media_phash(self, unit: Unit, post_id: int) -> str | None:
        if self.media is None or not unit.media:
            return None
        try:
            value = await self.media.fingerprint(unit)
        except Exception:  # noqa: BLE001 - хеш не должен ломать публикацию
            log.debug("Не удалось посчитать dHash для %s", unit.msg_ids, exc_info=True)
            return None
        if value:
            self.db.update_post(post_id, media_phash=value)
        return value

    def _find_media_similar(
        self, media_phash: str, post_id: int
    ) -> tuple[object, int] | None:
        threshold = self.cfg.filters.media_phash_distance
        rows = self.db.recent_media_phashes(
            self.cfg.filters.media_dedupe_days, exclude_id=post_id
        )
        for row in rows:
            other = str(row["media_phash"] or "")
            if media_phash.startswith("doc:") or other.startswith("doc:"):
                if media_phash == other:
                    return row, 0
                continue
            distance = hamming_hex(media_phash, other)
            if distance <= threshold:
                return row, distance
        return None

    def _find_similar(
        self, embedding: list[float], norm_text: str, post_id: int
    ) -> tuple[object, float] | None:
        rows = self.db.recent_for_dedupe(self.cfg.filters.dedupe_window_days)
        threshold = self.cfg.filters.dedupe_similarity
        without_embedding = []
        for row in rows:
            if int(row["id"]) == post_id:
                continue
            stored = decode_embedding(row["embedding"])
            if stored:
                score = cosine(embedding, stored)
                if score >= threshold:
                    return row, score
            else:
                without_embedding.append(row)

        if norm_text:
            for row in without_embedding:
                score = sequence_ratio(norm_text, str(row["norm_text"] or ""))
                if score >= self.cfg.filters.text_similarity:
                    return row, score
        return None

    # ---------- dry run ----------

    async def _process_dry(self, unit: Unit) -> None:
        text = unit.text
        if not text and not unit.media:
            log.info("[DRY-RUN] пропуск: пустой пост")
            return
        if not text and not self.cfg.filters.allow_media_only:
            log.info("[DRY-RUN] пропуск: медиа без подписи")
            return
        if text and len(text) < self.cfg.filters.min_text_length and not unit.media:
            log.info("[DRY-RUN] пропуск: короткий текст")
            return

        ad_hit = self._ad_hit(text)
        if ad_hit:
            log.info("[DRY-RUN] реклама по маркеру %r", ad_hit)
            return

        norm_text, norm_hash = text_fingerprint(text)
        if norm_hash and norm_hash in self._dry_seen:
            log.info("[DRY-RUN] дубль (точный)")
            return
        if norm_hash:
            self._dry_seen.add(norm_hash)

        if self.media is not None and unit.media:
            try:
                phash = await self.media.fingerprint(unit)
            except Exception:  # noqa: BLE001
                phash = None
            if phash:
                threshold = self.cfg.filters.media_phash_distance
                if any(hamming_hex(phash, other) <= threshold for other in self._dry_phashes):
                    log.info("[DRY-RUN] дубль (похожее медиа)")
                    return
                self._dry_phashes.append(phash)

        if text:
            try:
                analysis = await self.gemini.analyze(
                    text=text,
                    source_title=unit.source.title,
                    source_username=unit.source.username or "",
                    language=self.cfg.rewrite.language,
                    extra_instructions=self.cfg.rewrite.extra_instructions,
                )
            except GeminiError as exc:
                log.error("[DRY-RUN] Gemini: %s", exc)
                return
            if analysis.is_ad:
                log.info("[DRY-RUN] реклама: %s", analysis.ad_reason or "без причины")
                return
            if not analysis.relevant:
                log.info("[DRY-RUN] нерелевантно: %s", analysis.skip_reason)
                return
            rewritten = clean_rewrite(analysis.rewritten_text)
            problem = validate_rewrite(text, rewritten, self.cfg.rewrite.banned_phrases)
            log.info("[DRY-RUN] %s | %d -> %d символов | %s", unit.source.title, len(text), len(rewritten), problem or "ок")
            log.info("[DRY-RUN] Текст:\n%s", self._compose(unit, rewritten))
        else:
            log.info("[DRY-RUN] медиа без текста: %d файл(ов)", len(unit.media))
