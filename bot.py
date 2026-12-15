import asyncio
import json
import os
import sqlite3
from datetime import datetime, timedelta
import pytz
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.types import MessageReactionUpdated
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from groq import AsyncGroq
from ddgs import DDGS

# ================= НАСТРОЙКИ =================
TELEGRAM_TOKEN = "9238911886:AAGRjFIvOGuuS1XwgxcnjiKdccu_GO9ZKNI"
GROQ_API_KEY = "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"
TIMEZONE = pytz.timezone("Europe/Kyiv")
# =============================================

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()
ai_client = AsyncGroq(api_key=GROQ_API_KEY)
scheduler = AsyncIOScheduler(timezone=TIMEZONE)

conn = sqlite3.connect("events.db")
cursor = conn.cursor()
cursor.execute("""
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER,
        message_id INTEGER,
        description TEXT,
        songs TEXT,
        event_time TEXT
    )
""")
cursor.execute("""
    CREATE TABLE IF NOT EXISTS reactions (
        event_id INTEGER,
        user_id INTEGER,
        user_mention TEXT,
        UNIQUE(event_id, user_id)
    )
""")
conn.commit()

chat_history = {}
TRIGGERS = [
    "репа", "репу", "репі", "репетиц", "реакц", "собираемся", "збираємось",
    "збираємося", "сбор", "збір", "встреча", "зустріч", "огонек", "вогник", "плюс", "+"
]

def search_web_music_info(query: str) -> str:
    results_text = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=5):
                results_text.append(f"- {r.get('title')}: {r.get('body')}")
    except Exception as e:
        print(f"[ОШИБКА ПОИСКА] {e}")
    return "\n".join(results_text) if results_text else "Ничего не найдено в поиске."

async def analyze_chat_with_ai(chat_id: int, last_message_id: int):
    messages = chat_history.get(chat_id, [])
    if not messages:
        return

    now_str = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M (%A)")
    chat_text = "\n".join(messages)

    prompt = f"""
    Текущая дата и время: {now_str}.
    Проанализируй переписку из чата музыкальной группы (на украинском или русском языке):
    ---
    {chat_text}
    ---
    Задача: Понять, договорились ли участники о конкретном будущем событии (например, репетиции) с указанием времени, И просят ли они поставить реакции (или отметиться), чтобы понять, кто придет.
    Также вытащи список песен/треков, которые обсуждали для этой репетиции (если их упоминали).
    Игнорируй шутки, воду и лишний текст ("газеты").
    
    Верни ответ СТРОГО в формате JSON:
    {{
        "found": true или false,
        "description": "краткая суть события (где, во сколько, что делаем)",
        "songs": "список песен через запятую или перенос строки (если песен не называли, напиши 'не вказано')",
        "event_time": "YYYY-MM-DD HH:MM",
        "target_message_id": число (ID сообщения из переписки, на которое нужно ставить реакции)
    }}
    Если точного времени нет или это просто болтовня без сбора реакций, верни {{"found": false}}.
    """

    try:
        response = await ai_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0.1
        )
        data = json.loads(response.choices[0].message.content)

        if data.get("found"):
            event_time_str = data["event_time"]
            description = data["description"]
            songs = data.get("songs", "не вказано")
            target_msg_id = data.get("target_message_id", last_message_id)

            event_dt = TIMEZONE.localize(datetime.strptime(event_time_str, "%Y-%m-%d %H:%M"))
            remind_dt = event_dt - timedelta(hours=5)

            if remind_dt > datetime.now(TIMEZONE):
                cursor.execute(
                    "INSERT INTO events (chat_id, message_id, description, songs, event_time) VALUES (?, ?, ?, ?, ?)",
                    (chat_id, target_msg_id, description, songs, event_time_str)
                )
                event_id = cursor.lastrowid
                conn.commit()

                scheduler.add_job(
                    send_polite_reminder,
                    "date",
                    run_date=remind_dt,
                    args=[event_id]
                )
                chat_history[chat_id] = []
                print(f"[УСПЕХ] Напоминание на {remind_dt}: {description} | Песни: {songs}")

    except Exception as e:
        print(f"[ОШИБКА ИИ] {e}")

async def send_polite_reminder(event_id: int):
    cursor.execute("SELECT chat_id, description, songs, event_time FROM events WHERE id = ?", (event_id,))
    row = cursor.fetchone()
    if not row:
        return

    chat_id, description, songs, event_time = row

    cursor.execute("SELECT user_mention FROM reactions WHERE event_id = ?", (event_id,))
    users = [r[0] for r in cursor.fetchall()]
    mentions_str = ", ".join(users) if users else "ребята (никто пока не поставил реакцию)"

    prompt = f"""
    Ты — очень вежливый, дружелюбный и заботливый помощник музыкальной группы в Telegram.
    Напиши напоминание в чат (на том же языке, на котором описано событие) о том, что через 5 часов состоится событие: "{description}" (начало в {event_time}).
    Обязательно добавь красивый и четкий список песен/треков на эту репетицию: "{songs}" (если указано 'не вказано', просто мягко напомни не забыть ноты/тексты).
    Обязательно вежливо обратись и отметь тех, кто подтвердил участие реакцией: {mentions_str}.
    Пиши живым, теплым языком, каждый раз придумывай новую формулировку без сухих шаблонов.
    """

    try:
        response = await ai_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.8
        )
        await bot.send_message(chat_id=chat_id, text=response.choices[0].message.content, parse_mode="Markdown")
    except Exception as e:
        print(f"[ОШИБКА ОТПРАВКИ] {e}")

async def answer_direct_question(message: types.Message, chat_id: int):
    recent_context = "\n".join(chat_history.get(chat_id, [])[-15:])
    clean_question = message.text.replace("@Groq", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()

    try:
        await bot.send_chat_action(chat_id=chat_id, action="typing")

        query_prompt = f"""
        Пользователь задал вопрос: "{clean_question}".
        Если вопрос касается музыки (темп BPM, тональность, аккорды, текст песни, исполнитель), составь 1 короткий поисковый запрос для DuckDuckGo, чтобы найти точные данные (например: "Океан Ельзи Обійми BPM темп" или "название песни аккорды").
        Если это обычный вопрос, не требующий поиска (например, "привет" или вопрос про переписку), верни слово NONE.
        Верни ТОЛЬКО поисковый запрос или NONE.
        """
        q_resp = await ai_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": query_prompt}],
            temperature=0.1
        )
        search_query = q_resp.choices[0].message.content.strip().strip('"')

        web_data = ""
        if search_query and search_query != "NONE":
            loop = asyncio.get_running_loop()
            web_data = await loop.run_in_executor(None, search_web_music_info, search_query)

        prompt = f"""
        Ты — вежливый, умный и дружелюбный ИИ-помощник музыкальной группы в Telegram.
        Последние сообщения из чата (для контекста):
        ---
        {recent_context}
        ---
        Свежие данные из поиска в интернете по запросу "{search_query}":
        ---
        {web_data}
        ---
        Участник {message.from_user.first_name} спросил: "{clean_question}".
        Используй найденные в интернете данные (укажи точный BPM, тональность или аккорды, если они нашлись; если в поиске нет точной цифры — честно скажи об этом).
        Ответь вежливо, четко и на том же языке, на котором задан вопрос (украинском или русском).
        """
        response = await ai_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.5
        )
        await message.reply(response.choices[0].message.content)
    except Exception as e:
        print(f"[ОШИБКА ОТВЕТА НА ВОПРОС] {e}")

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def handle_group_message(message: types.Message):
    chat_id = message.chat.id
    if chat_id not in chat_history:
        chat_history[chat_id] = []

    sender = message.from_user.first_name or "Участник"
    formatted_msg = f"[ID:{message.message_id}] {sender}: {message.text}"
    chat_history[chat_id].append(formatted_msg)

    if len(chat_history[chat_id]) > 30:
        chat_history[chat_id].pop(0)

    text_lower = message.text.lower()

    if "@groq" in text_lower or "@preo_kids_bot" in text_lower:
        await answer_direct_question(message, chat_id)
        return

    if any(word in text_lower for word in TRIGGERS):
        await analyze_chat_with_ai(chat_id, message.message_id)

@dp.message_reaction()
async def handle_reaction(event: MessageReactionUpdated):
    if not event.user:
        return

    chat_id = event.chat.id
    msg_id = event.message_id
    user = event.user

    cursor.execute("SELECT id FROM events WHERE chat_id = ? AND message_id = ?", (chat_id, msg_id))
    row = cursor.fetchone()
    if not row:
        return

    event_id = row[0]
    mention = f"@{user.username}" if user.username else f"[{user.first_name}](tg://user?id={user.id})"

    if event.new_reaction:
        cursor.execute(
            "INSERT OR IGNORE INTO reactions (event_id, user_id, user_mention) VALUES (?, ?, ?)",
            (event_id, user.id, mention)
        )
                conn.commit()
    else:
        cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (event_id, user.id))
        conn.commit()

async def health_check(request):
    return web.Response(text="Bot is alive!")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

async def main():
    try:
        cursor.execute("SELECT songs FROM events LIMIT 1")
    except sqlite3.OperationalError:
        cursor.execute("DROP TABLE events")
        cursor.execute("""
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                message_id INTEGER,
                description TEXT,
                songs TEXT,
                event_time TEXT
            )
        """)
        conn.commit()

    scheduler.start()
    await start_web_server()
    print("Бот запущен в облачном режиме 24/7 с живым поиском...")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction"])

if __name__ == "__main__":
    asyncio.run(main())


