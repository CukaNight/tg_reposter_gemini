from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlparse

log = logging.getLogger(__name__)


class ProxyError(ValueError):
    """Некорректная строка прокси."""


@dataclass(frozen=True)
class ProxyConfig:
    raw: str
    kind: str  # socks5 | socks4 | http | mtproxy
    host: str
    port: int
    username: str | None = None
    password: str | None = None
    secret: str | None = None

    @property
    def is_mtproxy(self) -> bool:
        return self.kind == "mtproxy"

    def describe(self) -> str:
        auth = f"{self.username}@" if self.username else ""
        if self.is_mtproxy:
            return f"mtproxy://{auth}{self.host}:{self.port}"
        return f"{self.kind}://{auth}{self.host}:{self.port}"


_SCHEME_MAP = {
    "socks5": "socks5",
    "socks5h": "socks5",
    "socks4": "socks4",
    "socks4a": "socks4",
    "http": "http",
    "https": "http",
}


def _split_host_port(value: str, *, default_port: int | None = None) -> tuple[str, int]:
    host, sep, port_raw = value.rpartition(":")
    if not sep:
        if default_port is None:
            raise ProxyError(f"Не указан порт в прокси: {value!r}")
        return value, default_port
    host = host.strip("[]")
    try:
        port = int(port_raw)
    except ValueError:
        raise ProxyError(f"Некорректный порт в прокси: {port_raw!r}") from None
    if not (1 <= port <= 65535):
        raise ProxyError(f"Порт вне диапазона: {port}")
    if not host:
        raise ProxyError(f"Не указан хост в прокси: {value!r}")
    return host, port


def parse_proxy(value: str | None) -> ProxyConfig | None:
    """Понимает socks5://, socks4://, http://, mtproxy:// и tg://proxy?server=..."""
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None

    lower = raw.lower()
    if lower.startswith("tg://proxy?") or lower.startswith("https://t.me/proxy?"):
        query = parse_qs(urlparse(raw).query)
        server = (query.get("server") or [""])[0]
        port_raw = (query.get("port") or [""])[0]
        secret = (query.get("secret") or [""])[0]
        if not server or not port_raw or not secret:
            raise ProxyError("В ссылке MTProxy должны быть server, port и secret.")
        return ProxyConfig(
            raw=raw,
            kind="mtproxy",
            host=server,
            port=int(port_raw),
            secret=unquote(secret),
        )

    if lower.startswith("mtproxy://"):
        body = raw[len("mtproxy://") :]
        if "@" not in body:
            raise ProxyError("Формат: mtproxy://SECRET@HOST:PORT")
        secret_raw, host_port = body.rsplit("@", 1)
        host, port = _split_host_port(host_port)
        secret = unquote(secret_raw)
        if not secret:
            raise ProxyError("Пустой secret у MTProxy.")
        return ProxyConfig(raw=raw, kind="mtproxy", host=host, port=port, secret=secret)

    if "://" not in raw:
        raw = f"socks5://{raw}"

    parsed = urlparse(raw)
    kind = _SCHEME_MAP.get(parsed.scheme.lower())
    if kind is None:
        raise ProxyError(
            f"Поддерживаются socks5://, socks4://, http://, mtproxy:// — получено {parsed.scheme!r}"
        )
    if not parsed.hostname:
        raise ProxyError(f"Не удалось разобрать прокси: {value!r}")
    port = parsed.port or (1080 if kind.startswith("socks") else 8080)
    return ProxyConfig(
        raw=raw,
        kind=kind,
        host=parsed.hostname,
        port=port,
        username=unquote(parsed.username) if parsed.username else None,
        password=unquote(parsed.password) if parsed.password else None,
    )


def telethon_proxy_kwargs(proxy: ProxyConfig | None) -> dict:
    """Аргументы для TelegramClient(...)."""
    if proxy is None:
        return {}
    if proxy.is_mtproxy:
        from telethon.network import ConnectionTcpMTProxyRandomizedIntermediate

        return {
            "connection": ConnectionTcpMTProxyRandomizedIntermediate,
            "proxy": (proxy.host, proxy.port, proxy.secret),
        }
    return {
        "proxy": {
            "proxy_type": proxy.kind,
            "addr": proxy.host,
            "port": proxy.port,
            "username": proxy.username or None,
            "password": proxy.password or None,
            "rdns": True,
        }
    }


def httpx_proxy_url(proxy: ProxyConfig | None) -> str | None:
    """URL прокси для httpx (Gemini). MTProxy для HTTP не подходит."""
    if proxy is None or proxy.is_mtproxy:
        return None
    auth = ""
    if proxy.username:
        auth = quote(proxy.username, safe="")
        if proxy.password:
            auth += ":" + quote(proxy.password, safe="")
        auth += "@"
    return f"{proxy.kind}://{auth}{proxy.host}:{proxy.port}"
