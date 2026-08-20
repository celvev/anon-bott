import asyncio
import logging
import os
import sqlite3
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.path.join(os.path.dirname(__file__), "anon_bot.db")

logging.basicConfig(level=logging.INFO)
router = Router()


# ---------- База данных ----------

def db_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db_connect()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            first_seen TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            date TEXT,
            admin_msg_id INTEGER
        )
        """
    )
    conn.commit()
    conn.close()


def upsert_user(user_id: int, username: str, first_name: str, last_name: str):
    conn = db_connect()
    row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO users (user_id, username, first_name, last_name, first_seen) VALUES (?, ?, ?, ?, ?)",
            (user_id, username, first_name, last_name, datetime.now().isoformat(timespec="seconds")),
        )
    else:
        conn.execute(
            "UPDATE users SET username = ?, first_name = ?, last_name = ? WHERE user_id = ?",
            (username, first_name, last_name, user_id),
        )
    conn.commit()
    conn.close()


def save_message(user_id: int, admin_msg_id: int):
    conn = db_connect()
    conn.execute(
        "INSERT INTO messages (user_id, date, admin_msg_id) VALUES (?, ?, ?)",
        (user_id, datetime.now().isoformat(timespec="seconds"), admin_msg_id),
    )
    conn.commit()
    conn.close()


def get_user_by_admin_msg_id(admin_msg_id: int):
    conn = db_connect()
    row = conn.execute(
        """
        SELECT u.* FROM messages m
        JOIN users u ON u.user_id = m.user_id
        WHERE m.admin_msg_id = ?
        """,
        (admin_msg_id,),
    ).fetchone()
    conn.close()
    return row


def get_stats():
    conn = db_connect()
    users_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    messages_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    conn.close()
    return users_count, messages_count


def get_all_users():
    conn = db_connect()
    rows = conn.execute(
        "SELECT * FROM users ORDER BY first_seen DESC"
    ).fetchall()
    conn.close()
    return rows


# ---------- Хендлеры для пользователей ----------

@router.message(CommandStart())
async def cmd_start(message: Message):
    if message.from_user.id == ADMIN_ID:
        await message.answer(
            "Привет, админ!\n\n"
            "Команды:\n"
            "/stats — статистика\n"
            "/users — список всех, кто писал боту\n\n"
            "Чтобы ответить пользователю анонимно — просто ответьте (Reply) "
            "на пересланное сообщение с его данными."
        )
        return

    await message.answer(
        "Привет! Напиши мне что-нибудь, и я анонимно передам это администратору. "
        "Он не увидит твоё имя в самом сообщении, но при желании сможет тебе ответить."
    )


@router.message(Command("stats"))
async def cmd_stats(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    users_count, messages_count = get_stats()
    await message.answer(f"Пользователей: {users_count}\nСообщений: {messages_count}")


@router.message(Command("users"))
async def cmd_users(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    users = get_all_users()
    if not users:
        await message.answer("Пока никто не писал.")
        return

    lines = []
    for u in users:
        username = f"@{u['username']}" if u["username"] else "нет username"
        name = " ".join(filter(None, [u["first_name"], u["last_name"]])) or "без имени"
        lines.append(f"• id={u['user_id']} | {username} | {name} | с {u['first_seen']}")

    text = "Список писавших боту:\n\n" + "\n".join(lines)
    # Telegram ограничивает длину сообщения ~4096 символов
    for i in range(0, len(text), 4000):
        await message.answer(text[i:i + 4000])


# ---------- Пересылка сообщений от пользователя админу ----------

@router.message(F.from_user.id != ADMIN_ID)
async def handle_user_message(message: Message, bot: Bot):
    user = message.from_user
    upsert_user(user.id, user.username, user.first_name, user.last_name)

    username = f"@{user.username}" if user.username else "нет username"
    name = " ".join(filter(None, [user.first_name, user.last_name])) or "без имени"

    info_text = (
        f"📩 Новое анонимное сообщение\n"
        f"От: {name} ({username})\n"
        f"ID: {user.id}\n"
        f"— чтобы ответить, сделайте Reply на следующее сообщение —"
    )
    await bot.send_message(ADMIN_ID, info_text)

    # копируем оригинальное сообщение (текст, фото, голосовые и т.д.)
    copied = await bot.copy_message(
        chat_id=ADMIN_ID,
        from_chat_id=message.chat.id,
        message_id=message.message_id,
    )

    save_message(user.id, copied.message_id)
    await message.answer("Сообщение отправлено анонимно ✅")


# ---------- Ответ админа пользователю ----------

@router.message(F.from_user.id == ADMIN_ID, F.reply_to_message)
async def handle_admin_reply(message: Message, bot: Bot):
    replied_id = message.reply_to_message.message_id
    target = get_user_by_admin_msg_id(replied_id)

    if target is None:
        await message.answer("Не нашёл, кому принадлежит это сообщение.")
        return

    try:
        await bot.copy_message(
            chat_id=target["user_id"],
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
        await message.answer("Ответ отправлен ✅")
    except Exception as e:
        await message.answer(f"Не удалось отправить ответ: {e}")


async def main():
    if not BOT_TOKEN or not ADMIN_ID:
        raise RuntimeError("Задайте BOT_TOKEN и ADMIN_ID в .env файле")

    init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
