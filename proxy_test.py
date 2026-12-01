"""Проверка, подходит ли прокси для Telegram (MTProto) и Gemini.

Запуск:  proxytest.bat   или   python proxy_test.py
Секреты не печатаются.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from app.config import ConfigError, load_config

API_HOST = "api.telegram.org"
DC_HOSTS = (
    "149.154.167.51",   # DC2
    "149.154.175.50",   # DC1
    "91.108.56.130",    # DC5
)


async def _tcp_direct(host: str, port: int, timeout: float) -> tuple[bool, str]:
    started = time.monotonic()
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
        return True, f"{time.monotonic() - started:.1f} с"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__} за {time.monotonic() - started:.1f} с"


async def _tcp_via_proxy(
    proxy_url: str, host: str, port: int, timeout: float
) -> tuple[bool, str]:
    from python_socks.async_.asyncio import Proxy

    started = time.monotonic()
    try:
        proxy = Proxy.from_url(proxy_url)
        sock = await asyncio.wait_for(
            proxy.connect(dest_host=host, dest_port=port, timeout=timeout),
            timeout=timeout + 2,
        )
        sock.close()
        return True, f"{time.monotonic() - started:.1f} с"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__} за {time.monotonic() - started:.1f} с"


def _proxy_url(proxy, scheme: str | None = None) -> str:
    auth = ""
    if proxy.username:
        auth = proxy.username
        if proxy.password:
            auth += ":" + proxy.password
        auth += "@"
    return f"{scheme or proxy.kind}://{auth}{proxy.host}:{proxy.port}"


async def _test_targets(proxy_url: str, label: str) -> tuple[bool, list[bool]]:
    api_ok, api_detail = await _tcp_via_proxy(proxy_url, API_HOST, 443, 8.0)
    print(f"  {'OK  ' if api_ok else 'FAIL'} {API_HOST}:443 [{label}] — {api_detail}")

    dc_results: list[bool] = []
    for host in DC_HOSTS:
        dc_ok, dc_detail = await _tcp_via_proxy(proxy_url, host, 443, 8.0)
        dc_results.append(dc_ok)
        print(f"  {'OK  ' if dc_ok else 'FAIL'} Telegram DC {host}:443 [{label}] — {dc_detail}")
    return api_ok, dc_results


async def run(config_path: str = "config.yaml", env_path: str = ".env") -> int:
    try:
        cfg = load_config(config_path, env_path)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}")
        return 2

    proxy = cfg.network.tg_proxy
    if proxy is None:
        print("Прокси не задан — проверяю прямое подключение к Telegram.")
        results = []
        for host in (API_HOST, *DC_HOSTS):
            ok, detail = await _tcp_direct(host, 443, 6.0)
            results.append(ok)
            print(f"  {'OK  ' if ok else 'FAIL'} {host}:443 — {detail}")
        if any(results[1:]):
            print("\nПрямое подключение к Telegram работает. Прокси не обязателен.")
            return 0
        print(
            "\nПрямое подключение к Telegram не работает (провайдер блокирует). "
            "Нужен прокси/VPN."
        )
        return 1

    print(f"Прокси: {proxy.kind} {proxy.host}:{proxy.port}, "
          f"авторизация: {'да' if proxy.username else 'нет'}")

    if proxy.is_mtproxy:
        print(
            "\nЭто MTProxy. Его нельзя проверить обычным TCP-тестом — "
            "запусти: START.bat check"
        )
        return 0

    proxy_url = _proxy_url(proxy)

    ok, detail = await _tcp_direct(proxy.host, proxy.port, 6.0)
    print(f"  {'OK  ' if ok else 'FAIL'} TCP до прокси — {detail}")
    if not ok:
        print("\nПрокси недоступен: проверь host:port и что прокси включён.")
        return 1

    api_ok, dc_results = await _test_targets(proxy_url, proxy.kind)

    if any(dc_results):
        print("\nИтог: прокси пропускает Telegram. Можно запускать START.bat.")
        return 0

    if proxy.kind in {"socks5", "socks4"}:
        print("\nSOCKS не пропустил Telegram DC. Пробую тот же порт как HTTP CONNECT...")
        http_url = _proxy_url(proxy, "http")
        http_api, http_dcs = await _test_targets(http_url, "http")
        if any(http_dcs):
            print(
                "\nИтог: через HTTP этот же прокси пропускает Telegram!\n"
                "Замени в .env схему socks5:// на http:// (host:port, логин и пароль "
                "оставь те же):\n"
                "  TG_PROXY_URL=http://...\n"
                "  GEMINI_PROXY_URL=http://...\n"
                "Затем снова запусти proxytest.bat."
            )
            return 0
        api_ok = api_ok or http_api

    if api_ok:
        print(
            "\nИтог: прокси работает для обычных сайтов, но НЕ пропускает "
            "Telegram data-center (DC) IP.\n"
            "Telethon через такой прокси не подключится.\n\n"
            "Что делать:\n"
            "  1) взять MTProxy (он сделан для Telegram);\n"
            "  2) или SOCKS5/HTTP-прокси, который не блокирует Telegram;\n"
            "  3) или включить VPN и убрать TG_PROXY_URL.\n\n"
            "Gemini через этот прокси, скорее всего, работает — его можно оставить "
            "в GEMINI_PROXY_URL."
        )
    else:
        print(
            "\nИтог: прокси не пропускает даже api.telegram.org. "
            "Проверь логин/пароль, порт и что прокси не заблокирован."
        )
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Проверка прокси для Telegram")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--env", default=".env")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args.config, args.env))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
