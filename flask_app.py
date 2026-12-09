#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram-бот барной команды — webhook-версия для PythonAnywhere.
Токен хранится в файле token.txt рядом с этим файлом (одна строка).
Адрес вебхука: https://ИМЯ.pythonanywhere.com/webhook/СЕКРЕТ
Регистрация вебхука: открой в браузере https://ИМЯ.pythonanywhere.com/setup/СЕКРЕТ
"""

import json
import time
import logging
import os
import sqlite3
import urllib.request
from datetime import datetime

from flask import Flask, abort, request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Токен: сначала переменная окружения, потом файл token.txt
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
if not BOT_TOKEN:
    try:
        with open(os.path.join(BASE_DIR, "token.txt"), encoding="utf-8") as f:
            BOT_TOKEN = f.read().strip()
    except OSError:
        pass

# Секретная часть адреса вебхука. Лучше заменить на свою длинную строку.
WEBHOOK_SECRET = "barbot-9f3k21"

DB_FILE = os.path.join(BASE_DIR, "bar_bot.sqlite3")

ADMIN_USERNAMES = {"natalia_estrina", "anton_domovoi"}
PURCHASE_NOTIFY_USERNAME = "anton_domovoi"
KEEP_CHAT_ID = 938735821

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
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

    def call(self, method, payload=None):
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            self.base + method,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        for _attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=10) as response:
                    result = json.loads(response.read().decode("utf-8"))
                break
            except Exception as _e:
                _err=_e
                time.sleep(1)
            else:
                raise _err
        else:
            raise _err
        if not result.get("ok"):
            raise RuntimeError(result.get("description", "Telegram API error"))
        return result["result"]

    def delete_last(self, chat_id):
        if chat_id == KEEP_CHAT_ID:
            return
        mid = get_last_msg(chat_id)
        if mid is None:
            return
        clear_last_msg(chat_id)
        try:
            self.call("deleteMessage", {"chat_id": chat_id, "message_id": mid})
        except Exception:
            pass  # сообщение старше 48 часов или уже удалено

    def send(self, chat_id, text, keyboard=None, keep=False):
        if chat_id != KEEP_CHAT_ID and not keep:
            self.delete_last(chat_id)
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if keyboard is not None:
            payload["reply_markup"] = keyboard
        result = self.call("sendMessage", payload)
        if chat_id != KEEP_CHAT_ID:
            set_last_msg(chat_id, result["message_id"])
        return result

    def delete_user_message(self, chat_id, message_id):
        if chat_id == KEEP_CHAT_ID or not message_id:
            return
        try:
            self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
        except Exception:
            pass

    def copy_to_admin(self, from_chat_id, message_id, caption, keyboard=None):
        payload = {
            "chat_id": KEEP_CHAT_ID,
            "from_chat_id": from_chat_id,
            "message_id": message_id,
            "caption": caption,
            "parse_mode": "HTML",
        }
        if keyboard is not None:
            payload["reply_markup"] = keyboard
        return self.call("copyMessage", payload)

    def answer_callback(self, callback_id, text=""):
        try:
            self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})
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
        # Состояния диалогов и "последнее сообщение бота" — в базе, а не в памяти.
        c.execute("""CREATE TABLE IF NOT EXISTS user_state(
            user_id INTEGER PRIMARY KEY,
            state TEXT NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS last_bot_msg(
            chat_id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL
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


def get_state(user_id):
    with db() as c:
        r = c.execute("SELECT state FROM user_state WHERE user_id=?", (user_id,)).fetchone()
    return r["state"] if r else None


def set_state(user_id, state):
    with db() as c:
        c.execute(
            """INSERT INTO user_state(user_id,state) VALUES(?,?)
            ON CONFLICT(user_id) DO UPDATE SET state=excluded.state""",
            (user_id, state),
        )


def clear_state(user_id):
    with db() as c:
        c.execute("DELETE FROM user_state WHERE user_id=?", (user_id,))


def get_last_msg(chat_id):
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS last_bot_msg (chat_id INTEGER PRIMARY KEY, message_id INTEGER)")
        r = c.execute("SELECT message_id FROM last_bot_msg WHERE chat_id=?", (chat_id,)).fetchone()
        return r["message_id"] if r else None


def set_last_msg(chat_id, message_id):
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS last_bot_msg (chat_id INTEGER PRIMARY KEY, message_id INTEGER)")
        c.execute(
            """INSERT INTO last_bot_msg(chat_id,message_id) VALUES(?,?)
            ON CONFLICT(chat_id) DO UPDATE SET message_id=excluded.message_id""",
            (chat_id, message_id),
        )


def clear_last_msg(chat_id):
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS last_bot_msg (chat_id INTEGER PRIMARY KEY, message_id INTEGER)")

        c.execute("DELETE FROM last_bot_msg WHERE chat_id=?", (chat_id,))


def upsert_user(user):
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            balance INTEGER NOT NULL DEFAULT 0,
            created_at TEXT
        )""")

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
        c.execute("CREATE TABLE IF NOT EXISTS blocked (user_id INTEGER, username TEXT)")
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
        rows = c.execute("SELECT * FROM tasks WHERE active=1 ORDER BY id").fetchall()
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


def notify_purchase(api, text):
    with db() as c:
        row = c.execute(
            "SELECT user_id FROM users WHERE lower(username)=?",
            (PURCHASE_NOTIFY_USERNAME.lower(),),
        ).fetchone()
    if row:
        try:
            api.send(row["user_id"], text, keep=True)
        except Exception:
            log.exception("Не удалось отправить уведомление о покупке")
    else:
        log.warning("Администратор уведомлений не запускал бота: @%s", PURCHASE_NOTIFY_USERNAME)


def finish_purchase(api, user, p, amount, details=""):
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
    notify_purchase(api, f"🍺 Бармен {label} купил: {desc}, {amount} монет.")
    return True


def submit_task_photo(api, chat_id, user, message_id):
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
        api.copy_to_admin(chat_id, message_id, caption, keyboard)
    except Exception:
        log.exception("Не удалось переслать фото задания старшему")
        api.send(chat_id, "⚠️ Не удалось отправить фото старшему, попробуйте ещё раз.", main_keyboard(user))
        clear_state(user["id"])
        return
    clear_state(user["id"])
    api.send(chat_id, "Успешно,ожидайте.", main_keyboard(user))


def handle_message(api, message):
    user = message.get("from", {})
    chat_id = message["chat"]["id"]
    msg_id = message.get("message_id")
    text = (message.get("text") or "").strip()
    has_photo = bool(message.get("photo"))
    if not user.get("id"):
        return

    if is_blocked(user):
        api.delete_user_message(chat_id, msg_id)
        api.send(chat_id, "🚫 Доступ к боту для вас закрыт.")
        return

    upsert_user(user)

    if not has_photo:
        api.delete_user_message(chat_id, msg_id)

    state = get_state(user["id"])

    if text.startswith("/start"):
        clear_state(user["id"])
        api.send(chat_id, "Привет! Выбирай действие в меню.", main_keyboard(user))
        return

    if state == "await_photo":
        if has_photo:
            submit_task_photo(api, chat_id, user, msg_id)
        else:
            api.send(chat_id, "Жду фото📸 — пришлите фотографию кнопкой 📎 (скрепка).")
        return

    if state:
        handle_state(api, chat_id, user, text, state)
        return

    if text in ("🛒 Магазин", "Магазин"):
        api.send(chat_id, "Выбери товар:", shop_keyboard())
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
        api.send(chat_id, "\n".join(lines) if lines else "Пока участников нет.", main_keyboard(user))
    elif text == "🪙 Как заработать монеты":
        api.send(
            chat_id,
            "Все проще чем кажется.\nВыполняй обычное закрытие бара, твой старший бармен оценит это по 10 бальной шкале: 1 балл = 1 монетка. Качественно закрыл бар, сделал добрые дела на смену — получил 10 монет. Не сделал добрые дела и качественное закрытие — получил 0 и бонусом пиздюль с наказанием.🥰",
            main_keyboard(user),
        )
    elif text == "🚧 Задания":
        api.send(
            chat_id,
            tasks_text(),
            inline([[{"text": "📸 Отправить фото готового задания✅", "callback_data": "sendphoto"}]]),
        )
    elif text == "👤 Мой баланс":
        api.send(chat_id, f"Твой баланс: {get_balance(user['id'])} 🪙", main_keyboard(user))
    elif text == "⚙️ Админ-меню" and is_admin(user):
        api.send(chat_id, "Админ-меню:", admin_keyboard())
    elif text == "➕ Начислить монеты" and is_admin(user):
        set_state(user["id"], "add")
        api.send(chat_id, "Введи: user_id сумма причина\nНапример: 123456789 10 Хорошее закрытие", admin_keyboard())
    elif text == "➖ Списать монеты" and is_admin(user):
        set_state(user["id"], "take")
        api.send(chat_id, "Введи: user_id сумма причина", admin_keyboard())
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
        api.send(chat_id, "\n".join(lines) if lines else "История пуста.", admin_keyboard())
    elif text == "🛒 Редактировать магазин" and is_admin(user):
        rows = []
        for p in products():
            rows.append([{"text": f'{p["name"]} — изменить цену/название', "callback_data": f'edit:{p["key"]}'}])
        rows.append([{"text": "➕ Добавить товар", "callback_data": "addproduct"}])
        rows.append([{"text": BACK, "callback_data": "back:admin"}])
        api.send(chat_id, "Выбери товар для редактирования:", inline(rows))
    elif text == "📝 Редактировать задания" and is_admin(user):
        api.send(chat_id, "Выбери задание:", tasks_admin_keyboard())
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
        api.send(chat_id, "\n".join(lines) if lines else "Пользователей пока нет.", admin_keyboard())
    elif text == "🚫 Блокировки" and is_admin(user):
        api.send(chat_id, "Управление доступом:", blocked_keyboard())
    elif text == BACK or text in ("/menu",):
        clear_state(user["id"])
        api.send(chat_id, "Главное меню.", main_keyboard(user))
    elif text.startswith("/add ") or text.startswith("/take "):
        if not is_admin(user):
            api.send(chat_id, "Эта команда доступна только администратору.", main_keyboard(user))
            return
        parts = text.split(maxsplit=3)
        if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
            api.send(chat_id, "Формат: /add user_id сумма причина или /take user_id сумма причина", main_keyboard(user))
            return
        amount = int(parts[2])
        if amount <= 0:
            api.send(chat_id, "Сумма должна быть больше нуля.", main_keyboard(user))
            return
        delta = amount if parts[0] == "/add" else -amount
        result = add_balance(int(parts[1]), delta, user["id"], parts[3] if len(parts) > 3 else "Ручная корректировка")
        if result is False:
            api.send(chat_id, "Пользователь ещё не запускал бота. Попроси его нажать /start.", main_keyboard(user))
        elif result is None:
            api.send(chat_id, "У пользователя недостаточно монет.", main_keyboard(user))
        else:
            api.send(chat_id, f"✅ Баланс пользователя <code>{parts[1]}</code> изменён на {delta:+} 🪙. Новый баланс: {get_balance(int(parts[1]))} 🪙", main_keyboard(user))
    else:
        api.send(chat_id, "Не понял команду. Выбери действие в меню.", main_keyboard(user))


def handle_state(api, chat_id, user, text, state):
    if text in ("/cancel", BACK):
        clear_state(user["id"])
        api.send(chat_id, "Отменено.", main_keyboard(user))
        return
    if state in ("add", "take"):
        parts = text.split(maxsplit=2)
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit() or int(parts[1]) <= 0:
            api.send(chat_id, "Неверный формат. Нужно: user_id сумма причина")
            return
        target, amount = int(parts[0]), int(parts[1])
        reason = parts[2] if len(parts) > 2 else "Ручная корректировка"
        delta = amount if state == "add" else -amount
        result = add_balance(target, delta, user["id"], reason)
        if result is False:
            api.send(chat_id, "Пользователь ещё не запускал бота. Попроси его нажать /start.", admin_keyboard())
        elif result is None:
            api.send(chat_id, "У пользователя недостаточно монет.", admin_keyboard())
        else:
            api.send(chat_id, f"✅ Баланс изменён. Новый баланс: {get_balance(target)} 🪙", admin_keyboard())
        clear_state(user["id"])
    elif state.startswith("weekend:"):
        key = state.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            clear_state(user["id"])
            api.send(chat_id, "Товар больше недоступен.", main_keyboard(user))
            return
        dates = text.strip()
        if len(dates) < 1 or len(dates) > 100:
            api.send(chat_id, "Укажи даты, например: 24, 25, 26")
            return
        if finish_purchase(api, user, p, int(p["price"]), "выходные: " + dates):
            api.send(chat_id, f"✅ Успешно! Куплены выходные по выбору: {dates}. Остаток: {get_balance(user['id'])} 🪙", main_keyboard(user))
        else:
            api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
        clear_state(user["id"])
    elif state.startswith("edit:"):
        key = state.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            clear_state(user["id"])
            api.send(chat_id, "Товар не найден.", admin_keyboard())
            return
        parts = [x.strip() for x in text.split("|")]
        try:
            with db() as c:
                if p["kind"] == "choice":
                    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                        api.send(chat_id, "Формат: Название | цена из магазина | цена из бара")
                        return
                    c.execute("UPDATE products SET name=?,shop_price=?,bar_price=? WHERE key=?",
                              (parts[0], int(parts[1]), int(parts[2]), key))
                else:
                    if len(parts) != 2 or not parts[1].isdigit():
                        api.send(chat_id, "Формат: Название | цена")
                        return
                    c.execute("UPDATE products SET name=?,price=? WHERE key=?",
                              (parts[0], int(parts[1]), key))
            api.send(chat_id, "✅ Товар обновлён.", admin_keyboard())
        finally:
            clear_state(user["id"])
    elif state == "newproduct":
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 2 or not parts[0] or not parts[1].isdigit() or int(parts[1]) <= 0:
            api.send(chat_id, "Формат нового товара: Название | цена")
            return
        key = "custom_" + str(int(datetime.now().timestamp()))
        with db() as c:
            c.execute(
                "INSERT INTO products(key,name,kind,price,active) VALUES(?,?,'fixed',?,1)",
                (key, parts[0], int(parts[1])),
            )
        clear_state(user["id"])
        api.send(chat_id, "✅ Товар добавлен.", admin_keyboard())
    elif state.startswith("edittask:"):
        task_id = state.split(":", 1)[1]
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 3 or not parts[1].isdigit() or parts[2].lower() not in ("смена", "особое"):
            api.send(chat_id, "Формат: Название | баллы | смена/особое")
            return
        try:
            with db() as c:
                row = c.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone()
                if not row:
                    api.send(chat_id, "Задание не найдено.", admin_keyboard())
                    return
                c.execute("UPDATE tasks SET name=?,points=?,kind=? WHERE id=?",
                          (parts[0], int(parts[1]), parts[2].lower(), task_id))
            api.send(chat_id, "✅ Задание обновлено.", admin_keyboard())
        finally:
            clear_state(user["id"])
    elif state == "newtask":
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 3 or not parts[0] or not parts[1].isdigit() or int(parts[1]) <= 0 \
                or parts[2].lower() not in ("смена", "особое"):
            api.send(chat_id, "Формат нового задания: Название | баллы | смена/особое")
            return
        with db() as c:
            c.execute("INSERT INTO tasks(kind,name,points,active) VALUES(?,?,?,1)",
                      (parts[2].lower(), parts[0], int(parts[1])))
        clear_state(user["id"])
        api.send(chat_id, "✅ Задание добавлено.", admin_keyboard())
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
                api.send(chat_id, "Пользователь не найден. Он должен хотя бы раз запустить бота.", admin_keyboard())
                return
            c.execute(
                "INSERT OR IGNORE INTO blocked(user_id,username,created_at) VALUES(?,?,?)",
                (row["user_id"], row["username"] or "", now()),
            )
        clear_state(user["id"])
        label = "@" + row["username"] if row["username"] else str(row["user_id"])
        api.send(chat_id, f"🚫 {label} заблокирован.", admin_keyboard())
    elif state.startswith("admin_rate:"):
        rid = state.split(":", 1)[1]
        parts = text.split(maxsplit=1)
        if not parts or not parts[0].lstrip("+").isdigit() or int(parts[0]) <= 0:
            api.send(chat_id, "Формат: баллы комментарий (например: 3 Отлично сделано!)")
            return
        points = int(parts[0])
        comment = parts[1].strip() if len(parts) > 1 else "Все хорошо!"
        with db() as c:
            review = c.execute("SELECT * FROM task_reviews WHERE id=?", (rid,)).fetchone()
            if not review or review["status"] != "pending":
                api.send(chat_id, "Заявка уже обработана.", admin_keyboard())
                clear_state(user["id"])
                return
            c.execute("UPDATE task_reviews SET status='approved', points=?, comment=? WHERE id=?",
                      (points, comment, rid))
        add_balance(review["user_id"], points, user["id"], "Особое задание зачтено")
        try:
            api.send(review["user_id"],
                     f"✅ Задание зачтено! +{points} 🪙\n💬 Комментарий: {comment}")
        except Exception:
            log.exception("Не удалось отправить бармену результат проверки")
        clear_state(user["id"])
        api.send(chat_id, f"✅ Зачтено: +{points} 🪙, комментарий отправлен бармену.", admin_keyboard())
    elif state.startswith("admin_fail:"):
        rid = state.split(":", 1)[1]
        comment = text.strip() or "Задание не зачтено."
        with db() as c:
            review = c.execute("SELECT * FROM task_reviews WHERE id=?", (rid,)).fetchone()
            if not review or review["status"] != "pending":
                api.send(chat_id, "Заявка уже обработана.", admin_keyboard())
                clear_state(user["id"])
                return
            c.execute("UPDATE task_reviews SET status='rejected', comment=? WHERE id=?",
                      (comment, rid))
        try:
            api.send(review["user_id"], f"❌ Задание не зачтено.\n💬 Комментарий: {comment}")
        except Exception:
            log.exception("Не удалось отправить бармену результат проверки")
        clear_state(user["id"])
        api.send(chat_id, "✅ Комментарий отправлен бармену.", admin_keyboard())


def handle_callback(api, callback):
    data = callback.get("data", "")
    user = callback.get("from", {})
    chat_id = callback.get("message", {}).get("chat", {}).get("id")
    api.answer_callback(callback["id"])
    if not chat_id or not user.get("id"):
        return
    if is_blocked(user):
        api.send(chat_id, "🚫 Доступ к боту для вас закрыт.")
        return
    upsert_user(user)
    if data == "back:main":
        api.send(chat_id, "Главное меню.", main_keyboard(user))
        return
    if data == "back:admin":
        if is_admin(user):
            api.send(chat_id, "Админ-меню:", admin_keyboard())
        return
    if data.startswith("product:"):
        key = data.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            api.send(chat_id, "Товар недоступен.", main_keyboard(user))
            return
        if p["kind"] == "choice":
            api.send(chat_id, f'Выбери, откуда взять {p["name"]}:',
                inline([
                    [{"text": f'Из магазина — {p["shop_price"]} 🪙', "callback_data": f"buy:{key}:shop"}],
                    [{"text": f'Из бара — {p["bar_price"]} 🪙', "callback_data": f"buy:{key}:bar"}],
                    [{"text": BACK, "callback_data": "back:shop"}],
                ]))
        elif p["kind"] == "weekend":
            if get_balance(user["id"]) < int(p["price"]):
                api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
            else:
                set_state(user["id"], "weekend:" + key)
                api.send(chat_id, "Какие дни ты хочешь отдыхать? Напиши даты, например: 24, 25, 26. Для отмены нажми «↩️ В зад».")
        else:
            success = finish_purchase(api, user, p, int(p["price"]))
            if success:
                api.send(chat_id, f'✅ Успешно! Куплено: {p["name"]}. Остаток: {get_balance(user["id"])} 🪙', main_keyboard(user))
            else:
                api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
    elif data.startswith("buy:"):
        _, key, source = data.split(":", 2)
        p = product_by_key(key)
        if not p or p["kind"] != "choice":
            api.send(chat_id, "Товар недоступен.", main_keyboard(user))
            return
        amount = int(p["shop_price"] if source == "shop" else p["bar_price"])
        source_text = "из магазина" if source == "shop" else "из бара"
        success = finish_purchase(api, user, p, amount, source_text)
        if success:
            api.send(chat_id, f'✅ Успешно! Куплено: {p["name"]} ({source_text}, {amount} монет). Остаток: {get_balance(user["id"])} 🪙', main_keyboard(user))
        else:
            api.send(chat_id, "❌ Прости, но у тебя пока не хватает монет на это.", main_keyboard(user))
    elif data == "sendphoto":
        set_state(user["id"], "await_photo")
        api.send(chat_id, "Жду фото📸")
    elif data.startswith("edit:"):
        if not is_admin(user):
            return
        key = data.split(":", 1)[1]
        p = product_by_key(key)
        if not p:
            api.send(chat_id, "Товар не найден.", admin_keyboard())
            return
        set_state(user["id"], "edit:" + key)
        if p["kind"] == "choice":
            prompt = f'Отправь: Название | цена из магазина | цена из бара\nСейчас: {p["name"]} | {p["shop_price"]} | {p["bar_price"]}'
        else:
            prompt = f'Отправь: Название | цена\nСейчас: {p["name"]} | {p["price"]}'
        api.send(chat_id, prompt, admin_keyboard())
    elif data == "addproduct":
        if not is_admin(user):
            return
        set_state(user["id"], "newproduct")
        api.send(chat_id, "Отправь новый товар в формате: Название | цена", admin_keyboard())
    elif data.startswith("edittask:"):
        if not is_admin(user):
            return
        task_id = data.split(":", 1)[1]
        with db() as c:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            api.send(chat_id, "Задание не найдено.", admin_keyboard())
            return
        set_state(user["id"], "edittask:" + task_id)
        api.send(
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
        api.send(chat_id, "🗑 Задание удалено.", admin_keyboard())
    elif data == "addtask":
        if not is_admin(user):
            return
        set_state(user["id"], "newtask")
        api.send(chat_id, "Отправь новое задание в формате: Название | баллы | смена/особое", admin_keyboard())
    elif data == "blockuser":
        if not is_admin(user):
            return
        set_state(user["id"], "block")
        api.send(chat_id, "Отправь user_id или @username пользователя для блокировки:", admin_keyboard())
    elif data.startswith("unblock:"):
        if not is_admin(user):
            return
        target = int(data.split(":", 1)[1])
        with db() as c:
            c.execute("DELETE FROM blocked WHERE user_id=?", (target,))
        api.send(chat_id, "✅ Пользователь разблокирован.", admin_keyboard())
    elif data == "back:shop":
        api.send(chat_id, "Выбери товар:", shop_keyboard())
    elif data.startswith("taskok:"):
        if not is_admin(user):
            return
        rid = data.split(":", 1)[1]
        set_state(user["id"], "admin_rate:" + rid)
        api.send(chat_id, "Отправь: баллы комментарий\nНапример: 3 Отлично сделано! Если комментарий не нужен — просто число.", admin_keyboard())
    elif data.startswith("taskfail:"):
        if not is_admin(user):
            return
        rid = data.split(":", 1)[1]
        set_state(user["id"], "admin_fail:" + rid)
        api.send(chat_id, "Отправь комментарий бармену (что нужно исправить):", admin_keyboard())


app = Flask(__name__)


@app.route("/")
def index():
    return "Бот работает. Вебхук: /webhook/СЕКРЕТ, регистрация: /setup/СЕКРЕТ"


@app.route("/setup/<secret>")
def setup(secret):
    if secret != WEBHOOK_SECRET:
        abort(403)
    if not BOT_TOKEN:
        return "ОШИБКА: токен не найден. Создай файл token.txt с токеном и перезагрузи приложение."
    url = request.host_url.rstrip("/") + "/webhook/" + WEBHOOK_SECRET
    result = Telegram(BOT_TOKEN).call("setWebhook", {
        "url": url,
        "drop_pending_updates": True,
        "allowed_updates": ["message", "callback_query"],
    })
    return f"Webhook установлен: {url}<br><pre>{result}</pre>"


@app.route("/webhook/<secret>", methods=["POST"])
def webhook(secret):
    if secret != WEBHOOK_SECRET:
        abort(403)
    if not BOT_TOKEN:
        return "no token", 500
    update = request.get_json(force=True)
    api = Telegram(BOT_TOKEN)
    try:
        if update.get("message"):
            handle_message(api, update["message"])
        elif update.get("callback_query"):
            handle_callback(api, update["callback_query"])
    except Exception:
        log.exception("Не удалось обработать обновление")
    return "ok"


if __name__ == "__main__":
    init_db()
    app.run()

# автосоздание таблиц при каждом запуске
init_db()
