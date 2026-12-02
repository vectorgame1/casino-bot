import asyncio
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    KeyboardButton,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "10000"))
DB_PATH = Path(__file__).resolve().parent / "tokens.db"
DEFAULT_AUTORIA_URL = "https://tnc-wallet.onrender.com"
AUTORIA_URL = (os.getenv("AUTORIA_URL") or os.getenv("WEBAPP_URL") or DEFAULT_AUTORIA_URL).strip().rstrip("/")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("autoria.bot")

bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher()
db: aiosqlite.Connection | None = None


def normalize_base_url(value: str) -> str:
    # Render environment variables are sometimes entered without the URL scheme.
    # Normalize those safely, and never crash the bot process on a bad optional value.
    candidate = (value or "").strip().rstrip("/")
    if not candidate:
        candidate = DEFAULT_AUTORIA_URL
    if "://" not in candidate:
        candidate = "https://" + candidate.lstrip("/")
    parts = urlsplit(candidate)
    if not parts.netloc or parts.scheme not in ("http", "https"):
        logger.error("Invalid AUTORIA_URL=%r; falling back to default AUTORIA URL", value)
        parts = urlsplit(DEFAULT_AUTORIA_URL)
    path = parts.path.rstrip("/")
    for suffix in ("/app/garage", "/app", "/webapp"):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
            break
    # Telegram Mini App URLs must use HTTPS.
    return urlunsplit(("https", parts.netloc, path, "", "")).rstrip("/")


BASE_URL = normalize_base_url(AUTORIA_URL)


def app_url(view: str = "home") -> str:
    if view == "market":
        return BASE_URL + "/app/market/"
    if view == "race":
        return BASE_URL + "/app/race/"
    if view == "catalog":
        return BASE_URL + "/app/garage/?view=catalog"
    if view == "profile":
        return BASE_URL + "/app/garage/?view=profile"
    return BASE_URL + "/app/garage/"


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚘 ОТКРЫТЬ ГАРАЖ", web_app=WebAppInfo(url=app_url()))],
            [
                KeyboardButton(text="🏎 АВТОСАЛОН", web_app=WebAppInfo(url=app_url("catalog"))),
                KeyboardButton(text="⇄ РЫНОК", web_app=WebAppInfo(url=app_url("market"))),
            ],
            [
                KeyboardButton(text="🏁 ГОНКИ", web_app=WebAppInfo(url=app_url("race"))),
                KeyboardButton(text="👤 ПРОФИЛЬ", web_app=WebAppInfo(url=app_url("profile"))),
            ],
            [KeyboardButton(text="ℹ️ ПОМОЩЬ")],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Открой AUTORIA на весь экран",
    )


async def init_db() -> None:
    global db
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    # Keep the existing table and balances intact; only ensure a compatible schema exists.
    await db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            balance REAL DEFAULT 0,
            balance_tnc REAL DEFAULT 0,
            captcha_passed INTEGER DEFAULT 0
        )
    """)
    await db.commit()
    logger.info("AUTORIA bot database ready")


async def ensure_user(message: Message) -> None:
    if db is None or message.from_user is None:
        return
    await db.execute(
        "INSERT OR IGNORE INTO users (user_id) VALUES (?)",
        (message.from_user.id,),
    )
    await db.commit()


async def show_home(message: Message, greeting: bool = True) -> None:
    await ensure_user(message)
    first_name = (message.from_user.first_name or "коллекционер") if message.from_user else "коллекционер"
    greeting_line = f"Привет, {first_name}!" if greeting else "ТВОЙ АВТОМОБИЛЬНЫЙ МИР"
    await message.answer(
        f"<b>{greeting_line}</b>\n\n"
        "<b>AUTORIA — THE AUTOMOTIVE COLLECTION</b>\n"
        "Собирай автомобильные легенды, изучай модели, выполняй квесты "
        "и запускай гонки прямо в Telegram.\n\n"
        "Нажми большую кнопку ниже — приложение откроется на весь экран.",
        reply_markup=main_keyboard(),
    )


@dp.message(CommandStart())
async def start_handler(message: Message) -> None:
    await show_home(message)


@dp.message(Command("menu"))
async def menu_handler(message: Message) -> None:
    await show_home(message, greeting=False)


@dp.message(Command("help"))
@dp.message(F.text == "ℹ️ ПОМОЩЬ")
async def help_handler(message: Message) -> None:
    await message.answer(
        "<b>AUTORIA · ПОМОЩЬ</b>\n\n"
        "🚘 Гараж — твоя коллекция и ежедневные задания.\n"
        "🏎 Автосалон — каталог автомобильных моделей.\n"
        "⇄ Рынок — предложения и обмены.\n"
        "🏁 Гонки — браузерный аркадный режим.\n"
        "👤 Профиль — прогресс коллекционера.\n\n"
        "Команды: /start, /menu, /help.",
        reply_markup=main_keyboard(),
    )


async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "autoria-telegram-bot"})


async def start_web_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app, access_log=logger)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("Health server listening on port %s", PORT)
    return runner


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not configured")
    await init_db()
    runner = await start_web_server()
    try:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="AUTORIA",
                    web_app=WebAppInfo(url=app_url()),
                )
            )
        except Exception:
            logger.exception("Could not set Telegram app menu button; reply keyboard remains available")
        logger.info("Starting AUTORIA Telegram bot")
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        if db is not None:
            await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
