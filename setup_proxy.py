"""Помощник настройки прокси в .env (без ручного редактирования и проблем с кодировкой)."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from app.proxy import ProxyError, parse_proxy


def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8-sig").splitlines()


def _set_key(lines: list[str], key: str, value: str) -> list[str]:
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    result: list[str] = []
    replaced = False
    for line in lines:
        if pattern.match(line):
            if value and not replaced:
                result.append(f"{key}={value}")
                replaced = True
            continue
        result.append(line)
    if value and not replaced:
        if result and result[-1].strip():
            result.append("")
        result.append(f"{key}={value}")
    return result


def _write_lines(path: Path, lines: list[str]) -> None:
    text = "\n".join(lines).rstrip("\n") + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def _ask(prompt: str, current: str) -> str:
    suffix = f" [{current}]" if current else ""
    try:
        answer = input(f"{prompt}{suffix}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nОтменено.")
        raise SystemExit(130)
    if not answer:
        return current
    if answer.lower() in {"-", "none", "нет", "off", "clear"}:
        return ""
    return answer


def _validate(value: str, label: str) -> bool:
    try:
        proxy = parse_proxy(value)
    except ProxyError as exc:
        print(f"  ! {label}: {exc}")
        return False
    if proxy is None:
        return True
    print(f"  {label}: {proxy.describe()} — формат верный")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Настройка прокси в .env")
    parser.add_argument("--env", default=".env", help="путь к .env")
    parser.add_argument("--tg", help="прокси для Telegram (без вопросов)")
    parser.add_argument("--gemini", help="прокси для Gemini (без вопросов)")
    parser.add_argument("--clear", action="store_true", help="удалить прокси из .env")
    args = parser.parse_args(argv)

    env_path = Path(args.env)
    if not env_path.exists():
        print(f"Не найден {env_path}. Сначала скопируй .env.example -> .env")
        return 2

    lines = _read_lines(env_path)
    current_tg = ""
    current_gemini = ""
    for line in lines:
        match = re.match(r"^\s*(TG_PROXY_URL|GEMINI_PROXY_URL)\s*=\s*(.*)$", line)
        if match:
            if match.group(1) == "TG_PROXY_URL":
                current_tg = match.group(2).strip()
            else:
                current_gemini = match.group(2).strip()

    if args.clear:
        tg_value = gemini_value = ""
    elif args.tg is not None or args.gemini is not None:
        tg_value = args.tg or ""
        gemini_value = args.gemini or ""
    else:
        print("Прокси для Telegram (обязательно в РФ).")
        print("Примеры:")
        print("  socks5://user:pass@127.0.0.1:1080")
        print("  http://user:pass@127.0.0.1:8080")
        print("  mtproxy://SECRET@1.2.3.4:443")
        print("  tg://proxy?server=1.2.3.4&port=443&secret=SECRET")
        print("Пусто — оставить как есть; '-' — удалить.\n")
        while True:
            tg_value = _ask("TG_PROXY_URL", current_tg)
            if not tg_value or _validate(tg_value, "Telegram"):
                break
            print("  Попробуй ещё раз.\n")

        if tg_value:
            proxy = parse_proxy(tg_value)
            if proxy is not None and proxy.is_mtproxy:
                print(
                    "\nMTProxy работает только с Telegram. Для Gemini нужен отдельный "
                    "SOCKS5/HTTP-прокси или VPN."
                )
                while True:
                    gemini_value = _ask("GEMINI_PROXY_URL", current_gemini)
                    if not gemini_value or _validate(gemini_value, "Gemini"):
                        break
                    print("  Попробуй ещё раз.\n")
            else:
                print("\nЭтот прокси подойдёт и для Telegram, и для Gemini.")
                gemini_value = _ask(
                    "GEMINI_PROXY_URL (Enter — использовать тот же прокси)", current_gemini
                )
        else:
            gemini_value = current_gemini

    lines = _set_key(lines, "TG_PROXY_URL", tg_value)
    lines = _set_key(lines, "GEMINI_PROXY_URL", gemini_value)
    _write_lines(env_path, lines)

    print(
        "\nСовет: если Telegram не подключается, запусти proxytest.bat. "
        "Иногда тот же прокси работает, если заменить socks5:// на http://."
    )
    print("\nГотово, .env обновлён.")
    if tg_value:
        print(f"  TG_PROXY_URL={tg_value}")
    else:
        print("  TG_PROXY_URL удалён")
    if gemini_value:
        print(f"  GEMINI_PROXY_URL={gemini_value}")
    else:
        print("  GEMINI_PROXY_URL удалён")
    print("\nДальше: START.bat (или login.bat, если ещё не входил в аккаунт).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
