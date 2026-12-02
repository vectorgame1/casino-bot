import asyncio
import io
import logging
import os
import random
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    KeyboardButton,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from PIL import Image, ImageDraw, ImageFont

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "10000"))
DB_PATH = Path(__file__).resolve().parent / "tokens.db"
DEFAULT_AUTORIA_URL = "https://tnc-wallet.onrender.com"
AUTORIA_URL = (os.getenv("AUTORIA_URL") or os.getenv("WEBAPP_URL") or DEFAULT_AUTORIA_URL).strip()

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger("autoria.bot")


def normalize_base_url(value: str) -> str:
    candidate = (value or "").strip().rstrip("/") or DEFAULT_AUTORIA_URL
    if "://" not in candidate:
        candidate = "https://" + candidate.lstrip("/")
    parts = urlsplit(candidate)
    if not parts.netloc or parts.scheme not in ("http", "https"):
        logger.error("Invalid AUTORIA_URL=%r; using default AUTORIA URL", value)
        parts = urlsplit(DEFAULT_AUTORIA_URL)
    path = parts.path.rstrip("/")
    for suffix in ("/app/garage", "/app", "/webapp"):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
            break
    return urlunsplit(("https", parts.netloc, path, "", "")).rstrip("/")


BASE_URL = normalize_base_url(AUTORIA_URL)


def app_url(view: str = "home") -> str:
    routes = {
        "market": "/app/market/",
        "race": "/app/race/",
        "catalog": "/app/garage/?view=catalog",
        "profile": "/app/garage/?view=profile",
    }
    return BASE_URL + routes.get(view, "/app/garage/")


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


class CaptchaState(StatesGroup):
    waiting = State()


bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
DB: aiosqlite.Connection | None = None


async def init_db() -> None:
    global DB
    DB = await aiosqlite.connect(DB_PATH)
    DB.row_factory = aiosqlite.Row
    await DB.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            balance REAL DEFAULT 0,
            balance_tnc REAL DEFAULT 0,
            captcha_passed INTEGER DEFAULT 0
        )
    """)
    await DB.commit()
    logger.info("Existing user database initialized without resetting balances")


def make_captcha(code: str) -> bytes:
    img = Image.new("RGB", (480, 180), (12, 22, 40))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 94)
    except OSError:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), code, font=font)
    x = (480 - (bbox[2] - bbox[0])) // 2
    y = (180 - (bbox[3] - bbox[1])) // 2 - 12
    draw.text((x, y), code, font=font, fill=(245, 250, 255))
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


async def send_captcha(message: Message, state: FSMContext) -> None:
    code = str(random.randint(1000, 9999))
    await state.update_data(code=code)
    await state.set_state(CaptchaState.waiting)
    await message.answer_photo(
        BufferedInputFile(make_captcha(code), "autoria-check.png"),
        caption="🔐 <b>Проверка входа</b>\nВведи четыре цифры с картинки, чтобы открыть AUTORIA.",
    )


async def show_main_menu(message: Message, greeting: bool = True) -> None:
    name = message.from_user.first_name if message.from_user else "коллекционер"
    greeting_text = f"Привет, {name}!" if greeting else "ТВОЙ АВТОМОБИЛЬНЫЙ МИР"
    await message.answer(
        f"<b>{greeting_text}</b>\n\n"
        "<b>AUTORIA — THE AUTOMOTIVE COLLECTION</b>\n"
        "Собирай автомобильные легенды, выполняй квесты и запускай гонки.\n\n"
        "Выбери большой раздел в меню ниже. Mini App откроется на весь экран.",
        reply_markup=main_keyboard(),
    )


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    if DB is None or message.from_user is None:
        await message.answer("Сервис запускается. Попробуй ещё раз через минуту.")
        return
    user_id = message.from_user.id
    await DB.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
    await DB.commit()
    cur = await DB.execute("SELECT captcha_passed FROM users WHERE user_id=?", (user_id,))
    user = await cur.fetchone()
    if user and user["captcha_passed"]:
        await state.clear()
        await show_main_menu(message)
    else:
        await send_captcha(message, state)


@dp.message(CaptchaState.waiting)
async def captcha_check(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if message.from_user is None or DB is None:
        return
    try:
        await message.delete()
    except Exception:
        logger.debug("Could not delete captcha response", exc_info=True)
    if message.text and message.text.strip() == str(data.get("code", "")):
        await state.clear()
        # Preserve the existing one-time welcome credit behavior; never reset returning users.
        await DB.execute(
            "UPDATE users SET captcha_passed=1, balance=CASE WHEN balance=0 THEN 5000 ELSE balance END WHERE user_id=?",
            (message.from_user.id,),
        )
        await DB.commit()
        await message.answer("✅ <b>Проверка пройдена.</b>")
        await show_main_menu(message)
    else:
        await message.answer("❌ Код не совпал. Попробуй ещё раз.")
        await send_captcha(message, state)


@dp.message(Command("menu"))
async def menu_command(message: Message) -> None:
    if DB is None or message.from_user is None:
        return
    cur = await DB.execute("SELECT captcha_passed FROM users WHERE user_id=?", (message.from_user.id,))
    user = await cur.fetchone()
    if user and user["captcha_passed"]:
        await show_main_menu(message, greeting=False)
    else:
        await message.answer("Сначала пройди проверку через /start.")


@dp.message(Command("help"))
@dp.message(F.text == "ℹ️ ПОМОЩЬ")
async def help_command(message: Message) -> None:
    await message.answer(
        "<b>AUTORIA · ПОМОЩЬ</b>\n\n"
        "🚘 Гараж — коллекция и ежедневный подарок.\n"
        "🏎 Автосалон — каталог автомобилей.\n"
        "⇄ Рынок — предложения и обмены.\n"
        "🏁 Гонки — аркадный заезд в браузере.\n"
        "👤 Профиль — твой прогресс.\n\n"
        "Команды: /start, /menu, /help.",
        reply_markup=main_keyboard(),
    )


async def api_user(request: web.Request) -> web.Response:
    if DB is None:
        return web.json_response({"success": False, "error": "Database unavailable"}, status=503)
    try:
        cur = await DB.execute(
            "SELECT balance, balance_tnc FROM users ORDER BY user_id LIMIT 1"
        )
        user = await cur.fetchone()
        if user:
            return web.json_response({
                "success": True,
                "user": {"balance": user["balance"], "balance_tnc": user["balance_tnc"]},
            })
        return web.json_response({"success": False, "error": "No users"})
    except Exception:
        logger.exception("Legacy user API failed")
        return web.json_response({"success": False, "error": "Internal error"}, status=500)


async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "autoria-telegram-bot"})


async def start_web() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_post("/api/user", api_user)
    webapp_dir = Path(__file__).resolve().parent / "webapp"
    if webapp_dir.exists():
        app.router.add_static("/webapp/", webapp_dir, show_index=True)
    runner = web.AppRunner(app, access_log=logger)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("AUTORIA health server listening on port %s", PORT)
    return runner


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not configured")
    await init_db()
    runner = await start_web()
    try:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="AUTORIA", web_app=WebAppInfo(url=app_url()))
            )
        except Exception:
            logger.exception("Could not set Telegram app menu button; reply keyboard remains available")
        logger.info("Starting AUTORIA Telegram bot polling")
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        if DB is not None:
            await DB.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
