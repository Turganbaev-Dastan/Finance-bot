
import sqlite3
import threading
from datetime import datetime, timedelta
import requests
import telebot
from telebot import types

TOKEN = "8658408073:AAGKTTw4n0g2JcO3_77xPsMsa_QAHbvEk6s"
bot = telebot.TeleBot(TOKEN)

DB_NAME = "finance.db"
FX_URL = "https://fx.kg"
user_state = {}

# Категории
EXPENSE_CATEGORIES = ["🍔 Еда", "🚌 Транспорт", "🎮 Развлечения", "👕 Покупки", "📱 Связь", "📦 Другое"]
INCOME_CATEGORIES = ["💼 Зарплата", "🎓 Стипендия", "💸 Перевод", "🛠 Подработка", "📦 Другое"]


# ================= БАЗА ДАННЫХ =================
def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                amount REAL NOT NULL,
                category TEXT NOT NULL,
                comment TEXT,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS limits (
                user_id INTEGER PRIMARY KEY,
                monthly_limit REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                amount REAL NOT NULL,
                period_days INTEGER NOT NULL,
                next_run TEXT NOT NULL
            )
        """)


init_db()


# ================= ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ =================
def get_user_balance(user_id):
    """Считает текущий баланс пользователя (Доходы - Расходы)"""
    with sqlite3.connect(DB_NAME) as conn:
        cur = conn.cursor()
        cur.execute("SELECT SUM(amount) FROM transactions WHERE user_id = ? AND type = 'income'", (user_id,))
        total_inc = cur.fetchone()[0] or 0.0

        cur.execute("SELECT SUM(amount) FROM transactions WHERE user_id = ? AND type = 'expense'", (user_id,))
        total_exp = cur.fetchone()[0] or 0.0

    return total_inc - total_exp


def check_limit_warning(user_id):
    current_month = datetime.now().strftime("%Y-%m")
    with sqlite3.connect(DB_NAME) as conn:
        cur = conn.cursor()
        cur.execute("SELECT monthly_limit FROM limits WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        if not row or row[0] <= 0:
            return None
        limit = row[0]

        cur.execute("""
            SELECT SUM(amount) FROM transactions 
            WHERE user_id = ? AND type = 'expense' AND created_at LIKE ?
        """, (user_id, f"{current_month}%"))
        spent = cur.fetchone()[0] or 0.0

    percent = (spent / limit) * 100
    if percent >= 100:
        return f"\n\n🚨 **ВНИМАНИЕ!** Вы превысили месячный лимит ({limit:,.0f} сом). Потрачено: {spent:,.0f} сом ({percent:.0f}%)."
    elif percent >= 80:
        return f"\n\n⚠️ **Осторожно!** Вы израсходовали {percent:.0f}% месячного лимита ({spent:,.0f} из {limit:,.0f} сом)."
    return None


def save_transaction(user_id, trans_type, amount, category, comment=""):
    # Проверка баланса перед записью расхода
    if trans_type == "expense":
        current_balance = get_user_balance(user_id)
        if amount > current_balance:
            return f"❌ **Недостаточно средств!**\nУ вас на балансе доступно только: `{current_balance:,.2f} сом`."

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            INSERT INTO transactions (user_id, type, amount, category, comment, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user_id, trans_type, amount, category, comment, now_str))

    type_name = "Доход" if trans_type == "income" else "Расход"
    sign = "+" if trans_type == "income" else "-"
    msg = f"✅ **{type_name} записан:** {sign}{amount:,.2f} сом\n📂 Категория: {category}"
    if comment:
        msg += f"\n📝 Заметка: {comment}"

    if trans_type == "expense":
        warning = check_limit_warning(user_id)
        if warning:
            msg += warning

    return msg


# ================= ФОНОВЫЙ ПОТОК ДЛЯ ПОДПИСОК =================
def subscription_worker():
    while True:
        try:
            now = datetime.now()
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            with sqlite3.connect(DB_NAME) as conn:
                cur = conn.cursor()
                cur.execute("""
                    SELECT id, user_id, name, amount, period_days, next_run 
                    FROM subscriptions WHERE next_run <= ?
                """, (now_str,))
                due_subs = cur.fetchall()

                for sub_id, user_id, name, amount, period_days, next_run in due_subs:
                    # Проверяем баланс и для подписок
                    current_balance = get_user_balance(user_id)
                    if amount > current_balance:
                        try:
                            bot.send_message(user_id, f"⚠️ **Автоплатёж не выполнен ({name})!**\nНедостаточно средств. На балансе: `{current_balance:,.2f} сом`, а нужно: `{amount:,.2f} сом`.", parse_mode="Markdown")
                        except Exception:
                            pass
                        # Сдвигаем дату следующего запуска, чтобы не спамить каждую минуту
                        next_date = (datetime.strptime(next_run, "%Y-%m-%d %H:%M:%S") + timedelta(days=period_days)).strftime("%Y-%m-%d %H:%M:%S")
                        conn.execute("UPDATE subscriptions SET next_run = ? WHERE id = ?", (next_date, sub_id))
                        continue

                    msg = save_transaction(user_id, "expense", amount, "🔄 Подписки", name)
                    next_date = (datetime.strptime(next_run, "%Y-%m-%d %H:%M:%S") + timedelta(days=period_days)).strftime("%Y-%m-%d %H:%M:%S")
                    conn.execute("UPDATE subscriptions SET next_run = ? WHERE id = ?", (next_date, sub_id))

                    try:
                        bot.send_message(user_id, f"🔔 **Автоплатёж выполнен!**\n{msg}", parse_mode="Markdown")
                    except Exception:
                        pass
        except Exception as e:
            print("Ошибка в потоке подписок:", e)
        time.sleep(60)


threading.Thread(target=subscription_worker, daemon=True).start()


# ================= КЛАВИАТУРЫ =================
def main_menu():
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        types.InlineKeyboardButton("💰 Доходы", callback_data="menu_income"),
        types.InlineKeyboardButton("💸 Расходы", callback_data="menu_expense")
    )
    keyboard.add(
        types.InlineKeyboardButton("📊 Итог", callback_data="summary")
    )
    keyboard.add(
        types.InlineKeyboardButton("🎯 Лимит", callback_data="set_limit"),
        types.InlineKeyboardButton("🔄 Подписки", callback_data="subs_menu")
    )
    keyboard.add(
        types.InlineKeyboardButton("💱 Курс валют", callback_data="rates"),
        types.InlineKeyboardButton("🗑 Очистить всё", callback_data="clear_ask")
    )
    return keyboard


def categories_keyboard(trans_type):
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    cats = INCOME_CATEGORIES if trans_type == "income" else EXPENSE_CATEGORIES
    buttons = [types.InlineKeyboardButton(c, callback_data=f"cat_{trans_type}_{c}") for c in cats]
    keyboard.add(*buttons)
    keyboard.add(types.InlineKeyboardButton("🔙 Назад", callback_data="back_main"))
    return keyboard


# ================= ОБРАБОТЧИКИ =================
@bot.message_handler(commands=["start", "help"])
def start(message):
    user_state.pop(message.chat.id, None)
    welcome_text = (
        "👋 **Добро пожаловать в финансовый бот!**\n\n"
        "💡 Записывайте траты и доходы одной строкой прямо в чат:\n"
        "• `-250 обед` — запишет расход 250 сом (если есть баланс)\n"
        "• `+5000 стипендия` — запишет доход\n\n"
        "Или используйте меню ниже:"
    )
    bot.send_message(message.chat.id, welcome_text, reply_markup=main_menu(), parse_mode="Markdown")


@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
    chat_id = call.message.chat.id
    action = call.data
    bot.answer_callback_query(call.id)

    if action == "back_main":
        user_state.pop(chat_id, None)
        bot.edit_message_text("Выберите действие:", chat_id, call.message.message_id, reply_markup=main_menu())

    elif action in ("menu_income", "menu_expense"):
        t_type = "income" if action == "menu_income" else "expense"
        title = "дохода" if t_type == "income" else "расхода"
        bot.edit_message_text(
            f"Выберите категорию {title}:",
            chat_id,
            call.message.message_id,
            reply_markup=categories_keyboard(t_type)
        )

    elif action.startswith("cat_"):
        _, t_type, category = action.split("_", 2)
        user_state[chat_id] = {"step": "amount", "type": t_type, "category": category}
        bot.send_message(
            chat_id,
            f"Категория: **{category}**\n"
            f"Введите сумму в сомах и заметку (например: `350 обед`):",
            parse_mode="Markdown"
        )

    elif action == "summary":
        current_month = datetime.now().strftime("%Y-%m")
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            cur.execute("SELECT SUM(amount) FROM transactions WHERE user_id = ? AND type = 'income'", (chat_id,))
            total_inc = cur.fetchone()[0] or 0.0

            cur.execute("SELECT SUM(amount) FROM transactions WHERE user_id = ? AND type = 'expense'", (chat_id,))
            total_exp = cur.fetchone()[0] or 0.0

            cur.execute("SELECT SUM(amount) FROM transactions WHERE user_id = ? AND type = 'expense' AND created_at LIKE ?", (chat_id, f"{current_month}%"))
            month_exp = cur.fetchone()[0] or 0.0

            cur.execute("SELECT monthly_limit FROM limits WHERE user_id = ?", (chat_id,))
            lim_row = cur.fetchone()

        balance = total_inc - total_exp
        text = (
            f"📊 **Общая статистика:**\n"
            f"💰 Всего доходов: `{total_inc:,.2f} сом`\n"
            f"💸 Всего расходов: `{total_exp:,.2f} сом`\n"
            f"💳 **Текущий баланс: `{balance:,.2f} сом`**\n\n"
            f"📅 **За текущий месяц ({current_month}):**\n"
            f"Потрачено: `{month_exp:,.2f} сом`"
        )
        if lim_row and lim_row[0] > 0:
            left = lim_row[0] - month_exp
            text += f"\n🎯 Лимит: `{lim_row[0]:,.2f} сом` (Остаток: `{left:,.2f} сом`)"

        bot.send_message(chat_id, text, reply_markup=main_menu(), parse_mode="Markdown")

    elif action == "set_limit":
        user_state[chat_id] = {"step": "set_limit"}
        bot.send_message(
            chat_id,
            "🎯 Введите месячный лимит расходов в сомах (например: `15000`).\n"
            "Чтобы отключить лимит, введите `0`:",
            parse_mode="Markdown"
        )

    elif action == "subs_menu":
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            cur.execute("SELECT id, name, amount, period_days, next_run FROM subscriptions WHERE user_id = ?", (chat_id,))
            subs = cur.fetchall()

        kb = types.InlineKeyboardMarkup(row_width=1)
        kb.add(types.InlineKeyboardButton("➕ Добавить подписку", callback_data="add_sub"))
        if subs:
            kb.add(types.InlineKeyboardButton("🗑 Удалить все подписки", callback_data="del_subs"))
        kb.add(types.InlineKeyboardButton("🔙 Назад", callback_data="back_main"))

        if not subs:
            text = "🔄 У вас пока нет регулярных платежей (подписок)."
        else:
            lines = ["🔄 **Ваши регулярные платежи:**\n"]
            for _, name, amt, days, n_run in subs:
                lines.append(f"• **{name}** — {amt:,.0f} сом (раз в {days} дн., след: {n_run[:10]})")
            text = "\n".join(lines)

        bot.edit_message_text(text, chat_id, call.message.message_id, reply_markup=kb, parse_mode="Markdown")

    elif action == "add_sub":
        user_state[chat_id] = {"step": "add_sub"}
        bot.send_message(
            chat_id,
            "Введите данные подписки в формате:\n`Название | Сумма | Период в днях`\n\n"
            "Например: `Интернет | 1200 | 30`",
            parse_mode="Markdown"
        )

    elif action == "del_subs":
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute("DELETE FROM subscriptions WHERE user_id = ?", (chat_id,))
        bot.send_message(chat_id, "✅ Все регулярные платежи удалены.", reply_markup=main_menu())

    elif action == "rates":
        send_currency_rates(chat_id)

    elif action == "clear_ask":
        keyboard = types.InlineKeyboardMarkup(row_width=2)
        keyboard.add(
            types.InlineKeyboardButton("✅ Да, очистить", callback_data="clear_confirm"),
            types.InlineKeyboardButton("❌ Отмена", callback_data="back_main")
        )
        bot.send_message(chat_id, "⚠️ Удалить ВСЕ ваши доходы и расходы?\nЭто действие нельзя отменить.", reply_markup=keyboard)

    elif action == "clear_confirm":
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute("DELETE FROM transactions WHERE user_id = ?", (chat_id,))
        user_state.pop(chat_id, None)
        bot.send_message(chat_id, "✅ Все ваши записи удалены.", reply_markup=main_menu())


# ================= КУРСЫ ВАЛЮТ =================
def send_currency_rates(chat_id):
    try:
        response = requests.get(FX_URL, timeout=10)
        response.raise_for_status()
        result = response.json()

        if isinstance(result, dict):
            rates = result.get("rates", result.get("data", []))
        else:
            rates = result

        if isinstance(rates, dict):
            rates = rates.get("rates", [])

        wanted = {
            "USD": "🇺🇸 Доллар США",
            "EUR": "🇪🇺 Евро",
            "RUB": "🇷🇺 Российский рубль",
            "KZT": "🇰🇿 Казахский тенге",
            "CNY": "🇨🇳 Китайский юань",
            "TRY": "🇹🇷 Турецкая лира",
            "UZS": "🇺🇿 Узбекский сум",
        }

        found = {}
        for item in rates:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code", item.get("currency", ""))).upper()
            rate = item.get("rate", item.get("value", item.get("central_rate")))
            if code and rate is not None:
                try:
                    found[code] = float(rate)
                except (ValueError, TypeError):
                    continue

        lines = ["💱 **Курсы валют к сому:**\n"]
        for code, name in wanted.items():
            if code in found:
                lines.append(f"{name}: 1 {code} = {found[code]:.4f} сом")

        if len(lines) == 1:
            bot.send_message(chat_id, "Не удалось распознать данные курсов валют.")
            return

        bot.send_message(chat_id, "\n".join(lines), reply_markup=main_menu(), parse_mode="Markdown")

    except Exception as error:
        print("Ошибка получения курса:", error)
        bot.send_message(chat_id, "Не удалось получить курсы валют. Попробуйте позже.", reply_markup=main_menu())


# ================= ПАРСИНГ ВВОДА =================
def parse_amount_and_comment(text):
    parts = text.strip().split()
    try:
        amount = float(parts[0].replace(",", "."))
        if amount <= 0:
            return None, "Сумма должна быть больше нуля."
    except ValueError:
        return None, "Не удалось распознать сумму. Пример: `500` или `250 обед`"

    comment = " ".join(parts[1:])
    return amount, comment


@bot.message_handler(func=lambda message: bool(message.text))
def handle_message(message):
    chat_id = message.chat.id
    text = message.text.strip()

    if chat_id in user_state:
        state = user_state[chat_id]

        if state["step"] == "amount":
            amount, comment = parse_amount_and_comment(text)
            if amount is None:
                bot.send_message(chat_id, f"❌ {comment}", parse_mode="Markdown")
                return

            reply = save_transaction(chat_id, state["type"], amount, state["category"], comment)
            user_state.pop(chat_id, None)
            bot.send_message(chat_id, reply, reply_markup=main_menu(), parse_mode="Markdown")
            return

        elif state["step"] == "set_limit":
            try:
                limit_val = float(text.replace(",", "."))
                if limit_val < 0:
                    raise ValueError
            except ValueError:
                bot.send_message(chat_id, "❌ Введите корректное положительное число (или 0 для отключения).")
                return

            with sqlite3.connect(DB_NAME) as conn:
                conn.execute("INSERT OR REPLACE INTO limits (user_id, monthly_limit) VALUES (?, ?)", (chat_id, limit_val))

            user_state.pop(chat_id, None)
            msg = "✅ Месячный лимит отключен." if limit_val == 0 else f"✅ Установлен месячный лимит: **{limit_val:,.2f} сом**"
            bot.send_message(chat_id, msg, reply_markup=main_menu(), parse_mode="Markdown")
            return

        elif state["step"] == "add_sub":
            parts = [p.strip() for p in text.split("|")]
            if len(parts) != 3:
                bot.send_message(chat_id, "❌ Неверный формат. Используйте: `Название | Сумма | Дни`", parse_mode="Markdown")
                return
            try:
                name = parts[0]
                amt = float(parts[1].replace(",", "."))
                days = int(parts[2])
                if amt <= 0 or days <= 0 or not name:
                    raise ValueError
            except ValueError:
                bot.send_message(chat_id, "❌ Проверьте правильность суммы и количества дней.")
                return

            next_run = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
            with sqlite3.connect(DB_NAME) as conn:
                conn.execute("""
                    INSERT INTO subscriptions (user_id, name, amount, period_days, next_run)
                    VALUES (?, ?, ?, ?, ?)
                """, (chat_id, name, amt, days, next_run))

            user_state.pop(chat_id, None)
            bot.send_message(
                chat_id,
                f"✅ Подписка **{name}** ({amt:,.0f} сом раз в {days} дн.) добавлена!",
                reply_markup=main_menu(),
                parse_mode="Markdown"
            )
            return

    if text.startswith(("+", "-")):
        t_type = "income" if text.startswith("+") else "expense"
        clean_text = text[1:].strip()

        amount, comment = parse_amount_and_comment(clean_text)
        if amount is None:
            bot.send_message(chat_id, f"❌ {comment}", parse_mode="Markdown")
            return

        comment_lower = comment.lower()
        category = "📦 Другое"
        if t_type == "expense":
            if any(w in comment_lower for w in ["еда", "кофе", "обед", "ужин", "шаурма", "продукты", "кафе"]):
                category = "🍔 Еда"
            elif any(w in comment_lower for w in ["такси", "автобус", "маршрутка", "проезд", "бензин"]):
                category = "🚌 Транспорт"
            elif any(w in comment_lower for w in ["кино", "игра", "гулянка", "парк"]):
                pass # placeholder logic
            elif any(w in comment_lower for w in ["кино", "игра", "гулянка", "парк"]):
                category = "🎮 Развлечения"
            elif any(w in comment_lower for w in ["интернет", "связь", "баланс", "тариф"]):
                category = "📱 Связь"
            elif any(w in comment_lower for w in ["одежда", "куртка", "кроссовки", "магазин"]):
                category = "👕 Покупки"
        else:
            if any(w in comment_lower for w in ["зп", "зарплата", "аванс"]):
                category = "💼 Зарплата"
            elif any(w in comment_lower for w in ["стипендия"]):
                category = "🎓 Стипендия"
            elif any(w in comment_lower for w in ["перевод", "скинули"]):
                category = "💸 Перевод"

        reply = save_transaction(chat_id, t_type, amount, category, comment)
        bot.send_message(chat_id, reply, reply_markup=main_menu(), parse_mode="Markdown")
        return

    bot.send_message(
        chat_id,
        "Выберите действие в меню или напишите быстро, например: `-200 кофе` или `+1000 перевод`.",
        reply_markup=main_menu(),
        parse_mode="Markdown"
    )


print("Финансовый бот запущен!")
bot.infinity_polling()




