from __future__ import annotations

import unittest

from app.textutils import (
    clean_rewrite,
    compose_rewrite,
    emoji_count,
    ensure_emoji,
    hash_text,
    normalize_for_dedupe,
    polish_format,
    similarity,
    split_for_limit,
    split_paragraphs,
    strip_source_refs,
    text_fingerprint,
    utf16_len,
    validate_format,
    validate_rewrite,
)


class NormalizeTests(unittest.TestCase):
    def test_removes_links_mentions_hashtags_emoji(self) -> None:
        raw = "Привет @channel! Смотри https://t.me/durov 🔥 #новости Ёлка"
        self.assertEqual(normalize_for_dedupe(raw), "привет смотри елка")

    def test_same_text_different_links_has_same_hash(self) -> None:
        a = text_fingerprint("Новость дня https://example.com/a @one #tag")
        b = text_fingerprint("Новость дня https://example.com/b @two #other")
        self.assertEqual(a[1], b[1])

    def test_hash_is_stable(self) -> None:
        self.assertEqual(hash_text("abc"), hash_text("abc"))


class Utf16Tests(unittest.TestCase):
    def test_emoji_counts_as_two(self) -> None:
        self.assertEqual(utf16_len("a"), 1)
        self.assertEqual(utf16_len("😀"), 2)


class SplitTests(unittest.TestCase):
    def test_short_text_is_untouched(self) -> None:
        self.assertEqual(split_for_limit("привет", 100), ["привет"])

    def test_respects_utf16_limit(self) -> None:
        text = ("Предложение с эмодзи 😀. " * 40).strip()
        parts = split_for_limit(text, 100)
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertLessEqual(utf16_len(part), 100)

    def test_no_data_loss(self) -> None:
        text = "Первое предложение. Второе предложение! Третье предложение?"
        parts = split_for_limit(text, 30)
        self.assertEqual(" ".join(parts), text)

    def test_empty(self) -> None:
        self.assertEqual(split_for_limit("   ", 100), [])


class RewriteTests(unittest.TestCase):
    def test_clean_rewrite_strips_markdown_and_prefix(self) -> None:
        raw = "```\nВот переписанный текст: **Жирный** и `код`\n```"
        self.assertEqual(clean_rewrite(raw), "Жирный и код")

    def test_validate_rejects_unchanged(self) -> None:
        text = "Очень длинный исходный текст, который должен измениться."
        self.assertIsNotNone(validate_rewrite(text, text, ()))

    def test_validate_accepts_good_rewrite(self) -> None:
        original = "Компания X выпустила новый смартфон с экраном 6.7 дюйма и ценой 50000 рублей."
        rewritten = "Компания X представила смартфон: экран 6.7 дюйма, цена — 50 000 рублей."
        self.assertIsNone(validate_rewrite(original, rewritten, ("как языковая модель",)))

    def test_validate_rejects_banned_phrase(self) -> None:
        original = "Компания X выпустила новый смартфон с большим экраном."
        rewritten = "Как языковая модель, я не могу пересказать эту новость про смартфон."
        self.assertIsNotNone(validate_rewrite(original, rewritten, ("как языковая модель",)))


class FormatTests(unittest.TestCase):
    def test_compose_rewrite_keeps_paragraphs(self) -> None:
        text = compose_rewrite(
            "🚀 Ставка выросла",
            "Центробанк поднял ставку до 21%.\n\nЭто касается ипотеки.",
            "Что думаете? 👇",
        )
        self.assertEqual(
            text,
            "🚀 Ставка выросла\n\nЦентробанк поднял ставку до 21%.\n\n"
            "Это касается ипотеки.\n\nЧто думаете? 👇",
        )
        self.assertEqual(len(split_paragraphs(text)), 4)

    def test_validate_format_rejects_flat_text(self) -> None:
        flat = "Очень длинный текст без единого эмодзи и без пустых строк. " * 8
        self.assertIsNotNone(validate_format(flat, flat))

    def test_validate_format_accepts_structured_post(self) -> None:
        text = (
            "📉 Ставка снова выросла\n\n"
            "Центробанк поднял ключевую ставку до 21 процента.\n\n"
            "Это повлияет на ипотеку и кредиты. 💰"
        )
        self.assertIsNone(validate_format(text, ""))

    def test_polish_adds_emoji_and_breaks(self) -> None:
        raw = "Заголовок\nПервый абзац текста.\nВторой абзац текста."
        polished = polish_format(raw)
        self.assertGreaterEqual(emoji_count(polished), 1)
        self.assertGreaterEqual(len(split_paragraphs(polished)), 3)
        self.assertEqual(polish_format(polished), polished)

    def test_ensure_emoji_does_not_duplicate(self) -> None:
        text = "🔥 Уже с эмодзи"
        self.assertEqual(ensure_emoji(text), text)


class SimilarityTests(unittest.TestCase):
    def test_near_duplicates(self) -> None:
        a = normalize_for_dedupe("Центробанк повысил ключевую ставку до 21 процента")
        b = normalize_for_dedupe("Центробанк повысил ключевую ставку до 21%")
        self.assertGreater(similarity(a, b), 0.8)

    def test_different_texts(self) -> None:
        a = normalize_for_dedupe("Погода в Москве завтра будет солнечной и тёплой")
        b = normalize_for_dedupe("Сборная России выиграла матч со счётом 3:1")
        self.assertLess(similarity(a, b), 0.5)


class SourceRefsTests(unittest.TestCase):
    def test_strips_source_links(self) -> None:
        text = "Текст поста https://t.me/steamborisov и @steamborisov"
        self.assertEqual(strip_source_refs(text, ["steamborisov"]), "Текст поста и")

    def test_keeps_other_links(self) -> None:
        text = "Смотри https://example.com и @other"
        self.assertEqual(strip_source_refs(text, ["steamborisov"]), text)


if __name__ == "__main__":
    unittest.main()
