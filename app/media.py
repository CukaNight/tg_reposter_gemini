"""Перцептивный отпечаток медиа: ловит одинаковые фото/видео с разным текстом.

Идея: скачиваем не весь файл, а самый подходящий thumbnail, уменьшаем его до
9x8 в градациях серого и считаем dHash (64 бита). Похожие изображения дают
малое расстояние Хэмминга, даже если их пережали или перезалили.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)


def dhash_bytes(data: bytes) -> str | None:
    """64-битный dHash в hex. Устойчив к пережатию и ресайзу."""
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow есть в requirements
        log.warning("Pillow не установлен — проверка медиа по картинке отключена")
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            gray = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            pixels = list(gray.getdata())
    except Exception as exc:  # noqa: BLE001
        log.debug("Не удалось прочитать изображение для dHash: %s", exc)
        return None
    if len(pixels) < 72:
        return None

    bits = 0
    for row in range(8):
        offset = row * 9
        for col in range(8):
            left = pixels[offset + col]
            right = pixels[offset + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:016x}"


def dhash_path(path: str) -> str | None:
    try:
        with open(path, "rb") as handle:
            return dhash_bytes(handle.read())
    except OSError:
        return None


def hamming_hex(a: str, b: str) -> int:
    """Расстояние Хэмминга между двумя hex-хешами."""
    if not a or not b:
        return 64
    try:
        return (int(a, 16) ^ int(b, 16)).bit_count()
    except ValueError:
        return 64


def _thumb_weight(size: Any) -> int:
    width = int(getattr(size, "w", 0) or 0)
    height = int(getattr(size, "h", 0) or 0)
    return max(width, height)


def _pick_thumb(message: Any) -> Any | None:
    """Самый маленький thumbnail, которого хватит для dHash (>= 100 px)."""
    from telethon.tl import types

    photo = getattr(message, "photo", None)
    if photo is not None:
        sizes = list(getattr(photo, "sizes", None) or [])
    else:
        document = getattr(message, "document", None)
        sizes = list(getattr(document, "thumbs", None) or []) if document else []

    static_types = (
        types.PhotoSize,
        types.PhotoSizeProgressive,
        types.PhotoCachedSize,
        types.PhotoStrippedSize,
    )
    candidates = [size for size in sizes if isinstance(size, static_types)]
    if not candidates:
        return None

    candidates.sort(key=_thumb_weight)
    for size in candidates:
        if _thumb_weight(size) >= 100:
            return size
    # У фото всегда есть крупные размеры; у документа может быть только
    # крошечный stripped-preview — тогда лучше отпечаток по метаданным.
    return candidates[-1] if photo is not None else None


def _document_fingerprint(message: Any) -> str | None:
    """Резерв для видео/файлов без пригодного thumbnail."""
    document = getattr(message, "document", None)
    if document is None:
        return None

    parts = [
        str(getattr(document, "size", "") or ""),
        str(getattr(document, "mime_type", "") or ""),
    ]
    for attribute in getattr(document, "attributes", None) or []:
        for key in ("duration", "w", "h", "title", "performer"):
            value = getattr(attribute, key, None)
            if value not in (None, ""):
                parts.append(f"{key}={value}")

    payload = "|".join(parts)
    if not payload.strip("|"):
        return None
    return "doc:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class MediaFingerprinter:
    """Считает перцептивный хеш по первому медиа в посте."""

    client: Any
    timeout_seconds: float = 60.0

    async def fingerprint(self, unit: Any) -> str | None:
        for message in getattr(unit, "media", []) or []:
            value = await self._fingerprint_one(message)
            if value:
                return value
        return None

    async def _fingerprint_one(self, message: Any) -> str | None:
        thumb = _pick_thumb(message)
        data: bytes | None = None

        try:
            if thumb is not None:
                data = await asyncio.wait_for(
                    self.client.download_media(message, bytes, thumb=thumb),
                    timeout=self.timeout_seconds,
                )
            elif getattr(message, "photo", None) is not None:
                data = await asyncio.wait_for(
                    self.client.download_media(message, bytes),
                    timeout=self.timeout_seconds,
                )
        except asyncio.TimeoutError:
            log.warning("Thumbnail медиа %s не скачался за %.0f c", message.id, self.timeout_seconds)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось скачать thumbnail медиа %s: %s", message.id, exc)

        if data:
            value = dhash_bytes(data)
            if value:
                return value

        return _document_fingerprint(message)
