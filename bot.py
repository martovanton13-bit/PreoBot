import asyncio
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta
import pytz
import aiohttp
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

async def get_full_band_info() -> str:
    base_info = ""
    for fname in ("Info.txt", "info.txt"):
        if os.path.exists(fname):
            try:
                with open(fname, "r", encoding="utf-8") as f:
                    base_info = f.read().strip()
                break
            except Exception as e:
                print(f"[ПОМИЛКА ЧИТАННЯ {fname}] {e}")

    if not base_info:
        return "Інформація про гурт ще не додана у файл Info.txt."

    doc_ids = re.findall(r"docs\.google\.com/document/d/([a-zA-Z0-9_-]+)", base_info)
    docs_content = []
    if doc_ids:
        async with aiohttp.ClientSession() as session:
            for doc_id in set(doc_ids):
                                export_url = "".join(["https://", "docs.", "google.", "com/document/d/", doc_id, "/export?format=txt"])

                try:
                    async with session.get(export_url, timeout=10) as resp:
                        if resp.status == 200:
                            text = await resp.text()
                            docs_content.append(f"--- ВМІСТ GOOGLE ДОКУМЕНТА ({doc_id}) ---\n{text.strip()}")
                except Exception as e:
                    print(f"[ПОМИЛКА GOOGLE DOC] {e}")

    if docs_content:
        return base_info + "\n\n" + "\n\n".join(docs_content)
    return base_info

def search_web_music_info(query: str) -> str:
    results_text = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=5):
                results_text.append(f"- {r.get('title')}: {r.get('body')}")
    except Exception as e:
        print(f"[ПОМИЛКА ПОШУКУ] {e}")
    return "\n".join(results_text) if results_text else "Нічого не знайдено в пошуку."
async def analyze_chat_with_ai(chat_id: int, last_message_id: int):
    messages = chat_history.get(chat_id, [])
    if not messages:
        return

    now_str = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M (%A)")
    chat_text = "\n".join(messages)
    band_info = await get_full_band_info()

    prompt = f"""
    Поточна дата і час: {now_str}.
    Довідка про наш гурт та список наших пісень:
    ---
    {band_info}
    ---
    Проаналізуй листування з чату музичного гурту (українською або російською мовою):
    ---
    {chat_text}
    ---
    Завдання: Зрозуміти, чи домовилися учасники про конкретну майбутню подію (наприклад, репетицію) із зазначенням часу, І чи просять вони поставити реакції (або відмітитися), щоб зрозуміти, хто прийде.
    Також витягни список пісень/треків, які обговорювали для цієї репетиції (якщо їх згадували).
    Ігноруй жарти, воду та зайвий текст. Опис події формулюй українською мовою.
    
    Поверни відповідь СУВОРО у форматі JSON:
    {{
        "found": true або false,
        "description": "коротка суть події українською мовою (де, о котрій, що робимо)",
        "songs": "список пісень через кому або перенос рядка (якщо пісень не називали, напиши 'не вказано')",
        "event_time": "YYYY-MM-DD HH:MM",
        "target_message_id": число (ID повідомлення з листування, на яке потрібно ставити реакції)
    }}
    Якщо точного часу немає або це просто балаканина без збору реакцій, поверни {{"found": false}}.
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
                print(f"[УСПІХ] Нагадування на {remind_dt}: {description} | Пісні: {songs}")

    except Exception as e:
        print(f"[ПОМИЛКА ШІ] {e}")

async def send_polite_reminder(event_id: int):
    cursor.execute("SELECT chat_id, description, songs, event_time FROM events WHERE id = ?", (event_id,))
    row = cursor.fetchone()
    if not row:
        return

    chat_id, description, songs, event_time = row
    band_info = await get_full_band_info()

    cursor.execute("SELECT user_mention FROM reactions WHERE event_id = ?", (event_id,))
    users = [r[0] for r in cursor.fetchall()]
    mentions_str = ", ".join(users) if users else "друзі (ніхто поки не поставив реакцію)"

    prompt = f"""
    Ти — дуже ввічливий, дружній і турботливий помічник музичного гурту в Telegram.
    База знань про наш гурт та наш репертуар (використовуй ці деталі доречно):
    ---
    {band_info}
    ---
    Напиши нагадування в чат ВИКЛЮЧНО українською мовою про те, що через 5 годин відбудеться подія: "{description}" (початок о {event_time}).
    Обов'язково додай гарний і чіткий список пісень/треків на цю репетицію: "{songs}" (якщо вказано 'не вказано', просто м'яко нагадай не забути ноти/тексти).
    Обов'язково ввічливо звернись і відміть тих, хто підтвердив участь реакцією: {mentions_str}.
    Пиши живим, теплим українським текстом, щоразу вигадуй нове формулювання без сухих шаблонів. Ніколи не використовуй російську мову!
    """

    try:
        response = await ai_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.8
        )
        await bot.send_message(chat_id=chat_id, text=response.choices[0].message.content, parse_mode="Markdown")
    except Exception as e:
        print(f"[ПОМИЛКА ВІДПРАВКИ] {e}")

async def answer_direct_question(message: types.Message, chat_id: int):
    recent_context = "\n".join(chat_history.get(chat_id, [])[-15:])
    clean_question = message.text.replace("@Groq", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()
    band_info = await get_full_band_info()

    try:
        await bot.send_chat_action(chat_id=chat_id, action="typing")

        query_prompt = f"""
        Користувач поставив запитання: "{clean_question}".
        Ось база знань про наш гурт та вміст нашого Google Документа з піснями:
        ---
        {band_info}
        ---
        Якщо відповідь вже є у базі знань гурту / списку пісень АБО це питання про учасників/посилання/листування, поверни слово NONE.
        Якщо питання стосується зовнішньої музики (темп BPM, тональність, акорди пісні, якої немає в документі), склади 1 короткий пошуковий запит для DuckDuckGo.
        Поверни ТІЛЬКИ пошуковий запит або NONE.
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
        Ти — ввічливий, розумний і дружній ШІ-помічник музичного гурту в Telegram.
        База знань про наш колектив та вміст нашого Google Документа (спирайся на них в першу чергу!):
        ---
        {band_info}
        ---
        Останні повідомлення з чату (для контексту):
        ---
        {recent_context}
        ---
        Свіжі дані з пошуку в інтернеті (якщо робився пошук):
        ---
        {web_data}
        ---
        Учасник {message.from_user.first_name} запитав: "{clean_question}".
        Якщо просять посилання на акорди чи слова — надай відповідне посилання з бази знань.
        Відповідай ввічливо, чітко і ВИКЛЮЧНО українською мовою! Ніколи не використовуй російську мову, навіть якщо питання поставлене російською.
        """
        response = await ai_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.5
        )
        await message.reply(response.choices[0].message.content)
    except Exception as e:
        print(f"[ПОМИЛКА ВІДПОВІДІ] {e}")

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def handle_group_message(message: types.Message):
    chat_id = message.chat.id
    if chat_id not in chat_history:
        chat_history[chat_id] = []

    sender = message.from_user.first_name or "Учасник"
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
    print("Бот запущений у хмарному режимі 24/7 з Google Docs...")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction"])

if __name__ == "__main__":
    asyncio.run(main())


