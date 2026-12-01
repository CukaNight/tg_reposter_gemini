from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping

import yaml
from dotenv import load_dotenv

from .proxy import ProxyConfig, ProxyError, parse_proxy


class ConfigError(RuntimeError):
    """Понятная человеку ошибка конфигурации."""


DEFAULT_AD_PATTERNS = (
    r"\berid\b",
    r"на правах рекламы",
    r"#реклама\b",
    r"\bпромокод\b",
    r"^\s*реклама[.:]",
)

DEFAULT_BANNED_PHRASES = (
    "как языковая модель",
    "я не могу",
    "вот переписанный",
    "переписанный текст",
    "как искусственный интеллект",
)


@dataclass(frozen=True)
class TelegramConfig:
    api_id: int
    api_hash: str
    session: str
    target_channel: str
    sources: tuple[str, ...]
    min_interval_seconds: float = 45.0
    max_posts_per_day: int = 150
    album_debounce_seconds: float = 1.5
    max_file_mb: int = 1900
    bootstrap_skip_history: bool = True
    catchup_limit: int = 100
    download_timeout_seconds: float = 600.0
    connect_timeout_seconds: float = 60.0
    auto_join_sources: bool = True
    phone: str | None = None


@dataclass(frozen=True)
class GeminiConfig:
    api_key: str
    model: str = "gemini-3.5-flash-lite"
    embedding_model: str = "gemini-embedding-001"
    temperature: float = 0.7
    max_output_tokens: int = 8192
    timeout_seconds: float = 60.0
    max_retries: int = 3
    embedding_dimensions: int = 768
    thinking_budget: int | None = None


@dataclass(frozen=True)
class FilterConfig:
    min_text_length: int = 40
    dedupe_similarity: float = 0.93
    text_similarity: float = 0.88
    dedupe_window_days: int = 30
    media_dedupe_days: int = 7
    media_phash_distance: int = 8
    allow_media_only: bool = False
    ad_patterns: tuple[str, ...] = DEFAULT_AD_PATTERNS


@dataclass(frozen=True)
class RewriteConfig:
    language: str = "auto"
    fallback_to_original: bool = False
    banned_phrases: tuple[str, ...] = DEFAULT_BANNED_PHRASES
    extra_instructions: str = ""


@dataclass(frozen=True)
class PublishConfig:
    dry_run: bool = False
    signature: str = ""
    add_source_link: bool = False
    max_attempts: int = 6


@dataclass(frozen=True)
class NetworkConfig:
    tg_proxy: ProxyConfig | None = None
    gemini_proxy: ProxyConfig | None = None
    use_proxy_for_gemini: bool = True


@dataclass(frozen=True)
class AppConfig:
    telegram: TelegramConfig
    gemini: GeminiConfig
    filters: FilterConfig
    rewrite: RewriteConfig
    publish: PublishConfig
    network: NetworkConfig
    root: Path
    data_dir: Path
    db_path: Path
    log_level: str = "INFO"

    def with_dry_run(self, dry_run: bool) -> "AppConfig":
        return replace(self, publish=replace(self.publish, dry_run=dry_run))


def _section(raw: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = raw.get(name) or {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"Секция '{name}' в config.yaml должна быть словарём.")
    return value


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"Укажи непустое значение для '{name}'.")
    return value.strip()


def _as_int(value: Any, name: str, *, minimum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"'{name}' должно быть целым числом, получено: {value!r}") from None
    if minimum is not None and result < minimum:
        raise ConfigError(f"'{name}' должно быть >= {minimum}.")
    return result


def _as_float(value: Any, name: str, *, minimum: float | None = None) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"'{name}' должно быть числом, получено: {value!r}") from None
    if minimum is not None and result < minimum:
        raise ConfigError(f"'{name}' должно быть >= {minimum}.")
    return result


def _as_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "1", "yes", "on"}:
        return True
    if isinstance(value, str) and value.lower() in {"false", "0", "no", "off"}:
        return False
    raise ConfigError(f"'{name}' должно быть true/false, получено: {value!r}")


def _as_str_list(value: Any, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"'{name}' должно быть списком строк.")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"'{name}' содержит пустое/некорректное значение: {item!r}")
        result.append(item.strip())
    return tuple(result)


def load_config(
    config_path: str | Path = "config.yaml",
    env_path: str | Path = ".env",
    *,
    require_gemini: bool = True,
) -> AppConfig:
    config_file = Path(config_path).expanduser().resolve()
    if not config_file.exists():
        raise ConfigError(
            f"Не найден {config_file}. Скопируй config.yaml из примера и заполни его."
        )

    env_file = Path(env_path)
    if not env_file.is_absolute():
        env_file = config_file.parent / env_file
    load_dotenv(env_file, override=False)

    try:
        raw = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Не удалось разобрать {config_file}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ConfigError("config.yaml должен содержать словарь верхнего уровня.")

    root = config_file.parent
    tg = _section(raw, "telegram")
    gem = _section(raw, "gemini")
    flt = _section(raw, "filters")
    rw = _section(raw, "rewrite")
    pub = _section(raw, "publish")
    app = _section(raw, "app")

    api_id_raw = os.getenv("TG_API_ID")
    if not api_id_raw:
        raise ConfigError(
            "В .env не задан TG_API_ID. Возьми api_id/api_hash на https://my.telegram.org"
        )
    api_id = _as_int(api_id_raw, "TG_API_ID (в .env)", minimum=1)
    api_hash = _require_str(os.getenv("TG_API_HASH"), "TG_API_HASH (в .env)")
    if len(api_hash) < 32:
        raise ConfigError("TG_API_HASH выглядит некорректно: он должен быть длиной 32+ символа.")
    gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not gemini_key and require_gemini:
        raise ConfigError(
            "В .env не задан GEMINI_API_KEY. Получи ключ на https://aistudio.google.com/apikey"
        )

    target_channel = _require_str(tg.get("target_channel"), "telegram.target_channel")
    if target_channel in {"@your_channel", "your_channel"}:
        raise ConfigError("Замени '@your_channel' в config.yaml на свой канал.")

    sources = _as_str_list(tg.get("sources"), "telegram.sources")
    if not sources:
        raise ConfigError("Добавь хотя бы один канал в telegram.sources.")

    data_dir = Path(app.get("data_dir", "data"))
    if not data_dir.is_absolute():
        data_dir = root / data_dir
    db_path = Path(app.get("db_path", data_dir / "reposter.db"))
    if not db_path.is_absolute():
        db_path = root / db_path

    session = os.getenv("TG_SESSION", "").strip()
    if not session:
        session = str(data_dir / "userbot")

    phone = os.getenv("TG_PHONE", "").strip() or None

    telegram = TelegramConfig(
        api_id=api_id,
        api_hash=api_hash,
        session=session,
        target_channel=target_channel,
        sources=sources,
        min_interval_seconds=_as_float(
            tg.get("min_interval_seconds", 45), "telegram.min_interval_seconds", minimum=0
        ),
        max_posts_per_day=_as_int(
            tg.get("max_posts_per_day", 150), "telegram.max_posts_per_day", minimum=1
        ),
        album_debounce_seconds=_as_float(
            tg.get("album_debounce_seconds", 1.5), "telegram.album_debounce_seconds", minimum=0.2
        ),
        max_file_mb=_as_int(tg.get("max_file_mb", 1900), "telegram.max_file_mb", minimum=1),
        bootstrap_skip_history=_as_bool(
            tg.get("bootstrap_skip_history", True), "telegram.bootstrap_skip_history"
        ),
        catchup_limit=_as_int(tg.get("catchup_limit", 100), "telegram.catchup_limit", minimum=1),
        download_timeout_seconds=_as_float(
            tg.get("download_timeout_seconds", 600),
            "telegram.download_timeout_seconds",
            minimum=10,
        ),
        connect_timeout_seconds=_as_float(
            tg.get("connect_timeout_seconds", 60),
            "telegram.connect_timeout_seconds",
            minimum=5,
        ),
        auto_join_sources=_as_bool(
            tg.get("auto_join_sources", True), "telegram.auto_join_sources"
        ),
        phone=phone,
    )

    thinking_budget_raw = gem.get("thinking_budget")
    thinking_budget = (
        None if thinking_budget_raw is None else _as_int(thinking_budget_raw, "gemini.thinking_budget", minimum=0)
    )

    gemini = GeminiConfig(
        api_key=gemini_key,
        model=_require_str(gem.get("model", "gemini-3.5-flash-lite"), "gemini.model"),
        embedding_model=_require_str(
            gem.get("embedding_model", "gemini-embedding-001"), "gemini.embedding_model"
        ),
        temperature=_as_float(gem.get("temperature", 0.7), "gemini.temperature", minimum=0),
        max_output_tokens=_as_int(
            gem.get("max_output_tokens", 8192), "gemini.max_output_tokens", minimum=256
        ),
        timeout_seconds=_as_float(gem.get("timeout_seconds", 60), "gemini.timeout_seconds", minimum=5),
        max_retries=_as_int(gem.get("max_retries", 3), "gemini.max_retries", minimum=0),
        embedding_dimensions=_as_int(
            gem.get("embedding_dimensions", 768), "gemini.embedding_dimensions", minimum=64
        ),
        thinking_budget=thinking_budget,
    )

    ad_patterns = _as_str_list(flt.get("ad_patterns"), "filters.ad_patterns") or DEFAULT_AD_PATTERNS
    filters = FilterConfig(
        min_text_length=_as_int(flt.get("min_text_length", 40), "filters.min_text_length", minimum=0),
        dedupe_similarity=_as_float(
            flt.get("dedupe_similarity", 0.93), "filters.dedupe_similarity", minimum=0
        ),
        text_similarity=_as_float(
            flt.get("text_similarity", 0.88), "filters.text_similarity", minimum=0
        ),
        dedupe_window_days=_as_int(
            flt.get("dedupe_window_days", 30), "filters.dedupe_window_days", minimum=1
        ),
        media_dedupe_days=_as_int(
            flt.get("media_dedupe_days", 7), "filters.media_dedupe_days", minimum=1
        ),
        media_phash_distance=_as_int(
            flt.get("media_phash_distance", 8),
            "filters.media_phash_distance",
            minimum=0,
        ),
        allow_media_only=_as_bool(flt.get("allow_media_only", False), "filters.allow_media_only"),
        ad_patterns=ad_patterns,
    )
    if filters.media_phash_distance > 64:
        raise ConfigError("filters.media_phash_distance должен быть от 0 до 64.")

    banned = _as_str_list(rw.get("banned_phrases"), "rewrite.banned_phrases")
    rewrite = RewriteConfig(
        language=_require_str(rw.get("language", "auto"), "rewrite.language"),
        fallback_to_original=_as_bool(
            rw.get("fallback_to_original", False), "rewrite.fallback_to_original"
        ),
        banned_phrases=banned or DEFAULT_BANNED_PHRASES,
        extra_instructions=str(rw.get("extra_instructions") or "").strip(),
    )

    publish = PublishConfig(
        dry_run=_as_bool(pub.get("dry_run", False), "publish.dry_run"),
        signature=str(pub.get("signature") or "").strip(),
        add_source_link=_as_bool(pub.get("add_source_link", False), "publish.add_source_link"),
        max_attempts=_as_int(pub.get("max_attempts", 6), "publish.max_attempts", minimum=1),
    )

    net = _section(raw, "network")
    try:
        tg_proxy = parse_proxy(
            os.getenv("TG_PROXY_URL") or str(net.get("tg_proxy") or "").strip() or None
        )
        gemini_proxy_raw = os.getenv("GEMINI_PROXY_URL") or str(
            net.get("gemini_proxy") or ""
        ).strip()
        use_proxy_for_gemini = _as_bool(
            net.get("use_proxy_for_gemini", True), "network.use_proxy_for_gemini"
        )
        if gemini_proxy_raw:
            gemini_proxy = parse_proxy(gemini_proxy_raw)
        elif use_proxy_for_gemini and tg_proxy is not None and not tg_proxy.is_mtproxy:
            gemini_proxy = tg_proxy
        else:
            gemini_proxy = None
    except ProxyError as exc:
        raise ConfigError(f"Ошибка в настройках прокси: {exc}") from exc

    network = NetworkConfig(
        tg_proxy=tg_proxy,
        gemini_proxy=gemini_proxy,
        use_proxy_for_gemini=use_proxy_for_gemini,
    )

    log_level = str(app.get("log_level", "INFO")).upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError("app.log_level должен быть DEBUG/INFO/WARNING/ERROR/CRITICAL.")

    return AppConfig(
        telegram=telegram,
        gemini=gemini,
        filters=filters,
        rewrite=rewrite,
        publish=publish,
        network=network,
        root=root,
        data_dir=data_dir,
        db_path=db_path,
        log_level=log_level,
    )
