"""Kino tavsiya boti: kod bo'yicha qidiruv, majburiy obuna, admin bo'limi, statistika."""
import asyncio
import logging
import os
import sqlite3
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message,
)

# --- Sozlamalar (.env faylidan yoki server muhitidan olinadi) ---


def load_env(path=".env"):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


load_env()
TOKEN = os.getenv("BOT_TOKEN", "")
ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}

# --- Baza ---
db = sqlite3.connect(os.getenv("DB_PATH", "kinobot.db"))
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS films(
    id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, title TEXT NOT NULL,
    genre TEXT NOT NULL, about TEXT NOT NULL, link TEXT, file_id TEXT,
    views INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, joined TEXT NOT NULL DEFAULT (date('now', '+5 hours')));
CREATE TABLE IF NOT EXISTS channels(username TEXT PRIMARY KEY);
""")


def run(sql, *args):
    with db:
        return db.execute(sql, args)


def rows(sql, *args):
    return db.execute(sql, args).fetchall()


def one(sql, *args):
    return db.execute(sql, args).fetchone()


# --- Yordamchi funksiyalar ---
router = Router()
router.message.filter(F.chat.type == "private")
admin_only = F.from_user.id.in_(ADMINS)


class Add(StatesGroup):
    code = State()
    title = State()
    genre = State()
    about = State()
    content = State()
    rights = State()


def keyboard(*lines):
    return InlineKeyboardMarkup(inline_keyboard=[list(line) for line in lines])


def button(text, data=None, url=None):
    return InlineKeyboardButton(text=text, callback_data=data, url=url)


async def missing_channels(bot, user_id):
    """Foydalanuvchi hali a'zo bo'lmagan kanallar."""
    missing = []
    for row in rows("SELECT username FROM channels"):
        name = row["username"]
        try:
            m = await bot.get_chat_member(f"@{name}", user_id)
        except TelegramAPIError as e:
            # Bot kanalda admin bo'lmasa, foydalanuvchini to'sib qo'ymaymiz.
            logging.warning("@%s kanalini tekshirib bo'lmadi: %s", name, e)
            continue
        joined = m.status in ("member", "administrator", "creator") or (
            m.status == "restricted" and m.is_member)
        if not joined:
            missing.append(name)
    return missing


async def send_film(bot, user_id, code):
    film = one("SELECT * FROM films WHERE code = ?", code)
    if not film:
        await bot.send_message(user_id, "Bunday kod topilmadi. Kodni tekshirib, qayta yuboring.")
        return
    missing = await missing_channels(bot, user_id)
    if missing:
        lines = [[button(f"➕ @{n}", url=f"https://t.me/{n}")] for n in missing]
        lines.append([button("✅ Tekshirish", f"check:{code}")])
        await bot.send_message(
            user_id, "Davom etish uchun quyidagi kanallarga a'zo bo'ling:",
            reply_markup=keyboard(*lines))
        return
    text = (f"🎬 <b>{escape(film['title'])}</b>\n"
            f"🎭 {escape(film['genre'])}\n\n{escape(film['about'])}\n\n"
            f"🔑 Kod: <code>{escape(film['code'])}</code>")
    if film["file_id"]:
        await bot.send_video(user_id, film["file_id"], caption=text, parse_mode="HTML")
    else:
        await bot.send_message(
            user_id, text, parse_mode="HTML",
            reply_markup=keyboard([button("▶️ Rasmiy platformada ko'rish", url=film["link"])]))
    run("UPDATE films SET views = views + 1 WHERE id = ?", film["id"])


# --- Admin ---
@router.message(Command("cancel"), admin_only)
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Bekor qilindi.")


@router.message(Command("admin"), admin_only)
async def admin(m: Message):
    await m.answer(
        "Admin bo'limi:\n\n"
        "/add - film qo'shish\n/del 125 - filmni o'chirish\n/list - filmlar ro'yxati\n"
        "/stats - statistika\n/channels - majburiy kanallar\n"
        "/addchannel @kanal - kanal qo'shish\n/delchannel @kanal - kanalni olib tashlash\n"
        "/cancel - amalni bekor qilish")


@router.message(Command("add"), admin_only)
async def add_start(m: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Add.code)
    await m.answer("Film kodi? (masalan: 125)")


@router.message(Add.code, F.text)
async def add_code(m: Message, state: FSMContext):
    code = m.text.strip()
    if not (code.isascii() and code.isdigit() and len(code) <= 10):
        return await m.answer("Kod faqat raqamlardan iborat bo'lsin (10 tagacha).")
    if one("SELECT 1 FROM films WHERE code = ?", code):
        return await m.answer("Bu kod band. Boshqasini yozing.")
    await state.update_data(code=code)
    await state.set_state(Add.title)
    await m.answer("Film nomi?")


@router.message(Add.title, F.text)
async def add_title(m: Message, state: FSMContext):
    await state.update_data(title=m.text.strip()[:100])
    await state.set_state(Add.genre)
    await m.answer("Janri? (masalan: Drama)")


@router.message(Add.genre, F.text)
async def add_genre(m: Message, state: FSMContext):
    await state.update_data(genre=m.text.strip()[:30].capitalize())
    await state.set_state(Add.about)
    await m.answer("Qisqa sharh yozing (700 belgigacha).")


@router.message(Add.about, F.text)
async def add_about(m: Message, state: FSMContext):
    if len(m.text) > 700:
        return await m.answer("Sharh juda uzun, 700 belgigacha qisqartiring.")
    await state.update_data(about=m.text.strip())
    await state.set_state(Add.content)
    await m.answer("Rasmiy havolani (https://...) yoki ruxsati bor videoni yuboring.")


async def save_film(m: Message, state: FSMContext, link=None, file_id=None):
    d = await state.get_data()
    await state.clear()
    try:
        run("INSERT INTO films(code, title, genre, about, link, file_id) VALUES(?,?,?,?,?,?)",
            d["code"], d["title"], d["genre"], d["about"], link, file_id)
    except sqlite3.IntegrityError:
        return await m.answer("Bu kod band bo'lib qoldi. /add bilan qaytadan boshlang.")
    me = await m.bot.me()
    await m.answer(f"✅ Saqlandi. Kod: {d['code']}\n"
                   f"Tayyor havola: https://t.me/{me.username}?start={d['code']}")


@router.message(Add.content, F.video)
async def add_video(m: Message, state: FSMContext):
    await state.update_data(file_id=m.video.file_id)
    await state.set_state(Add.rights)
    await m.answer("Bu videoni tarqatishga huquqingiz yoki egasining ruxsati bormi?",
                   reply_markup=keyboard([button("Ha, bor", "rights:yes"),
                                          button("Yo'q", "rights:no")]))


@router.message(Add.content, F.text.regexp(r"^https?://\S+\.\S+$"))
async def add_link(m: Message, state: FSMContext):
    await save_film(m, state, link=m.text.strip())


@router.callback_query(Add.rights, F.data.startswith("rights:"))
async def add_rights(c: CallbackQuery, state: FSMContext):
    await c.answer()
    if c.data == "rights:yes":
        await save_film(c.message, state, file_id=(await state.get_data())["file_id"])
    else:
        await state.set_state(Add.content)
        await c.message.answer("Video saqlanmadi. O'rniga rasmiy havolani yuboring.")


@router.message(StateFilter(Add))
async def add_wrong(m: Message):
    await m.answer("Bu javob mos kelmadi. Yuqoridagi savolga javob bering yoki /cancel yozing.")


@router.message(Command("del"), admin_only)
async def delete(m: Message, command: CommandObject):
    done = run("DELETE FROM films WHERE code = ?", (command.args or "").strip()).rowcount
    await m.answer("🗑 O'chirildi." if done else "Topilmadi. Namuna: /del 125")


@router.message(Command("list"), admin_only)
async def film_list(m: Message):
    films = rows("SELECT code, title, views FROM films ORDER BY id DESC LIMIT 30")
    await m.answer("\n".join(f"{f['code']} - {f['title']} ({f['views']} marta)" for f in films)
                   or "Hali film yo'q. /add bilan qo'shing.")


@router.message(Command("stats"), admin_only)
async def stats(m: Message):
    users = one("SELECT count(*) n FROM users")["n"]
    today = one("SELECT count(*) n FROM users WHERE joined = date('now', '+5 hours')")["n"]
    f = one("SELECT count(*) n, coalesce(sum(views), 0) v FROM films")
    await m.answer(f"📊 Statistika\n\n👥 Foydalanuvchilar: {users}\n🆕 Bugun: {today}\n"
                   f"🎬 Filmlar: {f['n']}\n👁 So'rovlar: {f['v']}")


@router.message(Command("channels"), admin_only)
async def channels(m: Message):
    names = rows("SELECT username FROM channels")
    await m.answer("\n".join("@" + r["username"] for r in names) or "Majburiy kanal yo'q.")


@router.message(Command("addchannel"), admin_only)
async def add_channel(m: Message, command: CommandObject):
    name = (command.args or "").strip().lstrip("@")
    if not name:
        return await m.answer("Namuna: /addchannel @kanal")
    try:
        me = await m.bot.me()
        member = await m.bot.get_chat_member(f"@{name}", me.id)
        ok = member.status == "administrator"
    except TelegramAPIError:
        ok = False
    if not ok:
        return await m.answer("Avval botni shu kanalga admin qiling, keyin qayta urining.")
    run("INSERT OR IGNORE INTO channels VALUES(?)", name)
    await m.answer(f"✅ @{name} qo'shildi.")


@router.message(Command("delchannel"), admin_only)
async def del_channel(m: Message, command: CommandObject):
    name = (command.args or "").strip().lstrip("@")
    done = run("DELETE FROM channels WHERE username = ?", name).rowcount
    await m.answer("Olib tashlandi." if done else "Bunday kanal ro'yxatda yo'q.")


# --- Foydalanuvchi ---
@router.message(CommandStart())
async def start(m: Message, command: CommandObject):
    run("INSERT OR IGNORE INTO users(id) VALUES(?)", m.from_user.id)
    if command.args:  # Instagramdagi havola: t.me/bot?start=125
        return await send_film(m.bot, m.from_user.id, command.args.strip())
    await m.answer("Assalomu alaykum! 🎬\nInstagramda ko'rgan film kodini yuboring.",
                   reply_markup=keyboard([button("🎭 Janrlar", "genres")]))


@router.callback_query(F.data == "genres")
async def genres(c: CallbackQuery):
    await c.answer()
    found = rows("SELECT min(id) id, genre, count(*) n FROM films GROUP BY genre ORDER BY genre LIMIT 50")
    if not found:
        return await c.bot.send_message(c.from_user.id, "Hali film qo'shilmagan.")
    await c.bot.send_message(
        c.from_user.id, "Janrni tanlang:",
        reply_markup=keyboard(*[[button(f"{g['genre']} ({g['n']})", f"genre:{g['id']}")] for g in found]))


@router.callback_query(F.data.startswith("genre:"))
async def genre(c: CallbackQuery):
    await c.answer()
    films = rows("SELECT code, title FROM films WHERE genre = "
                 "(SELECT genre FROM films WHERE id = ?) ORDER BY views DESC LIMIT 20",
                 c.data.split(":")[1])
    if films:
        await c.bot.send_message(
            c.from_user.id, "Filmni tanlang:",
            reply_markup=keyboard(*[[button(f["title"], f"film:{f['code']}")] for f in films]))


@router.callback_query(F.data.startswith("film:"))
async def film_button(c: CallbackQuery):
    await c.answer()
    await send_film(c.bot, c.from_user.id, c.data.split(":")[1])


@router.callback_query(F.data.startswith("check:"))
async def check(c: CallbackQuery):
    if await missing_channels(c.bot, c.from_user.id):
        return await c.answer("Hali barcha kanallarga a'zo bo'lmadingiz.", show_alert=True)
    await c.answer("Rahmat!")
    await send_film(c.bot, c.from_user.id, c.data.split(":")[1])


@router.message(F.text)
async def by_code(m: Message):
    run("INSERT OR IGNORE INTO users(id) VALUES(?)", m.from_user.id)
    await send_film(m.bot, m.from_user.id, m.text.strip())


async def main():
    logging.basicConfig(level=logging.INFO)
    if not TOKEN or not ADMINS:
        raise SystemExit(".env faylida BOT_TOKEN va ADMIN_IDS ni to'ldiring.")
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(Bot(TOKEN))


if __name__ == "__main__":
    asyncio.run(main())
