#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram-бот барной команды. Python 3.10+, без сторонних библиотек.
Локальный запуск: вписать токен в BOT_TOKEN и выполнить python bar_bot.py
Хостинг (FadeHost и подобные): токен задаётся переменной окружения TELEGRAM_BOT_TOKEN,
база данных автоматически хранится в папке /data, переживающей перезапуски.
"""

import asyncio
import json
import logging
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime

# Токен читается из переменной окружения TELEGRAM_BOT_TOKEN (так его хранит хостинг).
# Для локального запуска можно просто вписать токен в кавычки ниже.
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN") or "ВСТАВЬТЕ_СЮДА_ТОКЕН_ОТ_BOTFATHER"

# На хостинге данные храним в /data — эта папка переживает перезапуски и обновления.
DB_FILE = os.path.join("/data" if os.path.isdir("/data") else os.getcwd(), "bar_bot.sqlite3")

# Администраторы управляют балансом, магазином и заданиями.
ADMIN_USERNAMES = {"natalia_estrina", "anton_domovoi"}
# Уведомления о покупках отправляются только этому администратору.
PURCHASE_NOTIFY_USERNAME = "anton_domovoi"
# Этот чат не очищается: в нём сохраняется вся история и приходят фото заданий.
KEEP_CHAT_ID = 938735821

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("bar-bot")

DEFAULT_PRODUCTS = [
    {"key": "coffee", "name": "☕ Кофе", "kind": "choice", "shop": 10, "bar": 30},
    {"key": "beer", "name": "🍺 Бутылка пива", "kind": "choice", "shop": 30, "bar": 40},
    {"key": "energy", "name": "⚡ Энергетик", "kind": "choice", "shop": 30, "bar": 40},
    {"key": "spoon", "name": "🥄 Барная ложка", "kind": "fixed", "price": 150},
    {"key": "jigger", "name": "🥃 Джигер", "kind": "fixed", "price": 150},
    {"key": "shaker", "name": "🍸 Шейкер", "kind": "fixed", "price": 200},
    {"key": "weekend", "name": "📅 Выходные (выбор заранее)", "kind": "weekend", "price": 40},
]

DEFAULT_TASKS = [
    ("смена", "Выполнение доброго дела на смену", 3),
    ("смена", "Перемаркировка", 2),
    ("смена", "Качественно замытая барная стойка", 1),
    ("смена", "На утро не осталось посуды в кассетах", 1),
    ("смена", "Помыть все рабочие поверхности", 1),
    ("смена", "Информация о проёбах (нехватка фруктов, двойное вскрытие и т.д.) передана бармену открытия", 1),
    ("смена", "Вовремя пришёл на смену", 1),
    ("особое", "Замыть стеллаж с банками ПФ", 5),
    ("особое", "Замыть станцию", 2),
    ("особое", "Замыть полку на складе + банки с настойками", 2),
    ("особое", "Замыть все банки из-под ПФ", 4),
    ("особое", "Замыть холодильник", 1),
    ("особое", "Замыть сетки и столешницы под посудой", 1),
]

MAIN_MENU = [
    ["🛒 Магазин", "🏆 Таблица лидеров"],
    ["🪙 Как заработать монеты", "🚧 Задания"],
    ["👤 Мой баланс"],
]
BACK = "↩️ В зад"

USER_STATE = {}
LAST_BOT_MSG = {}  # chat_id -> message_id последнего сообщения бота


def plural_points(n):
    n = abs(n)
    if n % 100 in (11, 12, 13, 14):
        return "баллов"
    if n % 10 == 1:
        return "балл"
    if n % 10 in (2, 3, 4):
        return "балла"
    return "баллов"


class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"

    async def call(self, method, payload=None):
        def request():
            data = json.dumps(payload or {}).encode("utf-8")
            req = urllib.request.Request(
                self.base + method,
                data=data,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=45) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not result.get("ok"):
                raise RuntimeError(result.get("description", "Telegram API error"))
            return result["result"]
        return await asyncio.to_thread(request)

    async def delete_last(self, chat_id):
        """Стирает предыдущее сообщение бота в этом чате (кроме чата KEEP_CHAT_ID)."""
        if chat_id == KEEP_CHAT_ID:
            return
        mid = LAST_BOT_MSG.pop(chat_id, None)
        if mid is None:
            return
        try:
            await self.call("deleteMessage", {"chat_id": chat_id, "message_id": mid})
        except Exception:
            pass  # сообщение старше 48 часов или уже удалено

    async def send(self, chat_id, text, keyboard=None, keep=False):
        """keep=True — отправить, не стирая предыдущий экран (уведомления админу)."""
        if chat_id != KEEP_CHAT_ID and not keep:
            await self.delete_last(chat_id)
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if keyboard is not None:
            payload["reply_markup"] = keyboard
        result = await self.call("sendMessage", payload)
        if chat_id != KEEP_CHAT_ID:
            LAST_BOT_MSG[chat_id] = result["message_id"]
        return result

    async def delete_user_message(self, chat_id, message_id):
        """Стирает обычное сообщение пользователя (не фото и не чат KEEP_CHAT_ID)."""
        if chat_id == KEEP_CHAT_ID or not message_id:
            return
        try:
            await self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
        except Exception:
            pass

    async def copy_to_admin(self, from_chat_id, message_id, caption, keyboard=None):
        """Копирует сообщение (например, фото) в чат старшего без удаления у бармена."""
        payload = {
            "chat_id": KEEP_CHAT_ID,
            "from_chat_id": from_chat_id,
            "message_id": message_id,
            "caption": caption,
            "parse_mode": "HTML",
        }
        if keyboard is not None:
            payload["reply_markup"] = keyboard
        return await self.call("copyMessage", payload)

    async def answer_callback(self, callback_id, text=""):
        try:
            await self.call("answerCallbackQuery", {
                "callback_query_id": callback_id,
                "text": text,
            })
        except Exception:
            log.exception("Не удалось ответить на callback")


def db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            balance INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS products(
            key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            price INTEGER,
            shop_price INTEGER,
            bar_price INTEGER,
            active INTEGER NOT NULL DEFAULT 1
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS ledger(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id INTEGER,
            target_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS purchases(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            product_key TEXT NOT NULL,
            product_name TEXT NOT NULL,
            amount INTEGER NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            points INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS task_reviews(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            points INTEGER,
            comment TEXT,
            created_at TEXT NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS blocked(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            created_at TEXT NOT NULL
        )""")
        for p in DEFAULT_PRODUCTS:
            c.execute(
                """INSERT OR IGNORE INTO products
                (key,name,kind,price,shop_price,bar_price,active)
                VALUES(?,?,?,?,?,?,1)""",
                (p["key"], p["name"], p["kind"], p.get("price"),
                 p.get("shop"), p.get("bar")),
            )
        for kind, name, points in DEFAULT_TASKS:
            c.execute(
                "INSERT OR IGNORE INTO tasks(kind,name,points,active) VALUES(?,?,?,1)",
                (kind, name, points),
            )


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def upsert_user(user):
    with db() as c:
        c.execute(
            """INSERT INTO users(user_id,username,first_name,balance,created_at)
            VALUES(?,?,?,0,?)
            ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,
            first_name=excluded.first_name""",
            (user["id"], user.get("username", ""), user.get("first_name", ""), now()),
        )


def is_blocked(user):
    uid = user.get("id")
    uname = (user.get("username") or "").lower()
    with db() as c:
        if uid and c.execute("SELECT 1 FROM blocked WHERE user_id=?", (uid,)).fetchone():
            return True
        if uname and c.execute("SELECT 1 FROM blocked WHERE lower(username)=?", (uname,)).fetchone():
            return True
    return False


def get_balance(user_id):
    with db() as c:
        row = c.execute("SELECT balance FROM users WHERE user_id=?", (user_id,)).fetchone()
        return row["balance"] if row else 0


def is_admin(user):
    return (user.get("username") or "").lower() in ADMIN_USERNAMES


def admin_keyboard():
    return {"keyboard": [
        [{"text": "➕ Начислить монеты"}, {"text": "➖ Списать монеты"}],
        [{"text": "📜 История начислений"}, {"text": "🛒 Редактировать магазин"}],
        [{"text": "📝 Редактировать задания"}, {"text": "👥 Список пользователей"}],
        [{"text": "🚫 Блокировки"}],
        [{"text": BACK}],
    ], "resize_keyboard": True}


def main_keyboard(user):
    rows = list(MAIN_MENU)
    if is_admin(user):
        rows.append(["⚙️ Админ-меню"])
    rows.append([BACK])
    return {"keyboard": rows, "resize_keyboard": True}


def inline(rows):
    return {"inline_keyboard": rows}


def products():
    with db() as c:
        return c.execute("SELECT * FROM products WHERE active=1 ORDER BY rowid").fetchall()


def shop_keyboard():
    rows = []
    for p in products():
        if p["kind"] == "choice":
            label = f'{p["name"]} ({p["shop_price"]}–{p["bar_price"]})'
        else:
            label = f'{p["name"]} ({p["price"]})'
        rows.append([{"text": label, "callback_data": f'product:{p["key"]}'}])
    rows.append([{"text": BACK, "callback_data": "back:main"}])
    return inline(rows)


def product_by_key(key):
    with db() as c:
        return c.execute("SELECT * FROM products WHERE key=? AND active=1", (key,)).fetchone()


def add_balance(target, delta, actor, reason):
    with db() as c:
        row = c.execute("SELECT balance FROM users WHERE user_id=?", (target,)).fetchone()
        if not row:
            return False
        if row["balance"] + delta < 0:
            return None
        c.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (delta, target))
        c.execute(
            "INSERT INTO ledger(actor_id,target_id,amount,reason,created_at) VALUES(?,?,?,?,?)",
            (actor, target, delta, reason, now()),
        )
        return True


def username_label(user):
    name = user.get("username")
    if name:
        return "@" + name
    return user.get("first_name") or str(user.get("id"))


def tasks_text():
    with db() as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE active=1 ORDER BY id"
        ).fetchall()
    shift = [r for r in rows if r["kind"] == "смена"]
    special = [r for r in rows if r["kind"] == "особое"]
    lines = ["🚧 Задания на каждую смену:"]
    for i, r in enumerate(shift, 1):
        lines.append(f"{i}) {r['name']} +{r['points']} {plural_points(r['points'])}.")
    lines.append("")
    lines.append("⭐ Особые задания:")
    for i, r in enumerate(special, 1):
        lines.append(f"{i}) {r['name']} +{r['points']} {plural_points(r['points'])}.")
    lines.append("")
    lines.append("📸 Фото готового задания отправляется только за особые задания!")
    return "\n".join(lines)


def tasks_admin_keyboard():
    rows = []
    with db() as c:
        items = c.execute("SELECT * FROM tasks WHERE active=1 ORDER BY id").fetchall()
    for r in items:
        rows.append([{
            "text": f"✏️ {r['name']} (+{r['points']}, {r['kind']})",
            "callback_data": f"edittask:{r['id']}",
        }])
    rows.append([{"text": "➕ Добавить задание", "callback_data": "addtask"}])
    rows.append([{"text": BACK, "callback_data": "back:admin"}])
    return inline(rows)


def blocked_keyboard():
    rows = [[{"text": "🚫 Заблокировать пользователя", "callback_data": "blockuser"}]]
    with db() as c:
        items = c.execute("SELECT * FROM blocked ORDER BY rowid").fetchall()
    for r in items:
        label = "@" + r["username"] if r["username"] else str(r["user_id"])
        rows.append([{"text": f"✅ Разблокировать {label}", "callback_data": f"unblock:{r['user_id']}"}])
    rows.append([{"text": BACK, "callback_data": "back:admin"}])
    return inline(rows)


async def notify_purchase(api, text):
    with db() as c:
        row = c.execute(
            "SELECT user_id FROM users WHERE lower(username)=?",
            (PURCHASE_NOTIFY_USERNAME.lower(),),
        ).fetchone()
    if row:
        try:
            await api.send(row["user_id"], text, keep=True)
        except Exception:
            log.exception("Не удалось отправить уведомление о покупке")
    else:
        log.warning("Администратор уведомлений не запускал бота: @%s", PURCHASE_NOTIFY_USERNAME)


async def finish_purchase(api, user, p, amount, details=""):
    result = None
    with db() as c:
        row = c.execute("SELECT balance FROM users WHERE user_id=?", (user["id"],)).fetchone()
        if row and row["balance"] >= amount:
            c.execute("UPDATE users SET balance=balance-? WHERE user_id=?", (amount, user["id"]))
            detail_text = details or ""
            c.execute(
                """INSERT INTO purchases(user_id,product_key,product_name,amount,details,created_at)
                VALUES(?,?,?,?,?,?)""",
                (user["id"], p["key"], p["name"], amount, detail_text, now()),
            )
            c.execute(
                "INSERT INTO ledger(actor_id,target_id,amount,reason,created_at) VALUES(?,?,?,?,?)",
                (user["id"], user["id"], -amount, "Покупка: " + p["name"], now()),
            )
            result = c.execute("SELECT balance FROM users WHERE user_id=?", (user["id"],)).fetchone()["balance"]
    if result is None:
        return False
    label = username_label(user)
    desc = f'{p["name"]}'
    if details:
        desc += f" ({details})"
    await notify_purchase(
        api,
        f"🍺 Бармен {label} купил: {desc}, {amount} монет.",
    )
    return True


async def submit_task_photo(api, chat_id, user, message_id):
    """Фото особого задания: копируем старшему, бармену — «Успешно, ожидайте»."""
    rid = None
    with db() as c:
        cur = c.execute(
            "INSERT INTO task_reviews(user_id,username,created_at) VALUES(?,?,?)",
            (user["id"], user.get("username", ""), now()),
        )
        rid = cur.lastrowid
    label = username_label(user)
    caption = f"Бармен {label} выполнил задание, проверьте и дайте коментарий."
    keyboard = inline([
        [{"text": "✅ Начислить баллы", "callback_data": f"taskok:{rid}"},
         {"text": "❌ Не зачесть", "callback_data": f"taskfail:{rid}"}],
    ])
    try:
        await api.copy_to_admin(chat_id, message_id, caption, keyboard)
    except Exception:
        log.exception("Не удалось переслать фото задания старшему")
        await api.send(chat_id, "⚠️ Не удалось отправить фото старшему, попробуйте ещё раз.", main_keyboard(user))
        USER_STATE.pop(user["id"], None)
        return
    USER_STATE.pop(user["id"], None)
    await api.send(chat_id, "Успешно,ожидайте.", main_keyboard(user))


async def handle_message(api, message):
    user = message.get("from", {})
    chat_id = message["chat"]["id"]
    msg_id = message.get("message_id")
    text = (message.get("text") or "").strip()
    has_photo = bool(message.get("photo"))
    if not user.get("id"):
        return

    if is_blocked(user):
        await api.delete_user_message(chat_id, msg_id)
        await api.send(chat_id, "🚫 Доступ к боту для вас закрыт.")
        return

    upsert_user(user)

    # Чистим обычные сообщения пользователя (кроме фото — фото не удаляются никогда)
    if not has_photo:
        await api.delete_user_message(chat_id, msg_id)

    state = USER_STATE.get(user["id"])

    if text.startswith("/start"):
        USER_STATE.pop(user["id"], None)
        await api.send(chat_id, "Привет! Выбирай действие в меню.", main_keyboard(user))
        return

    if state == "await_photo":
        if has_photo:
            await submit_task_photo(api, chat_id, user, msg_id)
        else:
            await api.send(chat_id, "Жду фото📸 — пришлите фотографию кнопкой 📎 (скрепка).")
        return

    if state:
        await handle_state(api, chat_id, user, text, state)
        return

    if text in ("🛒 Магазин", "Магазин"):
        await api.send(chat_id, "Выбери товар:", shop_keyboard())
    elif text == "🏆 Таблица лидеров":
        with db() as c:
            rows = c.execute(
                """SELECT username,first_name,balance FROM users
                WHERE user_id NOT IN (SELECT user_id FROM blocked)
                ORDER BY balance DESC, lower(username) ASC"""
            ).fetchall()
        lines = []
        for i, r in enumerate(rows, 1):
            label = "@" + r["username"] if r["username"] else (r["first_name"] or "Без имени")
            lines.append(f"{i}. {label} — {r['balance']} 🪙")
        await api.send(chat_id, "\n".join(lines) if lines else "Пока участников нет.", main_keyboard(user))
    elif text == "🪙 Как заработать монеты":
        await api.send(
            chat_id,
            "Все проще чем кажется.\nВыполняй обычное закрытие бара, твой старший бармен оценит это по 10 бальной шкале: 1 балл = 1 монетка. Качественно закрыл бар, сделал добрые дела на смену — получил 10 монет. Не сделал добрые дела и качественное закрытие — получил 0 и бонусом пиздюль с наказанием.🥰",
            main_keyboard(user),
        )
    elif text == "🚧 Задания":
        await api.send(
            chat_id,
            tasks_text(),
            inline([[{"text": "📸 Отправить фото готового задания✅", "callback_data": "sendphoto"}]]),
        )
    elif text == "👤 Мой баланс":
        await api.send(chat_id, f"Твой баланс: {get_balance(user['id'])} 🪙", main_keyboard(user))
    elif text == "⚙️ Админ-меню" and is_admin(user):
        await api.send(chat_id, "Админ-меню:", admin_keyboard())
    elif text == "➕ Начислить монеты" and is_admin(user):
        USER_STATE[user["id"]] = "add"
        await api.send(chat_id, "Введи: user_id сумма причина\nНапример: 123456789 10 Хорошее закрытие", admin_keyboard())
    elif text == "➖ Списать монеты" and is_admin(user):
        USER_STATE[user["id"]] = "take"
        await api.send(chat_id, "Введи: user_id сумма причина", admin_keyboard())
    elif text == "📜 История начислений" and is_admin(user):
        with db() as c:
            rows = c.execute(
                """SELECT l.*,u.username FROM ledger l LEFT JOIN users u
                ON u.user_id=l.target_id ORDER BY l.id DESC LIMIT 30"""
            ).fetchall()
        lines = []
        for r in rows:
            label = "@" + r["username"] if r["username"] else str(r["target_id"])
            actor = str(r["actor_id"]) if r["actor_id"] else "система"
            lines.append(f'{r["created_at"]}: {actor} → {label}: {r["amount"]:+} ({r["reason"]})')
        await api.send(chat_id, "\n".join(lines) if lines else "История пуста.", admin_keyboard())
    elif text == "🛒 Редактировать магазин" and is_admin(user):
        rows = []
        for p in products():
            rows.append([{"text": f'{p["name"]} — изменить цену/название', "callback_data": f'edit:{p["key"]}'}])
        rows.append([{"text": "➕ Добавить товар", "callback_data": "addproduct"}])
        rows.append([{"text": BACK, "callback_data": "back:admin"}])
        await api.send(chat_id, "Выбери товар для редактирования:", inline(rows))
    elif text == "📝 Редактировать задания" and is_admin(user):
        await api.send(chat_id, "Выбери задание:", tasks_admin_keyboard())
    elif text == "👥 Список пользователей" and is_admin(user):
        with db() as c:
            rows = c.execute(
                """SELECT u.user_id,u.username,u.first_name,u.balance,
                CASE WHEN b.user_id IS NULL THEN 0 ELSE 1 END AS banned
                FROM users u LEFT JOIN blocked b ON b.user_id=u.user_id
                ORDER BY u.rowid"""
            ).fetchall()
        lines = []
        for r in rows:
            label = "@" + r["username"] if r["username"] else (r["first_name"] or "Без имени")
            flag = " 🚫" if r["banned"] else ""
            lines.append(f"{r['user_id']} — {label}{flag} — {r['balance']} 🪙")
        await api.send(chat_id, "\n".join(lines) if lines else "Пользователей пока нет.", admin_keyboard())
    elif text == "🚫 Блокировки" and is_admin(user):
        await api.send(chat_id, "Управление доступом:", blocked_keyboard())
    elif text == BACK or text in ("/menu",):
        USER_STATE.pop(user["id"], None)
        await api.send(chat_id, "Главное меню.", main_keyboard(user))
    elif text.startswith("/add ") or text.startswith("/take "):
        if not is_admin(user):
            await api.send(chat_id, "Эта команда доступна только администратору.", main_keyboard(user))
            return
        parts = text.split(maxsplit=3)
        if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
            await api.send(chat_id, "Формат: /add user_id сумма причина или /take user_id сумма причина", main_keyboard(user))
            return
        amount = int(parts[2])
        if amount <= 0:
            await api.send(chat_id, "Сумма должна быть больше нуля.", main_keyboard(user))
            return
        delta = amount if parts[0] == "/add" else -amount
        result = add_balance(int(parts[1]), delta, user["id"], parts[3] if len(parts) > 3 else "Ручная корректировка")
        if result is False:
            await api.send(chat_id, "Пользователь ещё не запускал бота. Попроси его нажать /start.", main_keyboard(user))
        elif result is None:
            await api.send(chat_id, "У пользователя недостаточно монет.", main_keyboard(user))
        else:
            await api.send(chat_id, f"✅ Баланс пользователя <code>{parts[1]}</code> изменён на {delta:+} 🪙. Новый баланс: {get_balance(int(parts[1]))} 🪙", main_keyboard(user))
    else:
        await api.send(chat_id, "Не понял команду. Выбери действие в меню.", main_keyboard(user))


async def handle_state(api, chat_id, user, text, state):
    if text in ("/cancel", BACK):
        USER_STATE.pop(user["id"], None)
        await api.send(chat_id, "Отменено.", main_keyboard(user))
        return
    if state in ("add", "take"):
        parts = text.split(maxsplit=2)
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit() or int(parts[1]) <= 0:
            await api.send(chat_id, "Неверный формат. Нужно: user_id сумма причина")
            return
        target, amount = int(parts[0]), int(parts[1])
        reason = parts[2] if len(parts) > 2 else "Ручная корректировка"
        delta = amount if state == "add" else -amount
        result = add_balance(target, delta, user["id"], reason)
        if result is False:
            await api.send(chat_id, "Пользователь ещё не запускал бота. Попроси его нажать /start.", admin_keyboard())
        elif result is None:
            await api.send(chat_id, "У пользователя недостаточно монет.", admin_keyboard())
        else:
            await api.send(chat_id, f"✅ Баланс изменён. Новый баланс: {get_balance(target)} 🪙", admin_keyboard())
        USER_STATE.pop(user["id"], None)
    elif state.startswith("weekend:"):
        key = state.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            USER_STATE.pop(user["id"], None)
            await api.send(chat_id, "Товар больше недоступен.", main_keyboard(user))
            return
        dates = text.strip()
        if len(dates) < 1 or len(dates) > 100:
            await api.send(chat_id, "Укажи даты, например: 24, 25, 26")
            return
        if await finish_purchase(api, user, p, int(p["price"]), "выходные: " + dates):
            await api.send(chat_id, f"✅ Успешно! Куплены выходные по выбору: {dates}. Остаток: {get_balance(user['id'])} 🪙", main_keyboard(user))
        else:
            await api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
        USER_STATE.pop(user["id"], None)
    elif state.startswith("edit:"):
        key = state.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            USER_STATE.pop(user["id"], None)
            await api.send(chat_id, "Товар не найден.", admin_keyboard())
            return
        # Формат для выбора: название | цена магазина | цена бара
        # Фиксированные: название | цена
        parts = [x.strip() for x in text.split("|")]
        try:
            with db() as c:
                if p["kind"] == "choice":
                    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                        await api.send(chat_id, "Формат: Название | цена из магазина | цена из бара")
                        return
                    c.execute("UPDATE products SET name=?,shop_price=?,bar_price=? WHERE key=?",
                              (parts[0], int(parts[1]), int(parts[2]), key))
                else:
                    if len(parts) != 2 or not parts[1].isdigit():
                        await api.send(chat_id, "Формат: Название | цена")
                        return
                    c.execute("UPDATE products SET name=?,price=? WHERE key=?",
                              (parts[0], int(parts[1]), key))
            await api.send(chat_id, "✅ Товар обновлён.", admin_keyboard())
        finally:
            USER_STATE.pop(user["id"], None)
    elif state == "newproduct":
        # Формат: Название | цена
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 2 or not parts[0] or not parts[1].isdigit() or int(parts[1]) <= 0:
            await api.send(chat_id, "Формат нового товара: Название | цена")
            return
        key = "custom_" + str(int(datetime.now().timestamp()))
        with db() as c:
            c.execute(
                "INSERT INTO products(key,name,kind,price,active) VALUES(?,?,'fixed',?,1)",
                (key, parts[0], int(parts[1])),
            )
        USER_STATE.pop(user["id"], None)
        await api.send(chat_id, "✅ Товар добавлен.", admin_keyboard())
    elif state.startswith("edittask:"):
        task_id = state.split(":", 1)[1]
        parts = [x.strip() for x in text.split("|")]
        # Формат: Название | баллы | тип (смена/особое)
        if len(parts) != 3 or not parts[1].isdigit() or parts[2].lower() not in ("смена", "особое"):
            await api.send(chat_id, "Формат: Название | баллы | смена/особое")
            return
        try:
            with db() as c:
                row = c.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone()
                if not row:
                    await api.send(chat_id, "Задание не найдено.", admin_keyboard())
                    return
                c.execute("UPDATE tasks SET name=?,points=?,kind=? WHERE id=?",
                          (parts[0], int(parts[1]), parts[2].lower(), task_id))
            await api.send(chat_id, "✅ Задание обновлено.", admin_keyboard())
        finally:
            USER_STATE.pop(user["id"], None)
    elif state == "newtask":
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 3 or not parts[0] or not parts[1].isdigit() or int(parts[1]) <= 0 \
                or parts[2].lower() not in ("смена", "особое"):
            await api.send(chat_id, "Формат нового задания: Название | баллы | смена/особое")
            return
        with db() as c:
            c.execute("INSERT INTO tasks(kind,name,points,active) VALUES(?,?,?,1)",
                      (parts[2].lower(), parts[0], int(parts[1])))
        USER_STATE.pop(user["id"], None)
        await api.send(chat_id, "✅ Задание добавлено.", admin_keyboard())
    elif state == "block":
        target = text.strip().lstrip("@")
        with db() as c:
            row = None
            if target.isdigit():
                row = c.execute("SELECT user_id,username FROM users WHERE user_id=?", (int(target),)).fetchone()
            else:
                row = c.execute(
                    "SELECT user_id,username FROM users WHERE lower(username)=?", (target.lower(),)
                ).fetchone()
            if not row:
                await api.send(chat_id, "Пользователь не найден. Он должен хотя бы раз запустить бота.", admin_keyboard())
                return
            c.execute(
                "INSERT OR IGNORE INTO blocked(user_id,username,created_at) VALUES(?,?,?)",
                (row["user_id"], row["username"] or "", now()),
            )
        USER_STATE.pop(user["id"], None)
        label = "@" + row["username"] if row["username"] else str(row["user_id"])
        await api.send(chat_id, f"🚫 {label} заблокирован.", admin_keyboard())
    elif state.startswith("admin_rate:"):
        rid = state.split(":", 1)[1]
        parts = text.split(maxsplit=1)
        if not parts or not parts[0].lstrip("+").isdigit() or int(parts[0]) <= 0:
            await api.send(chat_id, "Формат: баллы комментарий (например: 3 Отлично сделано!)")
            return
        points = int(parts[0])
        comment = parts[1].strip() if len(parts) > 1 else "Все хорошо!"
        with db() as c:
            review = c.execute("SELECT * FROM task_reviews WHERE id=?", (rid,)).fetchone()
            if not review or review["status"] != "pending":
                await api.send(chat_id, "Заявка уже обработана.", admin_keyboard())
                USER_STATE.pop(user["id"], None)
                return
            c.execute("UPDATE task_reviews SET status='approved', points=?, comment=? WHERE id=?",
                      (points, comment, rid))
        add_balance(review["user_id"], points, user["id"], "Особое задание зачтено")
        try:
            await api.send(review["user_id"],
                           f"✅ Задание зачтено! +{points} 🪙\n💬 Комментарий: {comment}")
        except Exception:
            log.exception("Не удалось отправить бармену результат проверки")
        USER_STATE.pop(user["id"], None)
        await api.send(chat_id, f"✅ Зачтено: +{points} 🪙, комментарий отправлен бармену.", admin_keyboard())
    elif state.startswith("admin_fail:"):
        rid = state.split(":", 1)[1]
        comment = text.strip() or "Задание не зачтено."
        with db() as c:
            review = c.execute("SELECT * FROM task_reviews WHERE id=?", (rid,)).fetchone()
            if not review or review["status"] != "pending":
                await api.send(chat_id, "Заявка уже обработана.", admin_keyboard())
                USER_STATE.pop(user["id"], None)
                return
            c.execute("UPDATE task_reviews SET status='rejected', comment=? WHERE id=?",
                      (comment, rid))
        try:
            await api.send(review["user_id"], f"❌ Задание не зачтено.\n💬 Комментарий: {comment}")
        except Exception:
            log.exception("Не удалось отправить бармену результат проверки")
        USER_STATE.pop(user["id"], None)
        await api.send(chat_id, "✅ Комментарий отправлен бармену.", admin_keyboard())


async def handle_callback(api, callback):
    data = callback.get("data", "")
    user = callback.get("from", {})
    chat_id = callback.get("message", {}).get("chat", {}).get("id")
    await api.answer_callback(callback["id"])
    if not chat_id or not user.get("id"):
        return
    if is_blocked(user):
        await api.send(chat_id, "🚫 Доступ к боту для вас закрыт.")
        return
    upsert_user(user)
    if data == "back:main":
        await api.send(chat_id, "Главное меню.", main_keyboard(user))
        return
    if data == "back:admin":
        if is_admin(user):
            await api.send(chat_id, "Админ-меню:", admin_keyboard())
        return
    if data.startswith("product:"):
        key = data.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            await api.send(chat_id, "Товар недоступен.", main_keyboard(user))
            return
        if p["kind"] == "choice":
            await api.send(chat_id, f'Выбери, откуда взять {p["name"]}:',
                inline([
                    [{"text": f'Из магазина — {p["shop_price"]} 🪙', "callback_data": f"buy:{key}:shop"}],
                    [{"text": f'Из бара — {p["bar_price"]} 🪙', "callback_data": f"buy:{key}:bar"}],
                    [{"text": BACK, "callback_data": "back:shop"}],
                ]))
        elif p["kind"] == "weekend":
            if get_balance(user["id"]) < int(p["price"]):
                await api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
            else:
                USER_STATE[user["id"]] = "weekend:" + key
                await api.send(chat_id, "Какие дни ты хочешь отдыхать? Напиши даты, например: 24, 25, 26. Для отмены нажми «↩️ В зад».")
        else:
            success = await finish_purchase(api, user, p, int(p["price"]))
            if success:
                await api.send(chat_id, f'✅ Успешно! Куплено: {p["name"]}. Остаток: {get_balance(user["id"])} 🪙', main_keyboard(user))
            else:
                await api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
    elif data.startswith("buy:"):
        _, key, source = data.split(":", 2)
        p = product_by_key(key)
        if not p or p["kind"] != "choice":
            await api.send(chat_id, "Товар недоступен.", main_keyboard(user))
            return
        amount = int(p["shop_price"] if source == "shop" else p["bar_price"])
        source_text = "из магазина" if source == "shop" else "из бара"
        success = await finish_purchase(api, user, p, amount, source_text)
        if success:
            await api.send(chat_id, f'✅ Успешно! Куплено: {p["name"]} ({source_text}, {amount} монет). Остаток: {get_balance(user["id"])} 🪙', main_keyboard(user))
        else:
            await api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
    elif data == "sendphoto":
        USER_STATE[user["id"]] = "await_photo"
        await api.send(chat_id, "Жду фото📸")
    elif data.startswith("edit:"):
        if not is_admin(user):
            return
        key = data.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            await api.send(chat_id, "Товар не найден.", admin_keyboard())
            return
        USER_STATE[user["id"]] = "edit:" + key
        if p["kind"] == "choice":
            prompt = f'Отправь: Название | цена из магазина | цена из бара\nСейчас: {p["name"]} | {p["shop_price"]} | {p["bar_price"]}'
        else:
            prompt = f'Отправь: Название | цена\nСейчас: {p["name"]} | {p["price"]}'
        await api.send(chat_id, prompt, admin_keyboard())
    elif data == "addproduct":
        if not is_admin(user):
            return
        USER_STATE[user["id"]] = "newproduct"
        await api.send(chat_id, "Отправь новый товар в формате: Название | цена", admin_keyboard())
    elif data.startswith("edittask:"):
        if not is_admin(user):
            return
        task_id = data.split(":", 1)[1]
        with db() as c:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            await api.send(chat_id, "Задание не найдено.", admin_keyboard())
            return
        USER_STATE[user["id"]] = "edittask:" + task_id
        await api.send(
            chat_id,
            f'Отправь: Название | баллы | смена/особое\nСейчас: {row["name"]} | {row["points"]} | {row["kind"]}',
            admin_keyboard(),
        )
    elif data.startswith("deltask:"):
        if not is_admin(user):
            return
        task_id = data.split(":", 1)[1]
        with db() as c:
            c.execute("UPDATE tasks SET active=0 WHERE id=?", (task_id,))
        await api.send(chat_id, "🗑 Задание удалено.", admin_keyboard())
    elif data == "addtask":
        if not is_admin(user):
            return
        USER_STATE[user["id"]] = "newtask"
        await api.send(chat_id, "Отправь новое задание в формате: Название | баллы | смена/особое", admin_keyboard())
    elif data == "blockuser":
        if not is_admin(user):
            return
        USER_STATE[user["id"]] = "block"
        await api.send(chat_id, "Отправь user_id или @username пользователя для блокировки:", admin_keyboard())
    elif data.startswith("unblock:"):
        if not is_admin(user):
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            c.execute("DELETE FROM blocked WHERE user_id=?", (target,))
        await api.send(chat_id, "✅ Пользователь разблокирован.", admin_keyboard())
    elif data == "back:shop":
        await api.send(chat_id, "Выбери товар:", shop_keyboard())
    elif data.startswith("taskok:"):
        if not is_admin(user):
            return
        rid = data.split(":", 1)[1]
        USER_STATE[user["id"]] = "admin_rate:" + rid
        await api.send(chat_id, "Отправь: баллы комментарий\nНапример: 3 Отлично сделано! Если комментарий не нужен — просто число.", admin_keyboard())
    elif data.startswith("taskfail:"):
        if not is_admin(user):
            return
        rid = data.split(":", 1)[1]
        USER_STATE[user["id"]] = "admin_fail:" + rid
        await api.send(chat_id, "Отправь комментарий бармену (что нужно исправить):", admin_keyboard())


async def main():
    if not BOT_TOKEN or BOT_TOKEN.startswith("ВСТАВЬТЕ_"):
        raise SystemExit(
            "Не задан токен. На хостинге добавьте переменную окружения TELEGRAM_BOT_TOKEN, "
            "или впишите токен в BOT_TOKEN в начале файла."
        )
    init_db()
    api = Telegram(BOT_TOKEN)
    await api.call("deleteWebhook", {"drop_pending_updates": True})
    offset = None
    log.info("Бармен-бот запущен. Открой бота в Telegram и отправь /start.")
    while True:
        try:
            payload = {"timeout": 30}
            if offset is not None:
                payload["offset"] = offset
            updates = await api.call("getUpdates", payload)
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    if update.get("message"):
                        await handle_message(api, update["message"])
                    elif update.get("callback_query"):
                        await handle_callback(api, update["callback_query"])
                except Exception:
                    log.exception("Не удалось обработать обновление")
        except Exception:
            log.exception("Ошибка Telegram API; повтор через 5 секунд")
            await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nБот остановлен.")
