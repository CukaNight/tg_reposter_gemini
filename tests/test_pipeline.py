from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.config import (
    AppConfig,
    FilterConfig,
    GeminiConfig,
    NetworkConfig,
    PublishConfig,
    RewriteConfig,
    TelegramConfig,
)
from app.db import Database
from app.gemini import Analysis
from app.models import Source, Unit
from app.pipeline import Pipeline
from app.textutils import emoji_count


def make_config(tmpdir: str) -> AppConfig:
    return AppConfig(
        telegram=TelegramConfig(
            api_id=1,
            api_hash="a" * 32,
            session=":memory:",
            target_channel="@target",
            sources=("@src",),
            min_interval_seconds=0,
        ),
        gemini=GeminiConfig(api_key="test"),
        filters=FilterConfig(min_text_length=10, dedupe_similarity=0.93),
        rewrite=RewriteConfig(),
        publish=PublishConfig(max_attempts=3),
        network=NetworkConfig(),
        root=Path(tmpdir),
        data_dir=Path(tmpdir),
        db_path=Path(tmpdir) / "test.db",
        log_level="INFO",
    )


class FakeGemini:
    def __init__(self, *, is_ad: bool = False, relevant: bool = True):
        self.is_ad = is_ad
        self.relevant = relevant
        self.calls = 0

    async def embed(self, text: str):
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [byte / 255.0 for byte in digest[:16]]

    async def analyze(self, **kwargs):
        self.calls += 1
        text = kwargs.get("text", "")
        return Analysis(
            is_ad=self.is_ad,
            ad_reason="тест",
            relevant=self.relevant,
            skip_reason="тест",
            rewritten_text=f"📰 Рерайт\n\n{text}\n\nЧто думаете? 👇",
        )


class FakePublisher:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.published: list[str] = []

    async def publish(self, unit, text):
        if self.fail:
            raise RuntimeError("сломалось")
        self.published.append(text)
        return len(self.published)


class FakeMedia:
    def __init__(self, value: str):
        self.value = value
        self.calls = 0

    async def fingerprint(self, unit):
        self.calls += 1
        return self.value


def make_unit(text: str, *, msg_id: int = 1, source_id: int = 1, unique_id: str | None = None) -> Unit:
    message = SimpleNamespace(
        id=msg_id,
        raw_text=text,
        photo=object() if unique_id else None,
        document=None,
        grouped_id=None,
        file=SimpleNamespace(unique_id=unique_id) if unique_id else None,
    )
    source = Source(
        entity=None, source_id=source_id, username="src", title=f"Source {source_id}"
    )
    return Unit.from_messages(source, [message])


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self._tmp.name)
        self.db = Database(self.cfg.db_path)

    async def asyncTearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def build(self, gemini=None, publisher=None, media=None) -> Pipeline:
        return Pipeline(
            self.cfg,
            self.db,
            gemini or FakeGemini(),
            publisher or FakePublisher(),
            media,
        )

    async def test_publishes_post(self) -> None:
        publisher = FakePublisher()
        pipeline = self.build(publisher=publisher)
        await pipeline.process(make_unit("Центробанк повысил ключевую ставку до 21 процента."))
        self.assertEqual(len(publisher.published), 1)
        self.assertGreaterEqual(emoji_count(publisher.published[0]), 1)
        self.assertEqual(self.db.stats().get("published"), 1)

    async def test_exact_duplicate_is_skipped(self) -> None:
        publisher = FakePublisher()
        pipeline = self.build(publisher=publisher)
        text = "Центробанк повысил ключевую ставку до 21 процента."
        await pipeline.process(make_unit(text, msg_id=1, source_id=1))
        await pipeline.process(make_unit(text, msg_id=2, source_id=2))
        self.assertEqual(len(publisher.published), 1)
        self.assertEqual(self.db.stats().get("skipped_dup"), 1)

    async def test_media_duplicate_is_skipped(self) -> None:
        publisher = FakePublisher()
        pipeline = self.build(publisher=publisher)
        await pipeline.process(
            make_unit("Первая новость про рынок и ставку.", msg_id=1, unique_id="photo-1")
        )
        await pipeline.process(
            make_unit("Совсем другой текст про погоду в столице.", msg_id=2, unique_id="photo-1")
        )
        self.assertEqual(len(publisher.published), 1)
        self.assertEqual(self.db.stats().get("skipped_dup"), 1)

    async def test_similar_media_with_different_text_is_skipped(self) -> None:
        publisher = FakePublisher()
        media = FakeMedia("0123456789abcdef")
        pipeline = self.build(publisher=publisher, media=media)
        await pipeline.process(
            make_unit("Первая новость про рынок и ставку.", msg_id=1, unique_id="photo-1")
        )
        await pipeline.process(
            make_unit("Совсем другой текст про погоду в столице.", msg_id=2, unique_id="photo-2")
        )
        self.assertEqual(len(publisher.published), 1)
        self.assertEqual(self.db.stats().get("skipped_dup"), 1)
        self.assertEqual(media.calls, 2)

    async def test_ad_marker_is_skipped(self) -> None:
        publisher = FakePublisher()
        pipeline = self.build(publisher=publisher)
        await pipeline.process(
            make_unit("Промокод SUMMER даёт скидку 50% на все курсы, успей купить.")
        )
        self.assertEqual(publisher.published, [])
        self.assertEqual(self.db.stats().get("skipped_ad"), 1)

    async def test_short_text_is_skipped(self) -> None:
        pipeline = self.build()
        await pipeline.process(make_unit("Коротко"))
        self.assertEqual(self.db.stats().get("skipped_filter"), 1)

    async def test_gemini_ad_is_skipped(self) -> None:
        publisher = FakePublisher()
        pipeline = self.build(gemini=FakeGemini(is_ad=True), publisher=publisher)
        await pipeline.process(make_unit("Полезный обзор нового смартфона с экраном 6.7 дюйма."))
        self.assertEqual(publisher.published, [])
        self.assertEqual(self.db.stats().get("skipped_ad"), 1)

    async def test_publish_failure_goes_to_retry(self) -> None:
        pipeline = self.build(publisher=FakePublisher(fail=True))
        await pipeline.process(make_unit("Центробанк повысил ключевую ставку до 21 процента."))
        stats = self.db.stats()
        self.assertEqual(stats.get("retry"), 1)
        self.assertEqual(stats.get("published", 0), 0)

    async def test_retry_reuses_rewritten_text(self) -> None:
        gemini = FakeGemini()
        pipeline = self.build(gemini=gemini, publisher=FakePublisher(fail=True))
        unit = make_unit("Центробанк повысил ключевую ставку до 21 процента.")
        await pipeline.process(unit)
        self.assertEqual(gemini.calls, 1)

        pipeline2 = self.build(gemini=gemini, publisher=FakePublisher())
        await pipeline2.process(unit)
        self.assertEqual(gemini.calls, 1, "повторный рерайт не должен вызываться")
        self.assertEqual(self.db.stats().get("published"), 1)


if __name__ == "__main__":
    unittest.main()
