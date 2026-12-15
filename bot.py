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

TELEGRAM_TOKEN = "9238911886:AAGRjFIvOGuuS1XwgxcnjiKdccu_GO9ZKNI"
GROQ_API_KEY = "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"
TIMEZONE = pytz.timezone("Europe/Kyiv")

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()
ai_client = AsyncGroq(api_key=GROQ_API_KEY)
scheduler = AsyncIOScheduler(timezone=TIMEZONE)

conn = sqlite3.connect("events.db")
cursor = conn.cursor()
cursor.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, message_id INTEGER, description TEXT, songs TEXT, event_time TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS reactions (event_id INTEGER, user_id INTEGER, user_mention TEXT, UNIQUE(event_id, user_id))")
conn.commit()

chat_history = {}
TRIGGERS = ["репа", "репу", "репі", "репетиц", "реакц", "собираемся", "збираємось", "збираємося", "сбор", "збір", "встреча", "зустріч", "огонек", "вогник", "плюс", "+"]
CANCEL_WORDS = ["удали", "видали", "отмени", "скасуй", "перенос", "відміни", "не будет", "не буде"]

async def get_full_band_info() -> str:
    base_info = ""
    for fname in ("Info.txt", "info.txt"):
        if os.path.exists(fname):
            with open(fname, "r", encoding="utf-8") as f:
                base_info = f.read().strip()
            break
    if not base_info:
        return "Файл Info.txt не знайдено."
    doc_ids = re.findall(r"document/d/([a-zA-Z0-9_-]+)", base_info)
    docs_content = []
    if doc_ids:
        async with aiohttp.ClientSession() as session:
            for doc_id in set(doc_ids):
                url = "".join(["https://", "docs.", "google.", "com/document/d/", doc_id, "/export?format=txt"])
                try:
                    async with session.get(url, timeout=10) as resp:
                        if resp.status == 200:
                            text = await resp.text()
                            docs_content.append(f"--- СПИСОК ПІСЕНЬ З GOOGLE DOCS ---\n{text.strip()}")
                except Exception as e:
                    print(f"[DOC ERR] {e}")
    return base_info + ("\n\n" + "\n\n".join(docs_content) if docs_content else "")

def search_web(query: str) -> str:
    res = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=5):
                res.append(f"- {r.get('title')}: {r.get('body')}")
    except Exception:
        pass
    return "\n".join(res) if res else "Нічого не знайдено."

async def cancel_latest_event(message: types.Message, chat_id: int):
    cursor.execute("SELECT id, description, event_time FROM events WHERE chat_id = ? ORDER BY id DESC LIMIT 1", (chat_id,))
    row = cursor.fetchone()
    if not row:
        await message.reply("У мене зараз немає активних запланованих подій для цього чату 🙌")
        return
    ev_id, desc, ev_time = row
    job_id = f"event_{ev_id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
    cursor.execute("DELETE FROM reactions WHERE event_id = ?", (ev_id,))
    cursor.execute("DELETE FROM events WHERE id = ?", (ev_id,))
    conn.commit()
    await message.reply(f"Готово! Я скасував нагадування про подію: «{desc}» ({ev_time}) ✅")

async def analyze_chat(chat_id: int, last_msg_id: int):
    msgs = chat_history.get(chat_id, [])
    if not msgs:
        return
    now_dt = datetime.now(TIMEZONE)
    now_str = now_dt.strftime("%Y-%m-%d %H:%M (%A)")
    band_info = await get_full_band_info()
    prompt = f"""Зараз: {now_str} (поточний рік: {now_dt.year}). База гурту:\n{band_info}\nЛистування:\n{chr(10).join(msgs)}\nЗнайди домовленість про майбутню подію з часом І прохання ставити реакції. Витягни список пісень. Обов'язково використовуй поточний рік {now_dt.year} (або наступний, якщо дата вже минула). JSON: {{"found": true/false, "description": "суть українською", "songs": "пісні або 'не вказано'", "event_time": "YYYY-MM-DD HH:MM", "target_message_id": число}}"""
    try:
        resp = await ai_client.chat.completions.create(model="openai/gpt-oss-120b", messages=[{"role": "user", "content": prompt}], response_format={"type": "json_object"}, temperature=0.1)
        data = json.loads(resp.choices[0].message.content)
        print(f"[AI PARSED] {data}")
        if data.get("found"):
            event_dt = TIMEZONE.localize(datetime.strptime(data["event_time"], "%Y-%m-%d %H:%M"))
            remind_dt = event_dt - timedelta(hours=5)
            if remind_dt > datetime.now(TIMEZONE):
                cursor.execute("INSERT INTO events (chat_id, message_id, description, songs, event_time) VALUES (?, ?, ?, ?, ?)", (chat_id, data.get("target_message_id", last_msg_id), data["description"], data.get("songs", "не вказано"), data["event_time"]))
                ev_id = cursor.lastrowid
                conn.commit()
                scheduler.add_job(send_reminder, "date", run_date=remind_dt, args=[ev_id], id=f"event_{ev_id}")
                chat_history[chat_id] = []
                print(f"[SCHEDULED] Нагадування на {remind_dt}")
    except Exception as e:
        print(f"[AI ERR] {e}")

async def send_reminder(event_id: int):
    cursor.execute("SELECT chat_id, description, songs, event_time FROM events WHERE id = ?", (event_id,))
    row = cursor.fetchone()
    if not row:
        return
    chat_id, desc, songs, ev_time = row
    band_info = await get_full_band_info()
    cursor.execute("SELECT user_mention FROM reactions WHERE event_id = ?", (event_id,))
    users = [r[0] for r in cursor.fetchall()]
    mentions = ", ".join(users) if users else "друзі (ніхто ще не відмітився)"
    prompt = f"""Ти ввічливий помічник музичного гурту PreoKids. База знань гурту:\n{band_info}\nНапиши нагадування ВИКЛЮЧНО українською мовою про подію через 5 годин: "{desc}" о {ev_time}. Додай список пісень: "{songs}". Ввічливо відміть учасників: {mentions}. Ніколи не використовуй російську!"""
    try:
        resp = await ai_client.chat.completions.create(model="openai/gpt-oss-120b", messages=[{"role": "user", "content": prompt}], temperature=0.8)
        await bot.send_message(chat_id=chat_id, text=resp.choices[0].message.content, parse_mode="Markdown")
    except Exception as e:
        print(f"[SEND ERR] {e}")

async def answer_question(message: types.Message, chat_id: int):
    ctx = "\n".join(chat_history.get(chat_id, [])[-15:])
    q = message.text.replace("@Groq", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()
    band_info = await get_full_band_info()
    try:
        await bot.send_chat_action(chat_id=chat_id, action="typing")
        q_resp = await ai_client.chat.completions.create(model="openai/gpt-oss-120b", messages=[{"role": "user", "content": f"База гурту:\n{band_info}\nПитання: '{q}'. Якщо відповідь є в базі гурту/документі або це про чат — поверни NONE. Якщо треба знайти BPM/акорди зовнішньої пісні в інтернеті — поверни 1 пошуковий запит. Тільки запит або NONE."}], temperature=0.1)
        sq = q_resp.choices[0].message.content.strip().strip('"')
        web_data = ""
        if sq and sq != "NONE":
            loop = asyncio.get_running_loop()
            web_data = await loop.run_in_executor(None, search_web, sq)
        prompt = f"""Ти ввічливий ШІ-помічник гурту PreoKids. База знань гурту та Google Документа:\n---\n{band_info}\n---\nЧат:\n{ctx}\nПошук в інтернеті:\n{web_data}\nПитання від {message.from_user.first_name}: "{q}".\nСУВОРЕ ПРАВИЛО: Відповідай ВИКЛЮЧНО українською мовою! Спирайся ТІЛЬКИ на базу знань вище. Ніколи не вигадуй пісні, факти чи імена, якщо їх немає в тексті вище!"""
        resp = await ai_client.chat.completions.create(model="openai/gpt-oss-120b", messages=[{"role": "user", "content": prompt}], temperature=0.3)
        await message.reply(resp.choices[0].message.content)
    except Exception as e:
        print(f"[Q ERR] {e}")

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def on_msg(message: types.Message):
    cid = message.chat.id
    chat_history.setdefault(cid, []).append(f"[ID:{message.message_id}] {message.from_user.first_name}: {message.text}")
    if len(chat_history[cid]) > 30:
        chat_history[cid].pop(0)
    tl = message.text.lower()
    if "@groq" in tl or "@preo_kids_bot" in tl:
        if any(cw in tl for cw in CANCEL_WORDS):
            await cancel_latest_event(message, cid)
        else:
            await answer_question(message, cid)
    elif any(w in tl for w in TRIGGERS):
        await analyze_chat(cid, message.message_id)

@dp.message_reaction()
async def on_react(event: MessageReactionUpdated):
    if not event.user:
        return
    cursor.execute("SELECT id FROM events WHERE chat_id = ? AND message_id = ?", (event.chat.id, event.message_id))
    row = cursor.fetchone()
    if not row:
        return
    mention = f"@{event.user.username}" if event.user.username else f"[{event.user.first_name}](tg://user?id={event.user.id})"
    if event.new_reaction:
        cursor.execute("INSERT OR IGNORE INTO reactions (event_id, user_id, user_mention) VALUES (?, ?, ?)", (row[0], event.user.id, mention))
    else:
        cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (row[0], event.user.id))
    conn.commit()

async def health(request):
    return web.Response(text="Bot is alive!")

async def main():
    scheduler.start()
    app = web.Application()
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 8080))).start()
    print("Бот запущений!")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction"])

if __name__ == "__main__":
    asyncio.run(main())

