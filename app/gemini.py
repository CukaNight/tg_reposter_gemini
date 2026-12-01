from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import GeminiConfig
from .prompts import ANALYSIS_SCHEMA, SYSTEM_PROMPT, build_user_prompt
from .textutils import compose_rewrite

log = logging.getLogger(__name__)

JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class GeminiError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True, fatal: bool = False, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.fatal = fatal
        self.status = status


@dataclass(frozen=True)
class Analysis:
    is_ad: bool
    ad_reason: str
    relevant: bool
    skip_reason: str
    rewritten_text: str
    headline: str = ""
    body: str = ""
    closing: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)


class GeminiClient:
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, cfg: GeminiConfig, proxy: str | None = None):
        self.cfg = cfg
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(cfg.timeout_seconds, connect=20.0),
            proxy=proxy,
            headers={
                "x-goog-api-key": cfg.api_key,
                "Content-Type": "application/json",
            },
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---------- transport ----------

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(60.0, (2 ** attempt) + random.random())

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("retry-after")
        if not raw:
            return None
        try:
            return max(0.5, float(raw))
        except ValueError:
            return None

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: str = ""
        for attempt in range(self.cfg.max_retries + 1):
            try:
                response = await self._http.post(f"{self.BASE_URL}/{path}", json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt >= self.cfg.max_retries:
                    raise GeminiError(
                        f"Сеть недоступна при запросе к Gemini: {last_error}", retryable=True
                    ) from exc
                delay = self._backoff(attempt)
                log.warning("Gemini: сеть, повтор через %.1f c (%s)", delay, last_error)
                await asyncio.sleep(delay)
                continue

            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError as exc:
                    raise GeminiError("Gemini вернул не-JSON ответ", retryable=True) from exc

            body = response.text[:700].replace("\n", " ")
            status = response.status_code

            if status in (401, 403):
                raise GeminiError(
                    f"Ключ Gemini отклонён ({status}). Проверь GEMINI_API_KEY. Ответ: {body}",
                    retryable=False,
                    fatal=True,
                    status=status,
                )
            if status == 404:
                raise GeminiError(
                    f"Модель не найдена (404). Проверь gemini.model / gemini.embedding_model. Ответ: {body}",
                    retryable=False,
                    fatal=True,
                    status=status,
                )
            if status == 400:
                lowered = body.lower()
                if "api key" in lowered or "api_key" in lowered:
                    raise GeminiError(
                        f"Gemini не принял ключ (400): {body}",
                        retryable=False,
                        fatal=True,
                        status=status,
                    )
                raise GeminiError(
                    f"Gemini отклонил запрос (400): {body}", retryable=False, status=status
                )
            if status == 429 or status >= 500:
                if attempt >= self.cfg.max_retries:
                    raise GeminiError(
                        f"Gemini перегружен ({status}): {body}", retryable=True, status=status
                    )
                delay = self._retry_after(response) or self._backoff(attempt)
                log.warning("Gemini %s, повтор через %.1f c", status, delay)
                await asyncio.sleep(delay)
                continue

            raise GeminiError(
                f"Неожиданный ответ Gemini ({status}): {body}", retryable=False, status=status
            )

        raise GeminiError(f"Не удалось выполнить запрос к Gemini: {last_error}", retryable=True)

    # ---------- public API ----------

    async def analyze(
        self,
        *,
        text: str,
        source_title: str = "",
        source_username: str = "",
        language: str = "auto",
        extra_instructions: str = "",
        rejection_reason: str = "",
        temperature: float | None = None,
    ) -> Analysis:
        prompt = build_user_prompt(
            text=text,
            source_title=source_title,
            source_username=source_username,
            language=language,
            extra_instructions=extra_instructions,
            rejection_reason=rejection_reason,
        )
        generation_config: dict[str, Any] = {
            "temperature": self.cfg.temperature if temperature is None else temperature,
            "maxOutputTokens": self.cfg.max_output_tokens,
            "responseMimeType": "application/json",
            "responseSchema": ANALYSIS_SCHEMA,
        }
        if self.cfg.thinking_budget is not None:
            generation_config["thinkingConfig"] = {"thinkingBudget": self.cfg.thinking_budget}

        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }

        data = await self._post(f"models/{self.cfg.model}:generateContent", payload)
        raw = self._extract_text(data)
        parsed = self._parse_json(raw)

        headline = str(parsed.get("headline") or "").strip()
        body = str(parsed.get("body") or "").strip()
        closing = str(parsed.get("closing") or "").strip()
        # Совместимость: старые промпты/кэш могли вернуть готовый rewritten_text.
        legacy = str(parsed.get("rewritten_text") or "").strip()
        rewritten = compose_rewrite(headline, body, closing, fallback=legacy)

        return Analysis(
            is_ad=self._to_bool(parsed.get("is_ad", False)),
            ad_reason=str(parsed.get("ad_reason") or ""),
            relevant=self._to_bool(parsed.get("relevant", True)),
            skip_reason=str(parsed.get("skip_reason") or ""),
            rewritten_text=rewritten,
            headline=headline,
            body=body,
            closing=closing,
            tags=tuple(
                str(tag)
                for tag in (parsed.get("tags") or [])
                if str(tag).strip()
            )
            if isinstance(parsed.get("tags"), list)
            else (),
        )

    async def embed(self, text: str) -> list[float] | None:
        if not text.strip():
            return None
        payload = {
            "model": f"models/{self.cfg.embedding_model}",
            "content": {"parts": [{"text": text[:8000]}]},
            "taskType": "SEMANTIC_SIMILARITY",
            "outputDimensionality": self.cfg.embedding_dimensions,
        }
        try:
            data = await self._post(f"models/{self.cfg.embedding_model}:embedContent", payload)
        except GeminiError as exc:
            if exc.fatal:
                raise
            log.warning("Эмбеддинг недоступен, работаю без него: %s", exc)
            return None
        values = (data.get("embedding") or {}).get("values")
        if not isinstance(values, list) or not values:
            log.warning("Gemini вернул пустой эмбеддинг")
            return None
        return [float(value) for value in values]

    async def ping(self) -> tuple[str, str]:
        """Проверка ключа и моделей. Возвращает (модель, текст ответа)."""
        data = await self._post(
            f"models/{self.cfg.model}:generateContent",
            {
                "contents": [{"role": "user", "parts": [{"text": "Ответь одним словом: ок"}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 16},
            },
        )
        text = self._extract_text(data)
        embedding = await self.embed("проверка связи")
        if not embedding:
            raise GeminiError("Эмбеддинги не работают — проверь gemini.embedding_model")
        return self.cfg.model, text

    # ---------- parsing ----------

    @staticmethod
    def _to_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"true", "1", "yes", "да"}
        return bool(value)

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        feedback = data.get("promptFeedback") or {}
        block_reason = feedback.get("blockReason")
        if block_reason:
            raise GeminiError(f"Gemini заблокировал запрос: {block_reason}", retryable=False)

        candidates = data.get("candidates") or []
        if not candidates:
            raise GeminiError("Gemini вернул пустой ответ (нет candidates)", retryable=True)

        candidate = candidates[0]
        finish_reason = candidate.get("finishReason")
        if finish_reason in {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"}:
            raise GeminiError(f"Gemini отказался обрабатывать текст: {finish_reason}", retryable=False)
        if finish_reason == "MAX_TOKENS":
            raise GeminiError("Gemini обрезал ответ (MAX_TOKENS)", retryable=True)

        parts = ((candidate.get("content") or {}).get("parts") or [])
        text = "".join(
            str(part.get("text") or "")
            for part in parts
            if isinstance(part, dict) and not part.get("thought")
        )
        if not text.strip():
            raise GeminiError("Gemini вернул пустой текст", retryable=True)
        return text

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        cleaned = JSON_FENCE_RE.sub("", raw.strip()).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start == -1 or end == -1 or end <= start:
                raise GeminiError(f"Не удалось разобрать JSON от Gemini: {raw[:300]!r}", retryable=True)
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError as exc:
                raise GeminiError(
                    f"Не удалось разобрать JSON от Gemini: {raw[:300]!r}", retryable=True
                ) from exc
        if not isinstance(parsed, dict):
            raise GeminiError("Gemini вернул JSON не-объект", retryable=True)
        return parsed
