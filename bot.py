# -*- coding: utf-8 -*-
"""
Колесо удачи: подписка на ОДИН канал + колесо + промокоды + ежедневная рассылка.
Токен берётся из переменной окружения BOT_TOKEN (на Render).
"""
import os
import json
import random
import secrets
import logging
import asyncio
from datetime import datetime, timedelta

from aiohttp import web

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                          MessageHandler, ContextTypes, filters)

# ==================== НАСТРОЙКИ ====================

SECTOR_WEIGHTS = {
    "200": 5,
    "300": 5,
    "400": 20,
    "500": 70,
    "1000": 0,
    "2000": 0,
    "3000": 0,
    "5000": 0,
}

BOT_USERNAME = os.environ.get("BOT_USERNAME", "my_wheel_bot")   # без @
WHEEL_URL = os.environ.get("WHEEL_URL", "https://example.onrender.com/wheel")
CHANNEL_USERNAME_1 = os.environ.get("CHANNEL_USERNAME_1", "@main_channel")   # личный канал, с @
REMIND_TIME = os.environ.get("REMIND_TIME", "13:00")   # по времени сервера (UTC)
REMIND_TEXT_NOT_SPUN = os.environ.get(
    "REMIND_TEXT_NOT_SPUN",
    "🎁 Ты ещё не крутил колесо удачи! Жми и забирай свой купон: https://t.me/" + BOT_USERNAME,
)
REMIND_TEXT_SPUN = os.environ.get(
    "REMIND_TEXT_SPUN",
    "🎟 Твой купон ждёт! Успей воспользоваться — записывайся на массаж ко мне: https://t.me/" + BOT_USERNAME,
)
TEST_USER_IDS = set(
    u for u in os.environ.get("TEST_USER_IDS", "").replace(" ", "").split(",") if u
)
PORT = int(os.environ.get("PORT", "10000"))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = "/data" if os.path.isdir("/data") else BASE_DIR


def _data_file(name):
    """Файлы промокодов и участников храним в /data — они переживут обновления кода."""
    dst = os.path.join(DATA_DIR, name)
    if not os.path.exists(dst):
        src = os.path.join(BASE_DIR, name)
        if os.path.exists(src):
            import shutil
            shutil.copyfile(src, dst)
    return dst


CODES_FILE = _data_file("codes.json")
BOOKINGS_FILE = _data_file("bookings.json")
PARTICIPANTS_FILE = _data_file("participants.json")
SPINS_FILE = _data_file("spins.json")
PRIZES_FILE = _data_file("prizes.json")
CERTS_DIR = os.path.join(BASE_DIR, "certs")

WELCOME_TEXT = "🎉 УРА! Подписка подтверждена! Крути колесо и забирай свой купон ко мне (@yapomyatyi) на массаж! Удачи🙌"
DENY_TEXT = (
    "📢 Привет! Меня зовут Андрей и я уже 9 лет занимаюсь массажем.\n"
    "Вся информация обо мне здесь 👉 @yapomyatyi.\n"
    "Подписывайся на мой канал и крути колесо, чтобы выиграть купон на визит ко мне."
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("wheel-bot")


# ==================== ФАЙЛЫ И ДАННЫЕ ====================

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


codes = load_json(CODES_FILE, {})
bookings = load_json(BOOKINGS_FILE, {})
participants = load_json(PARTICIPANTS_FILE, [])
spins = load_json(SPINS_FILE, {})
last_prizes = load_json(PRIZES_FILE, {})


def add_participant(user_id):
    if user_id not in participants:
        participants.append(user_id)
        save_json(PARTICIPANTS_FILE, participants)


def pick_sector():
    sectors = [s for s, w in SECTOR_WEIGHTS.items() if w > 0]
    if not sectors:
        return None
    weights = [SECTOR_WEIGHTS[s] for s in sectors]
    return random.choices(sectors, weights=weights, k=1)[0]


def book_code(sector):
    pool = codes.get(sector) or []
    if pool:
        code = pool.pop(0)
        save_json(CODES_FILE, codes)
        return code
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "POMYATYJ" + sector + "-" + "".join(secrets.choice(alphabet) for _ in range(6))


def create_booking(sector, code, user_id):
    token = secrets.token_urlsafe(16)
    bookings[token] = {"sector": sector, "code": code, "user_id": user_id}
    save_json(BOOKINGS_FILE, bookings)
    return token


def get_booking(token):
    return bookings.get(token)


# ==================== ПОДПИСКА НА КАНАЛ ====================

CHANNELS = (CHANNEL_USERNAME_1,)


async def is_subscribed(bot, user_id):
    """True, только если человек подписан на канал."""
    for channel in CHANNELS:
        try:
            member = await bot.get_chat_member(channel, user_id)
            if member.status not in ("member", "administrator", "creator"):
                return False
        except Exception:
            log.exception("Не удалось проверить подписку на %s — бот админ этого канала?", channel)
            return False
    return True


def sub_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Подписаться на канал",
                              url="https://t.me/" + CHANNEL_USERNAME_1.lstrip("@"))],
        [InlineKeyboardButton("✅ Я подписался", callback_data="check_sub")],
    ])


def wheel_keyboard(user_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🎰 Крутить колесо", url=WHEEL_URL + "?uid=" + str(user_id))
    ]])


# ==================== БОТ ====================

async def grant_access(update: Update):
    user_id = update.effective_user.id
    add_participant(user_id)
    token = last_prizes.get(str(user_id))
    if token:
        booking = get_booking(token)
        if booking:
            booking["sent"] = True
            save_json(BOOKINGS_FILE, bookings)
            await send_prize(update, booking, repeated=True)
            return
    await update.effective_message.reply_text(WELCOME_TEXT, reply_markup=wheel_keyboard(user_id))

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    args = context.args or []
    if args:
        booking = get_booking(args[0])
        if booking:
            repeated = booking.get("sent", False)
            booking["sent"] = True
            save_json(BOOKINGS_FILE, bookings)
            await send_prize(update, booking, repeated)
            return

    if await is_subscribed(context.bot, user_id):
        await grant_access(update)
    else:
        await update.message.reply_text(DENY_TEXT, reply_markup=sub_keyboard())


async def on_check_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if await is_subscribed(context.bot, query.from_user.id):
        add_participant(query.from_user.id)
        await query.edit_message_text(WELCOME_TEXT, reply_markup=wheel_keyboard(query.from_user.id))
    else:
        await query.answer("Подписка не найдена — подпишись на канал и жми ещё раз 🙂",
                           show_alert=True)


async def any_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await is_subscribed(context.bot, update.effective_user.id):
        await grant_access(update)
    else:
        await update.message.reply_text(DENY_TEXT, reply_markup=sub_keyboard())


def find_cert_image(sector):
    order = list(SECTOR_WEIGHTS.keys())
    try:
        index = order.index(sector) + 1
    except ValueError:
        return None
    for ext in ("png", "jpg", "jpeg", "webp"):
        path = os.path.join(CERTS_DIR, str(index) + "." + ext)
        if os.path.exists(path):
            return path
    return None


async def send_prize(update, booking, repeated=False):
    sector = booking["sector"]
    if repeated:
        caption = (
            sector + "\n\n"
            "🎟 Этот купон ты уже выиграл — он всё ещё твой! "
            "Я жду тебя на массаж 😉 @yapomyatyi"
        )
    else:
        caption = (
            sector + "\n\n"
            "🎟"
            "🎉Поздравляю! Сохраняй купон. Я жду тебя на массаж 😉 @yapomyatyi"
        )
    photo = find_cert_image(sector)
    if photo:
        with open(photo, "rb") as f:
            await update.message.reply_photo(photo=f, caption=caption)
    else:
        await update.message.reply_text(caption)


# ==================== ЕЖЕДНЕВНАЯ РАССЫЛКА ====================

async def reminder_loop(app: Application):
    bot = app.bot
    while True:
        try:
            h, m = REMIND_TIME.split(":")
            now = datetime.utcnow()  # Render живёт по UTC
            target = now.replace(hour=int(h), minute=int(m), second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            await asyncio.sleep((target - now).total_seconds())

            sent = 0
            for uid in list(participants):
                try:
                    if spins.get(str(uid)):
                        token = last_prizes.get(str(uid))
                        booking = get_booking(token) if token else None
                        photo = find_cert_image(booking["sector"]) if booking else None
                        if photo:
                            with open(photo, "rb") as f:
                                await bot.send_photo(uid, photo=f, caption=REMIND_TEXT_SPUN)
                        else:
                            await bot.send_message(uid, REMIND_TEXT_SPUN)
                    else:
                        await bot.send_message(uid, REMIND_TEXT_NOT_SPUN)
                    sent += 1
                except Exception:
                    pass
            log.info("Рассылка отправлена: %d сообщений", sent)
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(60)


# ==================== ВЕБ-СЕРВЕР ====================

async def handle_wheel(request):
    path = os.path.join(BASE_DIR, "wheel.html")
    if os.path.exists(path):
        return web.FileResponse(path)
    return web.Response(status=404, text="wheel.html не найден в репозитории")


async def handle_spin(request):
    try:
        data = await request.json()
        user_id = data.get("user_id")
    except Exception:
        user_id = None
      

    if user_id and str(user_id) not in TEST_USER_IDS:
        key = str(user_id)
        if spins.get(key):
            return web.json_response({"error": "already_spun", "token": last_prizes.get(key)})
        spins[key] = True
        save_json(SPINS_FILE, spins)
    

    if not any(w > 0 for w in SECTOR_WEIGHTS.values()):
        return web.json_response({"error": "no_sectors"})

    code, sector = None, None
    for _ in range(25):
        sector = pick_sector()
        code = book_code(sector)
        if code is not None:
            break
    if code is None:
        return web.json_response({"error": "no_codes"})

    token = create_booking(sector, code, user_id)
    if user_id:
        last_prizes[str(user_id)] = token
        save_json(PRIZES_FILE, last_prizes)
    return web.json_response({"sector": sector, "token": token})

async def handle_booking(request):
    booking = get_booking(request.match_info.get("token", ""))
    if not booking:
        return web.json_response({"error": "not_found"})
    return web.json_response({"sector": booking["sector"], "code": booking["code"]})

async def handle_reset(request):
    if request.query.get("key") != "pomyatyj-2026":
        return web.json_response({"error": "forbidden"})
    save_json(SPINS_FILE, {})
    save_json(PRIZES_FILE, {})
    save_json(PARTICIPANTS_FILE, [])
    spins.clear()
    last_prizes.clear()
    participants.clear()
    return web.json_response({"ok": True, "reset": ["spins", "prizes", "participants"]})


async def handle_health(request):
    return web.json_response({"ok": True})
  
async def handle_config(request):
    return web.json_response({
        "sectors": list(SECTOR_WEIGHTS.keys()),
        "bot": BOT_USERNAME,
    })


# ==================== ЗАПУСК ====================

async def main():
    app = Application.builder().token(os.environ["BOT_TOKEN"]).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(on_check_sub, pattern="^check_sub$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, any_message))

    web_app = web.Application()
    web_app.router.add_get("/wheel", handle_wheel)
    web_app.router.add_post("/api/spin", handle_spin)
    web_app.router.add_get("/api/booking/{token}", handle_booking)
    web_app.router.add_get("/health", handle_health)
    web_app.router.add_get("/api/reset", handle_reset)
    web_app.router.add_get("/api/config", handle_config)
    runner = web.AppRunner(web_app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()

    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    app.create_task(reminder_loop(app))
    log.info("Бот, веб-сервер и рассылка запущены")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
