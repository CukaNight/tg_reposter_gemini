from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import sys

from app.config import ConfigError, load_config
from app.db import Database
from app.errors import FatalError
from app.gemini import GeminiClient, GeminiError
from app.logging_setup import setup_logging
from app.proxy import httpx_proxy_url
from app.telegram_app import Reposter, build_client, connect_client

log = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Telegram -> Gemini -> канал: рерайт постов без рекламы и дублей."
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=["run", "login", "check", "stats"],
        help="run — слушать каналы, login — войти в аккаунт, check — проверить всё, stats — статистика",
    )
    parser.add_argument("--config", default="config.yaml", help="путь к config.yaml")
    parser.add_argument("--env", default=".env", help="путь к .env")
    parser.add_argument("--once", action="store_true", help="один проход и выход")
    parser.add_argument("--dry-run", action="store_true", help="ничего не публиковать")
    return parser.parse_args(argv)


def _init_console() -> None:
    # Не меняем кодировку: на Windows Python сам пишет в консоль через WriteConsoleW.
    # Просто страхуемся от символов, которые не влезают в текущую кодировку при редиректе.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def _print_network(cfg) -> None:
    if cfg.network.tg_proxy is not None:
        log.info("Telegram через прокси: %s", cfg.network.tg_proxy.describe())
    else:
        log.warning("Прокси для Telegram не задан (если провайдер блокирует — задай TG_PROXY_URL)")

    if cfg.network.gemini_proxy is not None:
        log.info("Gemini через прокси: %s", cfg.network.gemini_proxy.describe())
    elif cfg.network.tg_proxy is not None and cfg.network.tg_proxy.is_mtproxy:
        log.warning(
            "Для Gemini прокси нет (MTProxy подходит только Telegram). "
            "Задай GEMINI_PROXY_URL=socks5://... или включи VPN."
        )
    else:
        log.info("Gemini без прокси")


def _ask_phone(cfg) -> str:
    phone = (cfg.telegram.phone or "").strip()
    if phone:
        return phone
    print("Вход в Telegram. Номер нужен один раз, потом сессия сохранится.")
    try:
        phone = input("Введите номер телефона (например +79991234567): ").strip()
    except EOFError:
        phone = ""
    if not phone:
        raise FatalError(
            "Номер не введён. Впиши TG_PHONE=+7999... в .env или запусти login.bat ещё раз."
        )
    return phone


def _ask_code() -> str:
    try:
        return input("Введите код из Telegram: ").strip()
    except EOFError as exc:
        raise FatalError("Код не введён.") from exc


def _ask_password() -> str:
    try:
        return getpass.getpass("Введите пароль 2FA (если включён): ")
    except EOFError as exc:
        raise FatalError("Пароль 2FA не введён.") from exc


async def _login(cfg) -> int:
    client = build_client(cfg)
    try:
        await connect_client(client, cfg)
        if await client.is_user_authorized():
            me = await client.get_me()
            print(f"Уже авторизован: {me.first_name or ''} @{me.username or ''} (id {me.id})")
            return 0

        phone = _ask_phone(cfg)
        await client.start(
            phone=phone,
            code_callback=_ask_code,
            password=_ask_password,
        )
        me = await client.get_me()
        print(f"Готово. Вошёл как {me.first_name or ''} @{me.username or ''} (id {me.id})")
        print("Сессия сохранена, повторный вход не нужен.")
        return 0
    finally:
        try:
            if client.is_connected():
                await client.disconnect()
        except Exception:  # noqa: BLE001
            pass


async def _check(cfg) -> int:
    db = Database(cfg.db_path)
    gemini = GeminiClient(cfg.gemini, proxy=httpx_proxy_url(cfg.network.gemini_proxy))
    try:
        # Сначала Gemini: если ключ/модель/прокси плохие, это видно сразу,
        # не дожидаясь проверки Telegram.
        model, answer = await gemini.ping()
        print(f"Gemini: OK, модель {model}, ответ: {answer.strip()[:60]!r}")

        reposter = Reposter(cfg, db, gemini)
        await reposter.preflight()

        print("Проверка пройдена.")
        return 0
    finally:
        await gemini.aclose()
        db.close()


async def _run(cfg, once: bool) -> int:
    db = Database(cfg.db_path)
    gemini = GeminiClient(cfg.gemini, proxy=httpx_proxy_url(cfg.network.gemini_proxy))
    try:
        reposter = Reposter(cfg, db, gemini)
        await reposter.run(once=once)
        return 0
    finally:
        await gemini.aclose()
        db.close()


def _stats(cfg) -> int:
    db = Database(cfg.db_path)
    try:
        data = db.stats()
        if not data:
            print("База пуста.")
            return 0
        for key in sorted(data):
            print(f"{key:>18}: {data[key]}")
        return 0
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    _init_console()
    args = parse_args(argv)

    try:
        cfg = load_config(
            args.config, args.env, require_gemini=args.command in {"run", "check"}
        )
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        cfg = cfg.with_dry_run(True)

    setup_logging(cfg.log_level, cfg.root / "logs")
    _print_network(cfg)

    if args.command == "stats":
        return _stats(cfg)

    try:
        if args.command == "login":
            return asyncio.run(_login(cfg))
        if args.command == "check":
            return asyncio.run(_check(cfg))
        return asyncio.run(_run(cfg, args.once))
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")
        return 130
    except FatalError as exc:
        log.critical("%s", exc)
        return 1
    except GeminiError as exc:
        log.critical("Gemini: %s", exc)
        return 1
    except ConfigError as exc:
        log.critical("Конфигурация: %s", exc)
        return 2
    except Exception:  # noqa: BLE001
        log.exception("Непредвиденная ошибка")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
