from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher

URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
TG_LINK_RE = re.compile(r"(?:https?://)?t\.me/(?:s/)?[\w+\-/]+", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<![\w/])@[A-Za-z0-9_]{3,}")
HASHTAG_RE = re.compile(r"#[\w\-]+", re.UNICODE)
EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U00002190-\U000021FF"
    "\uFE0F\u200D\u20E3"
    "]+"
)
PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
SPACE_RE = re.compile(r"\s+")
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
MARKDOWN_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1", re.DOTALL)
MARKDOWN_CODE_RE = re.compile(r"`{1,3}([^`]*)`{1,3}")
PREFIX_RE = re.compile(
    r"^\s*(?:вот\s+)?(?:переписанный|готовый|новый)\s+текст\s*:\s*",
    re.IGNORECASE,
)
PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")
DEFAULT_EMOJIS = ("📌", "🔹", "📰", "⚡", "💡")


def utf16_len(text: str) -> int:
    """Длина так, как её считает Telegram (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


def normalize_for_dedupe(text: str) -> str:
    """Грубая нормализация: убираем ссылки, упоминания, пунктуацию, эмодзи."""
    if not text:
        return ""
    value = text.lower().replace("ё", "е")
    value = ZERO_WIDTH_RE.sub("", value)
    value = URL_RE.sub(" ", value)
    value = TG_LINK_RE.sub(" ", value)
    value = MENTION_RE.sub(" ", value)
    value = HASHTAG_RE.sub(" ", value)
    value = EMOJI_RE.sub(" ", value)
    value = PUNCT_RE.sub(" ", value)
    value = SPACE_RE.sub(" ", value)
    return value.strip()


def hash_text(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def text_fingerprint(text: str) -> tuple[str, str]:
    normalized = normalize_for_dedupe(text)
    return normalized, hash_text(normalized)


def word_set(normalized: str) -> set[str]:
    return {w for w in normalized.split() if len(w) > 2}


def jaccard(a: str, b: str) -> float:
    wa, wb = word_set(a), word_set(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def sequence_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    # Быстрый отсев: у совсем разных по длине текстов смысла в O(n^2) нет.
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) / len(longer) < 0.45:
        return 0.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def similarity(a: str, b: str) -> float:
    """Максимум из трёх метрик: по словам, по последовательности, по длине-нормализации."""
    return max(jaccard(a, b), sequence_ratio(a, b))


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / ((na**0.5) * (nb**0.5))


def clean_rewrite(text: str) -> str:
    """Убирает markdown, служебные префиксы и лишние пустые строки."""
    if not text:
        return ""
    value = text.replace("\r\n", "\n").replace("\r", "\n")
    value = value.strip()
    if value.startswith("```") and value.endswith("```"):
        value = value.strip("`").strip()
    value = MARKDOWN_BOLD_RE.sub(r"\2", value)
    value = MARKDOWN_CODE_RE.sub(r"\1", value)
    value = value.replace("```", "")
    value = PREFIX_RE.sub("", value)
    value = re.sub(r"[ \t]+\n", "\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    value = re.sub(r"[ \t]{2,}", " ", value)
    return value.strip()


def strip_source_refs(text: str, source_usernames: list[str] | tuple[str, ...]) -> str:
    """Убирает ссылки/упоминания каналов-источников, чтобы не палить источник."""
    if not text:
        return ""
    value = text
    for raw in source_usernames:
        username = raw.lstrip("@").strip()
        if not username:
            continue
        pattern = re.compile(
            rf"(?:https?://)?t\.me/(?:s/)?{re.escape(username)}\b/?",
            re.IGNORECASE,
        )
        value = pattern.sub("", value)
        value = re.sub(rf"(?<![\w/])@{re.escape(username)}\b", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[ \t]+\n", "\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    value = re.sub(r"[ \t]{2,}", " ", value)
    return value.strip()


def emoji_count(text: str) -> int:
    """Сколько эмодзи в тексте (для проверки «пустого» вида поста)."""
    if not text:
        return 0
    return len(EMOJI_RE.findall(text))


def split_paragraphs(text: str) -> list[str]:
    """Абзацы, разделённые пустой строкой."""
    if not text:
        return []
    return [part.strip() for part in PARAGRAPH_SPLIT_RE.split(text.strip()) if part.strip()]


def compose_rewrite(headline: str, body: str, closing: str = "", fallback: str = "") -> str:
    """Собирает пост из заголовка, тела и финальной строки через пустые строки."""
    parts: list[str] = []
    for chunk in (headline, body, closing):
        cleaned = clean_rewrite(chunk or "")
        if cleaned:
            parts.append(cleaned)
    if parts:
        return "\n\n".join(parts)
    return clean_rewrite(fallback or "")


def ensure_emoji(text: str) -> str:
    """Добавляет один нейтральный эмодзи, если модель забыла его поставить."""
    if not text or emoji_count(text):
        return text
    paragraphs = split_paragraphs(text) or [text.strip()]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    emoji = DEFAULT_EMOJIS[int(digest[:8], 16) % len(DEFAULT_EMOJIS)]
    paragraphs[0] = f"{emoji} {paragraphs[0]}"
    return "\n\n".join(paragraphs)


def auto_paragraphs(text: str) -> str:
    """Аварийно разбивает «простыню» на заголовок и 1–2 абзаца."""
    value = (text or "").strip()
    if not value:
        return ""
    if len(value) < 240:
        return value

    sentences = [part.strip() for part in SENTENCE_SPLIT_RE.split(value) if part.strip()]
    if len(sentences) < 3:
        return value

    headline = sentences[0]
    rest = sentences[1:]
    middle = (len(rest) + 1) // 2
    first = " ".join(rest[:middle]).strip()
    second = " ".join(rest[middle:]).strip()
    parts = [headline, first]
    if second:
        parts.append(second)
    return "\n\n".join(part for part in parts if part)


def polish_format(text: str, original: str = "") -> str:
    """Гарантирует эмодзи и абзацы, даже если модель вернула «простыню»."""
    value = clean_rewrite(text)
    if not value:
        return ""

    if len(split_paragraphs(value)) < 2:
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        if len(lines) >= 2:
            value = "\n\n".join(lines)
        else:
            value = auto_paragraphs(value)

    return ensure_emoji(value)


def validate_format(text: str, original: str = "") -> str | None:
    """Проверяет, что рерайт похож на аккуратный пост, а не на «простыню»."""
    value = (text or "").strip()
    if not value:
        return "пустой текст"
    if emoji_count(value) < 1:
        return "нет эмодзи"

    paragraphs = split_paragraphs(value)
    original_paragraphs = split_paragraphs(original)
    if len(paragraphs) < 2 and (len(original_paragraphs) >= 2 or len(value) > 240):
        return "нет абзацев: весь текст одним блоком"

    first_line = next((line.strip() for line in value.splitlines() if line.strip()), "")
    if len(paragraphs) >= 2 and len(first_line) > 180:
        return "первая строка слишком длинная для заголовка"

    return None


def split_for_limit(text: str, limit: int) -> list[str]:
    """Режет текст по границам абзацев/предложений/слов с учётом UTF-16."""
    text = (text or "").strip()
    if not text:
        return []
    if limit < 10:
        raise ValueError("limit слишком мал")
    if utf16_len(text) <= limit:
        return [text]

    parts: list[str] = []
    rest = text
    while rest:
        if utf16_len(rest) <= limit:
            parts.append(rest)
            break

        acc = 0
        cut = 0
        for index, char in enumerate(rest):
            acc += utf16_len(char)
            if acc > limit:
                break
            cut = index + 1

        window_start = max(0, int(cut * 0.55))
        segment = rest[:cut]

        cut_at = segment.rfind("\n\n", window_start)
        if cut_at != -1:
            cut = cut_at + 2
        else:
            cut_at = segment.rfind(". ", window_start)
            if cut_at != -1:
                cut = cut_at + 1
            else:
                cut_at = segment.rfind(" ", window_start)
                if cut_at != -1:
                    cut = cut_at

        chunk = rest[:cut].strip()
        if chunk:
            parts.append(chunk)
        rest = rest[cut:].strip()

    return [part for part in parts if part]


def validate_rewrite(original: str, rewritten: str, banned_phrases: tuple[str, ...]) -> str | None:
    """Возвращает причину отказа или None, если текст годный."""
    if not rewritten or not rewritten.strip():
        return "пустой текст"
    if len(rewritten.strip()) < 25:
        return "слишком короткий текст"
    ratio = len(rewritten) / max(1, len(original))
    if ratio < 0.35:
        return "текст сильно короче исходника (потеряны факты)"
    if ratio > 2.0:
        return "текст сильно длиннее исходника (домыслы)"
    low = rewritten.lower()
    for phrase in banned_phrases:
        if phrase and phrase.lower() in low:
            return f"запрещённая фраза: {phrase!r}"
    if normalize_for_dedupe(original) and normalize_for_dedupe(original) == normalize_for_dedupe(rewritten):
        return "текст не изменился"
    return None
