# TG → Gemini → канал

Скрипт-юзербот (MTProto, **не бот**) читает посты из каналов-источников, отсеивает рекламу и дубли,
переписывает текст через Gemini и публикует результат в твой канал **с твоего аккаунта**.

Твои каналы уже прописаны в `config.yaml`:

- источники: `https://t.me/+Pyaaiu4HQpYzYTdi` (приватный, скрипт вступит сам) и `https://t.me/steamborisov`
- приёмник: `https://t.me/lazy_loot`

---

## Что умеет

- **Реклама**: быстрые эвристики (`erid`, `промокод`, «на правах рекламы») + классификация Gemini.
- **Дубли текста**: точные (хеш текста) и смысловые (эмбеддинги Gemini, косинус ≥ 0.93).
- **Дубли медиа**: точный `unique_id` **и** перцептивный dHash картинки. Если то же фото/видео
  перезалили с другим текстом, пережали или изменили размер — пост всё равно считается дублем.
  Работает и между разными источниками.
- **Рерайт**: сохраняет факты, цифры, ссылки; убирает призывы подписаться и упоминания канала-источника.
  Gemini возвращает пост по структуре: короткий **заголовок** → 1–4 **абзаца** через пустую строку →
  **финальная строка**. В каждом посте 2–4 эмодзи, чтобы он не выглядел пустым. Если модель забыла
  эмодзи или склеила всё в одну «простыню» — скрипт сам добавляет эмодзи и разбивает на абзацы.
  Валидация ответа: если Gemini сгенерировал ерунду — второй запрос; если и он плохой, пост
  пропускается (можно разрешить публикацию оригинала через `rewrite.fallback_to_original`).
- **Медиа**: одиночные фото/видео и альбомы (до 10 файлов) перезаливаются с новой подписью.
- **Надёжность**: SQLite-очередь повторов, FloodWait, graceful shutdown, идемпотентность
  (после падения пост не опубликуется дважды), защита от суточного переполнения канала.
- **Прокси**: MTProxy, SOCKS5, SOCKS4, HTTP — отдельно для Telegram и для Gemini.

---

## Установка (Windows)

```powershell
cd tg-gemini-reposter
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
notepad .env
```

Нужен Python 3.11+ (проверено на 3.14).

### 1. Telegram API

Зайди на <https://my.telegram.org> → **API development tools** → создай приложение.
Оттуда возьми `api_id` и `api_hash` и впиши в `.env`.

### 2. Ключ Gemini

<https://aistudio.google.com/apikey> → Create API key → впиши в `GEMINI_API_KEY`.

### 3. Прокси (для РФ обязательно)

В `.env` задай один из вариантов:

```env
# MTProxy — только для Telegram
TG_PROXY_URL=mtproxy://SECRET@1.2.3.4:443
# или ссылкой из Telegram:
TG_PROXY_URL=tg://proxy?server=1.2.3.4&port=443&secret=SECRET

# SOCKS5 — и Telegram, и Gemini (лучший вариант)
TG_PROXY_URL=socks5://user:pass@127.0.0.1:1080

# HTTP
TG_PROXY_URL=http://user:pass@127.0.0.1:8080
```

Если стоит **MTProxy**, для Gemini нужен отдельный прокси или VPN:

```env
GEMINI_PROXY_URL=socks5://user:pass@127.0.0.1:1080
```

Если задан SOCKS5/HTTP `TG_PROXY_URL`, он автоматически используется и для Gemini.

Проще всего не редактировать `.env` руками, а запустить **`proxy.bat`** — он спросит
ссылку на прокси, проверит формат и запишет всё сам.

После настройки запусти **`proxytest.bat`**: он покажет, пропускает ли прокси именно
Telegram DC. Бывает, что SOCKS5-режим Telegram не пускает, а тот же прокси в режиме
HTTP CONNECT — пускает. Тогда замени в `.env` `socks5://` на `http://` (host, port,
логин и пароль те же). `proxytest.bat` сам это проверит и подскажет.

### 4. Права в канале

Аккаунт из `.env` должен быть **администратором** `@lazy_loot` с правом
«Публикация сообщений». Иначе отправка не пройдёт.

---

## Запуск

Самый простой способ — двойной клик по файлам в папке проекта:

| Файл | Что делает |
|---|---|
| `proxy.bat` | спрашивает прокси и записывает его в `.env` |
| `proxytest.bat` | проверяет, пропускает ли прокси именно Telegram |
| `login.bat` | вход в аккаунт (один раз) |
| `check.bat` | проверка конфига, прокси, Telegram и Gemini |
| `START.bat` | обычный запуск (слушает каналы) |

`START.bat` понимает аргументы, поэтому пробный прогон можно сделать так:

```powershell
.\START.bat run --once --dry-run
```

Или через Python:

```powershell
# 1. Войти в аккаунт (один раз; спросит телефон, код, пароль 2FA)
#    Номер можно заранее вписать в .env: TG_PHONE=+79991234567
python main.py login

# 2. Проверить конфиг, прокси, Telegram и Gemini
python main.py check

# 3. Пробный прогон: Gemini работает, но в канал ничего не пишется
python main.py run --once --dry-run

# 4. Один реальный проход.
#    На первом запуске история пропускается (bootstrap_skip_history: true),
#    поэтому скрипт начнёт с новых постов. Чтобы взять последние N старых,
#    поставь bootstrap_skip_history: false в config.yaml.
python main.py run --once

# 5. Постоянная работа
python main.py run
```

Остановка — `Ctrl+C`. После перезапуска скрипт сам догонит пропущенное.

Полезное:

```powershell
python main.py stats                  # статистика по базе
python main.py run --config D:\cfg\config.yaml
```

### Если `.bat` пишет «is not recognized as an internal or external command»

Это почти всегда старый файл, сохранённый в UTF-8 с кириллицей: `cmd.exe` разбирает
такой файл как команды. В проекте все `.bat` уже перезаписаны в ASCII + CRLF.

Что делать:

1. Закрой все старые чёрные окна.
2. Запусти именно **`START.bat`** из `C:\Users\user\tg-gemini-reposter`.
3. Если ошибка осталась — запусти напрямую, без `.bat`:

   ```powershell
   cd C:\Users\user\tg-gemini-reposter
   .\.venv\Scripts\python.exe main.py stats
   ```

   Если эта команда работает, а `.bat` нет — удали старый `.bat` и создай заново
   (или просто пользуйся командой выше).

Не редактируй `.bat` в Блокноте: он сохранит файл в UTF-8 и всё сломается снова.

---

## Как это работает

1. При старте скрипт вступает в приватные каналы по инвайт-ссылкам (если ещё не состоит).
2. При первом запуске история **пропускается** (`bootstrap_skip_history: true`) — начинаем с новых постов.
3. Новый пост проходит цепочку:
   - фильтр пустых/слишком коротких;
   - эвристики рекламы;
   - дедупликация: точный хеш текста → точный хеш медиа → перцептивный dHash медиа → эмбеддинги;
   - Gemini: `is_ad`, `relevant`, `headline`, `body`, `closing` в строгом JSON;
   - проверка рерайта (длина, запрещённые фразы, «текст не изменился») и формата (эмодзи, абзацы);
   - публикация в канал с учётом лимитов Telegram и антифлуда.
4. Если Gemini/Telegram временно недоступны — пост уходит в очередь повторов
   (экспоненциальная задержка, до 6 попыток). Текст рерайта сохраняется, повторно
   Gemini не вызывается.
5. Всё состояние — в `data/reposter.db`. Удалишь базу — сбросишь историю дублей.

### Формат поста

Gemini просят вернуть три части, а скрипт собирает их через пустую строку:

```text
📈 Короткий заголовок (3–10 слов)

Первый абзац: суть новости.

Второй абзац: детали, цифры, контекст. 🔍

Финальная строка или вопрос к читателю 👇
```

- `headline` — заголовок с эмодзи;
- `body` — 1–4 абзаца, между ними пустая строка;
- `closing` — вывод/вопрос/ключевой факт, может быть пустым.

Если Gemini вернул текст без эмодзи или без абзацев, скрипт **не выбрасывает пост**:
`polish_format()` добавляет эмодзи и разбивает «простыню» на заголовок и абзацы.
Жёстко отклоняются только смысловые проблемы: пустой текст, потеря фактов, запрещённые фразы.

### Настройки, которые чаще всего крутят (`config.yaml`)

| Параметр | Смысл |
|---|---|
| `telegram.min_interval_seconds` | пауза между постами (антифлуд), по умолчанию 45 с |
| `telegram.max_posts_per_day` | суточный предохранитель |
| `telegram.bootstrap_skip_history` | `false` — обработать последние `catchup_limit` постов при первом запуске |
| `filters.dedupe_similarity` | порог смыслового дубля (выше — строже) |
| `filters.media_dedupe_days` | сколько дней помнить одинаковые медиа |
| `filters.media_phash_distance` | допустимое расхождение dHash (0–64). `0` — только точь-в-точь, `8` — ловит пережатые копии |
| `rewrite.language` | `auto` / `ru` / `en` … |
| `publish.dry_run` | `true` — только логировать |
| `publish.signature` | подпись в конце каждого поста |

---

## Важно знать

- **Это юзербот.** Автоматизация пользовательского аккаунта может нарушать правила Telegram.
  Не ставь интервал в 1–2 секунды и не лей десятки постов в час — рискуешь аккаунтом.
- **Одна сессия — один процесс.** Не запускай два экземпляра на одном `.session`.
- **Файл сессии = полный доступ к аккаунту.** `data/userbot.session` и `.env` никому не отправляй.
- **Инвайт-ссылка может протухнуть.** Тогда в логах будет «Инвайт-ссылка недействительна» —
  попроси новую или добавь аккаунт в канал вручную.
- **Защищённый контент.** Если канал запрещает сохранение медиа, картинки не скачаются —
  текст всё равно опубликуется.
- **Лимиты Gemini.** На бесплатном тарифе возможны 429 — скрипт подождёт и повторит.
- **Подпись к медиа** ограничена 1024 символами, текст — 4096. Скрипт режет по границам
  предложений и отправляет остаток следующим сообщением.

---

## Если что-то не работает

| Симптом | Что делать |
|---|---|
| `Ключ Gemini отклонён (401/403)` | проверь `GEMINI_API_KEY`, регион, `GEMINI_PROXY_URL` |
| `Модель не найдена (404)` | поменяй `gemini.model` (актуальная: `gemini-3.5-flash-lite`) |
| `Gemini 503 high demand` | модель перегружена; подожди или поставь `gemini-3.5-flash-lite` |
| `User location is not supported` | Gemini нужен не российский IP: задай `GEMINI_PROXY_URL` |
| `Инвайт-ссылка недействительна` | нужна свежая ссылка-приглашение |
| `Нет права post_messages` | выдай аккаунту админку в `@lazy_loot` |
| `FloodWait` | ничего, скрипт сам ждёт; увеличь `min_interval_seconds` |
| Прокси есть, но Telegram не подключается | запусти `proxytest.bat`: если DC fail — прокси не пропускает Telegram, нужен MTProxy/другой SOCKS5/VPN |
| Прокси не подключается | проверь формат, запусти `proxytest.bat` |
| Постов нет | проверь `bootstrap_skip_history` и что в источниках появились новые посты |
| Хочу переобработать всё | останови скрипт, удали `data/reposter.db`, запусти снова |

Логи: `logs/reposter.log` (ротация 10 МБ × 5).

---

## Запуск на сервере (Ubuntu / Debian)

Подойдёт самый дешёвый VPS. Если сервер находится в ЕС (Германия, Нидерланды и т.п.),
Telegram и Gemini обычно работают **без прокси**. Если сервер в РФ — прокси обязателен,
как и на Windows.

### 1. Подготовка системы

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git
sudo timedatectl set-timezone Europe/Moscow   # по желанию
```

Создай отдельного пользователя, чтобы бот не работал от root:

```bash
sudo adduser --disabled-password --gecos "" reposter
```

### 2. Код и зависимости

```bash
sudo mkdir -p /opt/tg-gemini-reposter
sudo chown reposter:reposter /opt/tg-gemini-reposter
sudo -u reposter git clone https://github.com/CukaNight/tg_reposter_gemini.git /opt/tg-gemini-reposter
cd /opt/tg-gemini-reposter
sudo -u reposter python3 -m venv .venv
sudo -u reposter .venv/bin/pip install --upgrade pip
sudo -u reposter .venv/bin/pip install -r requirements.txt
```

### 3. Секреты и сессия

```bash
sudo -u reposter cp .env.example .env
sudo -u reposter nano .env       # TG_API_ID, TG_API_HASH, GEMINI_API_KEY, прокси
sudo chmod 600 .env
```

Два варианта входа:

**A. Войти прямо на сервере** (нужен доступ к телефону):

```bash
cd /opt/tg-gemini-reposter
sudo -u reposter .venv/bin/python main.py login
```

**B. Перенести сессию с Windows.** Останови бота на Windows, затем скопируй
`data/userbot.session` в `/opt/tg-gemini-reposter/data/` и выставь права:

```bash
sudo chown reposter:reposter /opt/tg-gemini-reposter/data/userbot.session
sudo chmod 600 /opt/tg-gemini-reposter/data/userbot.session
```

> Файл сессии = полный доступ к аккаунту. Передавай только по SSH/SCP, не через
> мессенджеры и не коммить в Git.

### 4. Проверка

```bash
cd /opt/tg-gemini-reposter
sudo -u reposter .venv/bin/python main.py check
sudo -u reposter .venv/bin/python main.py run --once --dry-run
```

`check` должен показать аккаунт, целевой канал, право публикации и `Gemini: OK`.
Dry-run ничего не пишет в канал.

### 5. systemd-сервис

Готовый пример лежит в `deploy/tg-reposter.service`:

```bash
sudo cp deploy/tg-reposter.service /etc/systemd/system/tg-reposter.service
sudo nano /etc/systemd/system/tg-reposter.service   # проверь пути и пользователя
sudo systemctl daemon-reload
sudo systemctl enable --now tg-reposter
sudo systemctl status tg-reposter
```

Логи:

```bash
journalctl -u tg-reposter -f          # системный лог
tail -f logs/reposter.log             # лог приложения
```

Остановка / перезапуск:

```bash
sudo systemctl stop tg-reposter
sudo systemctl restart tg-reposter
```

### 6. Обновление

```bash
cd /opt/tg-gemini-reposter
sudo systemctl stop tg-reposter
sudo -u reposter git pull
sudo -u reposter .venv/bin/pip install -r requirements.txt
sudo systemctl start tg-reposter
```

### Важно для сервера

- **Один процесс на сессию.** Не запускай одновременно Windows-версию и сервер с одним
  и тем же `userbot.session` — Telegram отключит сессию.
- **Прокси.** Если сервер в ЕС, оставь `TG_PROXY_URL` пустым и проверь
  `python proxy_test.py`. Если Telegram не открывается — добавь прокси как на Windows.
- **Gemini и регион.** При `User location is not supported` задай `GEMINI_PROXY_URL`.
- **Диск.** Медиа скачиваются во временную папку и удаляются после отправки; база и логи
  занимают мегабайты. Следи за местом: `df -h`.
- **Права.** `.env`, `data/` и `logs/` должны принадлежать пользователю сервиса.
  Не коммить их в Git: они уже в `.gitignore`.

---

## Тесты

```powershell
python -m unittest discover -s tests -v
```

Покрыто: нормализация текста, нарезка под лимиты Telegram, валидация рерайта и формата,
перцептивный dHash медиа, прокси, парсинг ссылок, группировка альбомов, дедупликация
и очередь повторов.

---

## Структура

```
main.py                 CLI: login / check / run / stats
setup_proxy.py          запись прокси в .env (proxy.bat)
proxy_test.py           проверка, пропускает ли прокси Telegram DC
config.yaml             каналы, лимиты, промпт-настройки
.env                    секреты и прокси (не коммитить)
app/config.py           загрузка и валидация конфига
app/proxy.py            MTProxy / SOCKS / HTTP
app/gemini.py           REST-клиент Gemini (JSON-схема + эмбеддинги)
app/prompts.py          системный промпт и схема ответа
app/media.py            dHash медиа (thumbnail → перцептивный хеш)
app/telegram_app.py     Telethon: вход, инвайты, catch-up, альбомы, воркер
app/pipeline.py         фильтры, дедуп, рерайт, публикация
app/publisher.py        отправка текста/медиа, FloodWait, лимиты
app/db.py               SQLite: посты, источники, очередь повторов
app/textutils.py        нормализация, хеши, похожесть, формат, нарезка
deploy/                 пример systemd-сервиса для сервера
tests/                  unit-тесты без сети
```
