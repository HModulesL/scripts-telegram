"""
Hikka Modules Bot
Мониторит GitHub репозитории на наличие новых модулей Hikka
и публикует их в Telegram канал @BModulesL

Установка зависимостей:
    pip install python-telegram-bot aiohttp

Запуск:
    python hikka_module_bot.py
"""

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError

# ─────────────────────────────────────────────
# НАСТРОЙКИ  (заполни перед запуском)
# ─────────────────────────────────────────────

BOT_TOKEN = "YOUR_BOT_TOKEN"          # токен от @BotFather
CHANNEL_ID = "@BModulesL"             # твой канал

# Репозитории для мониторинга: "owner/repo"  (можно добавлять сколько угодно)
REPOS = [
    "hikariatama/ftg",                # официальный FTG/Hikka репо
    "coddrago/heroku",                # популярные пак-модули
    # "другой/репо",
]

# Интервал проверки в секундах (3600 = каждый час)
CHECK_INTERVAL = 3600

# Файл для хранения уже опубликованных модулей
STATE_FILE = "published_modules.json"

# GitHub API токен (необязательно, но снимает лимит запросов 60→5000/ч)
GITHUB_TOKEN = ""   # "ghp_xxxxxxxxxxxxx"

# ─────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# Хранилище опубликованных модулей
# ──────────────────────────────────────────────

def load_state() -> dict:
    if Path(STATE_FILE).exists():
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


# ──────────────────────────────────────────────
# GitHub API
# ──────────────────────────────────────────────

def github_headers() -> dict:
    h = {"Accept": "application/vnd.github+json"}
    if GITHUB_TOKEN:
        h["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return h


async def fetch_repo_python_files(session: aiohttp.ClientSession, repo: str) -> list[dict]:
    """Возвращает список .py файлов из корня репозитория."""
    url = f"https://api.github.com/repos/{repo}/git/trees/HEAD?recursive=1"
    async with session.get(url, headers=github_headers()) as resp:
        if resp.status != 200:
            log.warning("GitHub вернул %s для %s", resp.status, repo)
            return []
        data = await resp.json()

    files = []
    for item in data.get("tree", []):
        if item["type"] == "blob" and item["path"].endswith(".py"):
            files.append(item)
    return files


async def fetch_file_content(session: aiohttp.ClientSession, repo: str, path: str) -> str | None:
    """Скачивает raw-содержимое файла."""
    url = f"https://raw.githubusercontent.com/{repo}/HEAD/{path}"
    async with session.get(url) as resp:
        if resp.status != 200:
            return None
        return await resp.text(errors="replace")


async def get_latest_commit_date(session: aiohttp.ClientSession, repo: str, path: str) -> str:
    """Возвращает дату последнего коммита файла (ISO строка)."""
    url = f"https://api.github.com/repos/{repo}/commits?path={path}&per_page=1"
    async with session.get(url, headers=github_headers()) as resp:
        if resp.status != 200:
            return ""
        data = await resp.json()
        if data:
            return data[0]["commit"]["committer"]["date"]
    return ""


# ──────────────────────────────────────────────
# Парсинг Hikka-метаданных из кода
# ──────────────────────────────────────────────

META_PATTERNS = {
    "name": re.compile(r'__module_name__\s*=\s*["\'](.+?)["\']'),
    "version": re.compile(r'__version__\s*=\s*[\("]?([\d\., ]+?)[\)"]'),
    "author": re.compile(r'__author__\s*=\s*["\'](.+?)["\']'),
    "description": re.compile(r'"""(.+?)"""', re.DOTALL),
}

# Hikka-модули обычно содержат этот импорт или базовый класс
HIKKA_MARKERS = [
    "from .. import loader",
    "from hikka import loader",
    "hikkatags",
    "@loader.command",
    "loader.Module",
]


def is_hikka_module(content: str) -> bool:
    return any(marker in content for marker in HIKKA_MARKERS)


def parse_meta(content: str) -> dict:
    meta = {}
    for key, pattern in META_PATTERNS.items():
        m = pattern.search(content)
        if m:
            value = m.group(1).strip()
            if key == "description":
                # берём только первые 200 символов описания
                value = value.splitlines()[0][:200].strip()
            meta[key] = value
    return meta


# ──────────────────────────────────────────────
# Форматирование поста
# ──────────────────────────────────────────────

def format_post(repo: str, path: str, meta: dict, raw_url: str, commit_date: str) -> str:
    name = meta.get("name") or Path(path).stem
    author = meta.get("author", "неизвестен")
    version = meta.get("version", "—")
    desc = meta.get("description", "")

    # Дата
    date_str = ""
    if commit_date:
        try:
            dt = datetime.fromisoformat(commit_date.replace("Z", "+00:00"))
            date_str = dt.strftime("%d.%m.%Y")
        except ValueError:
            date_str = commit_date[:10]

    install_url = f"https://mods.hikariatama.ru/view/{Path(path).name}"
    # Если репо не официальный FTG — даём прямую ссылку на raw
    if repo != "hikariatama/ftg":
        install_url = raw_url

    lines = [
        f"📦 <b>{name}</b>",
        "",
        f"👤 Автор: <code>{author}</code>",
        f"🔖 Версия: <code>{version}</code>",
    ]
    if date_str:
        lines.append(f"📅 Обновлено: {date_str}")
    if desc:
        lines.append(f"\n📝 {desc}")
    lines += [
        "",
        f"📂 Репо: <code>{repo}</code>",
        f"🔗 <a href=\"{raw_url}\">Raw файл</a>",
        "",
        f"⚙️ Установить: <code>.dlmod {raw_url}</code>",
    ]

    return "\n".join(lines)


# ──────────────────────────────────────────────
# Обновление индексного сообщения
# ──────────────────────────────────────────────

# ID сообщения со списком модулей (https://t.me/BModulesL/21)
INDEX_MESSAGE_ID = 21

# Файл для хранения текущего текста индексного сообщения (с HTML-ссылками)
INDEX_STATE_FILE = "index_message.txt"

# Начальный текст индексного сообщения — скопируй сюда текущее содержимое
# сообщения 21 с уже существующими ссылками в HTML-формате.
# Пример:
# INDEX_INITIAL_TEXT = """Список модулей:\n<a href="https://t.me/BModulesL/5">FunStatFarm</a>\n..."""
INDEX_INITIAL_TEXT = """Список модулей:
<a href="https://t.me/BModulesL/3">FunStatFarm</a>
<a href="https://t.me/BModulesL/5">QR-Code generator</a>
<a href="https://t.me/BModulesL/7">HQuotes</a>
<a href="https://t.me/BModulesL/9">ReadFile</a>
<a href="https://t.me/BModulesL/11">Fynora Storage Uploader</a>"""


def load_index_text() -> str:
    """Загружает текущий текст индекса из файла, или возвращает начальный."""
    if Path(INDEX_STATE_FILE).exists():
        with open(INDEX_STATE_FILE, "r", encoding="utf-8") as f:
            return f.read()
    # Первый запуск — сохраняем начальный текст
    save_index_text(INDEX_INITIAL_TEXT)
    return INDEX_INITIAL_TEXT


def save_index_text(text: str) -> None:
    """Сохраняет текущий текст индекса в файл."""
    with open(INDEX_STATE_FILE, "w", encoding="utf-8") as f:
        f.write(text)


async def update_index_message(bot: Bot, new_msg_id: int, module_name: str) -> None:
    """Добавляет новый модуль в индексное сообщение со списком."""
    try:
        current_text = load_index_text()

        # Добавляем новую строку со ссылкой
        new_line = f'<a href="https://t.me/{CHANNEL_ID.lstrip("@")}/{new_msg_id}">{module_name}</a>'
        updated_text = current_text.rstrip() + "\n" + new_line

        await bot.edit_message_text(
            chat_id=CHANNEL_ID,
            message_id=INDEX_MESSAGE_ID,
            text=updated_text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

        # Сохраняем обновлённый текст локально
        save_index_text(updated_text)
        log.info("📋 Индекс обновлён: добавлен %s → msg %d", module_name, new_msg_id)
    except TelegramError as e:
        log.error("Ошибка обновления индекса: %s", e)


# ──────────────────────────────────────────────
# Основная логика
# ──────────────────────────────────────────────

async def check_repo(
    session: aiohttp.ClientSession,
    bot: Bot,
    repo: str,
    state: dict,
) -> int:
    """Проверяет один репозиторий, публикует новые модули. Возвращает кол-во новых."""
    first_run = repo not in state          # True — репо видим впервые
    published = state.setdefault(repo, [])
    files = await fetch_repo_python_files(session, repo)
    new_count = 0

    for item in files:
        path = item["path"]
        sha = item["sha"]
        unique_key = f"{path}@{sha}"

        if unique_key in published:
            continue  # уже видели эту версию

        if first_run:
            # Первый запуск: молча запоминаем всё что есть, ничего не шлём
            published.append(unique_key)
            continue

        content = await fetch_file_content(session, repo, path)
        if not content or not is_hikka_module(content):
            published.append(unique_key)  # запомнить чтобы не трогать снова
            continue

        commit_date = await get_latest_commit_date(session, repo, path)
        meta = parse_meta(content)
        raw_url = f"https://raw.githubusercontent.com/{repo}/HEAD/{path}"
        text = format_post(repo, path, meta, raw_url, commit_date)

        try:
            sent = await bot.send_message(
                chat_id=CHANNEL_ID,
                text=text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            log.info("✅ Опубликован: %s / %s", repo, path)
            new_count += 1

            # Обновляем индексное сообщение со списком
            module_name = meta.get("name") or Path(path).stem
            await update_index_message(bot, sent.message_id, module_name)

            await asyncio.sleep(2)  # не спамим в канал
        except TelegramError as e:
            log.error("Ошибка отправки %s: %s", path, e)

        published.append(unique_key)

    if first_run:
        log.info(
            "📋 Первый запуск [%s]: запомнил %d файлов, публикаций не было. "
            "Со следующей проверки будут слаться только новые.",
            repo, len(published),
        )

    return new_count


async def run_check(bot: Bot) -> None:
    state = load_state()
    total_new = 0

    connector = aiohttp.TCPConnector(limit=10)
    async with aiohttp.ClientSession(connector=connector) as session:
        for repo in REPOS:
            log.info("Проверяю репо: %s", repo)
            try:
                n = await check_repo(session, bot, repo, state)
                total_new += n
            except Exception as e:
                log.error("Ошибка при проверке %s: %s", repo, e)

    save_state(state)
    log.info("Проверка завершена. Новых модулей: %d", total_new)


async def main() -> None:
    if BOT_TOKEN == "YOUR_BOT_TOKEN":
        print("⚠️  Укажи BOT_TOKEN в начале файла hikka_module_bot.py")
        return

    bot = Bot(token=BOT_TOKEN)
    me = await bot.get_me()
    log.info("Бот запущен: @%s", me.username)
    log.info("Репозитории: %s", REPOS)
    log.info("Канал: %s", CHANNEL_ID)

    while True:
        log.info("── Начинаю проверку GitHub ──")
        try:
            await run_check(bot)
        except Exception as e:
            log.error("Критическая ошибка в цикле: %s", e)

        log.info("Следующая проверка через %d сек.", CHECK_INTERVAL)
        await asyncio.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())
