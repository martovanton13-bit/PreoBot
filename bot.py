import asyncio, json, os, re, sqlite3
from datetime import datetime, timedelta
import pytz, aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.types import MessageReactionUpdated, PollAnswer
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
cursor.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, message_id INTEGER, poll_id TEXT, yes_options TEXT, description TEXT, songs TEXT, event_time TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS reactions (event_id INTEGER, user_id INTEGER, user_mention TEXT, UNIQUE(event_id, user_id))")
cursor.execute("CREATE TABLE IF NOT EXISTS chat_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, message_id INTEGER, sender TEXT, text TEXT, created_at TEXT)")
conn.commit()

TRIGGERS = ["репа", "репу", "репі", "репетиц", "реакц", "собираемся", "збираємось", "збираємося", "сбор", "збір", "встреча", "зустріч", "огонек", "вогник", "плюс", "+"]
CANCEL_WORDS = ["удали", "видали", "отмени", "скасуй", "перенос", "відміни", "не будет", "не буде"]

def save_msg(chat_id: int, message_id: int, sender: str, text: str):
    cursor.execute("INSERT INTO chat_logs (chat_id, message_id, sender, text, created_at) VALUES (?, ?, ?, ?, ?)", (chat_id, message_id, sender, text, datetime.now(TIMEZONE).strftime("%d.%m %H:%M")))
    conn.commit()

def get_chat(chat_id: int, limit: int = 150) -> str:
    cursor.execute("SELECT message_id, sender, text, created_at FROM chat_logs WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (chat_id, limit))
    rows = cursor.fetchall()
    rows.reverse()
    return "\n".join([f"[ID:{r[0]} | {r[3]}] {r[1]}: {r[2]}" for r in rows])

async def get_band_info() -> str:
    base = ""
    for fn in ("Info.txt", "info.txt"):
        if os.path.exists(fn):
            with open(fn, "r", encoding="utf-8") as f:
                base = f.read().strip()
            break
    if not base:
        return "Файл Info.txt не знайдено."
    docs = []
    for doc_id in set(re.findall(r"document/d/([a-zA-Z0-9_-]+)", base)):
        url = "".join(["https://", "docs.", "google.", "com/document/d/", doc_id, "/export?format=txt"])
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(url, timeout=10) as r:
                    if r.status == 200:
                        docs.append(f"--- GOOGLE DOC ---\n{(await r.text()).strip()}")
        except Exception:
            pass
    return base + ("\n\n" + "\n\n".join(docs) if docs else "")

def search_web(q: str) -> str:
    try:
        with DDGS() as d:
            return "\n".join([f"- {r.get('title')}: {r.get('body')}" for r in d.text(q, max_results=5)]) or "Нічого не знайдено."
    except Exception:
        return "Нічого не знайдено."

async def cancel_event(message: types.Message, chat_id: int):
    cursor.execute("SELECT id, description, event_time FROM events WHERE chat_id = ? ORDER BY id DESC LIMIT 1", (chat_id,))
    row = cursor.fetchone()
    if not row:
        await message.reply("Немає активних запланованих подій 🙌")
        return
    if scheduler.get_job(f"event_{row[0]}"):
        scheduler.remove_job(f"event_{row[0]}")
    cursor.execute("DELETE FROM reactions WHERE event_id = ?", (row[0],))
    cursor.execute("DELETE FROM events WHERE id = ?", (row[0],))
    conn.commit()
    await message.reply(f"Скасував нагадування: «{row[1]}» ({row[2]}) ✅")

async def analyze_chat(message: types.Message, chat_id: int, last_msg_id: int, poll_id: str = None, opts: list = None):
    full_chat = get_chat(chat_id, 150)
    if not full_chat:
        return
    now = datetime.now(TIMEZONE)
    cursor.execute("SELECT event_time, description FROM events WHERE chat_id = ?", (chat_id,))
    ex = ", ".join([f"{e[1]} ({e[0]})" for e in cursor.fetchall()]) or "немає"
    p_hint = f"\nОпитування з варіантами: {[(i, o) for i, o in enumerate(opts)]}. Вкажи yes_options — індекси згоди (напр. [0])." if poll_id and opts else ""
    prompt = f"""Зараз: {now.strftime('%Y-%m-%d %H:%M (%A)')} (рік {now.year}). Вже заплановані: {ex}.\nЧат:\n{full_chat}\nЗнайди нову майбутню репетицію/подію з часом ТА збором реакцій або опитуванням.{p_hint}\nЗбери всі пісні, які обговорювали для цієї репи по всьому чату (інакше 'не вказано'). JSON: {{"found": true/false, "description": "суть українською", "songs": "пісні", "event_time": "YYYY-MM-DD HH:MM", "target_message_id": число, "yes_options": [0]}}"""
    try:
        resp = await ai_client.chat.completions.create(model="openai/gpt-oss-120b", messages=[{"role": "user", "content": prompt}], response_format={"type": "json_object"}, temperature=0.1)
        data = json.loads(resp.choices[0].message.content)
        if data.get("found"):
            ev_dt = TIMEZONE.localize(datetime.strptime(data["event_time"], "%Y-%m-%d %H:%M"))
            rem_dt = ev_dt - timedelta(hours=5)
            if rem_dt > datetime.now(TIMEZONE):
                cursor.execute("INSERT INTO events (chat_id, message_id, poll_id, yes_options, description, songs, event_time) VALUES (?, ?, ?, ?, ?, ?, ?)", (chat_id, data.get("target_message_id", last_msg_id), poll_id, json.dumps(data.get("yes_options", [0])), data["description"], data.get("songs", "не вказано"), data["event_time"]))
                ev_id = cursor.lastrowid
                conn.commit()
                scheduler.add_job(send_reminder, "date", run_date=rem_dt, args=[ev_id], id=f"event_{ev_id}")
                await message.reply(f"Записав! Відстежую учасників і нагадаю про «{data['description']}» о {rem_dt.strftime('%H:%M')} (за 5 год до репи) 🎸")
            else:
                await message.reply(f"Бачу подію на {data['event_time']}, але до неї менше 5 годин, таймер не ставив ⏰")
    except Exception as e:
        print(f"[AI ERR] {e}")

async def send_reminder(ev_id: int):
    cursor.execute("SELECT chat_id, description, songs, event_time FROM events WHERE id = ?", (ev_id,))
    row = cursor.fetchone()
    if not row:
        return
    chat_id, desc, songs, ev_time = row
    band = await get_band_info()
    full_chat = get_chat(chat_id, 150)
    cursor.execute("SELECT user_mention FROM reactions WHERE event_id = ?", (ev_id,))
    mentions = ", ".join([r[0] for r in cursor.fetchall()]) or "друзі (ніхто ще не відмітився)"
    prompt = f"""Ти ввічливий помічник гурту PreoKids. База гурту:\n{band}\nЧат (перевір чи не додали ще пісень на репу):\n{full_chat}\nНапиши нагадування ВИКЛЮЧНО українською мовою про репу через 5 годин: "{desc}" о {ev_time}. Попередні пісні: "{songs}". Відміть учасників: {mentions}. В кінці чітко підсумуй: які саме пісні граємо та о котрій репетиція! Без російської!"""
    try:
        resp = await ai_client.chat.completions.create(model="openai/gpt-oss-120b", messages=[{"role": "user", "content": prompt}], temperature=0.7)
        await bot.send_message(chat_id=chat_id, text=resp.choices[0].message.content)
    except Exception as e:
        print(f"[SEND ERR] {e}")

async def answer_q(message: types.Message, chat_id: int):
    full_chat = get_chat(chat_id, 150)
    q = message.text.replace("@Groq", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()
    band = await get_band_info()
    try:
        await bot.send_chat_action(chat_id=chat_id, action="typing")
        qr = await ai_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": f"Питання користувача: '{q}'.\nЯкщо питання стосується нашого гурту PreoKids, учасників чи нашого чату — поверни NONE.\nЯкщо це загальновідомий факт (наприклад, хто такий Пушкін, Шевченко, теорія музики) — можеш повернути NONE або короткий запит.\nЯкщо потрібні свіжі дані з інтернету (погода, новини, акорди, BPM, відео, ціни, події) — поверни 1 точний пошуковий запит. Поверни ТІЛЬКИ пошуковий запит або NONE."}],
            temperature=0.1
        )
        sq = qr.choices[0].message.content.strip().strip('"')
        web_data = await asyncio.get_running_loop().run_in_executor(None, search_web, sq) if sq and sq != "NONE" else ""
        prompt = f"""Ти — розумний, ерудований та дружній ШІ-помічник музичного гурту PreoKids з доступом до інтернету та всіх світових знань.
База знань про наш гурт PreoKids та наш Google Документ:
---
{band}
---
Історія нашого чату:
---
{full_chat}
---
Свіжі результати пошуку в інтернеті:
---
{web_data}
---
Учасник {message.from_user.first_name} запитав: "{q}".

Правила відповіді:
1. Відповідай ВИКЛЮЧНО українською мовою!
2. Якщо питання про наш гурт PreoKids чи переписку — спирайся на базу знань і чат (не вигадуй неіснуючих учасників чи пісень гурту).
3. Якщо питання про будь-що інше у світі (історія, люди, музика, теорія, технології, погода, новини) — сміливо використовуй усі свої знання та результати пошуку в інтернеті, давай повну та точну відповідь!"""
        resp = await ai_client.chat.completions.create(model="openai/gpt-oss-120b", messages=[{"role": "user", "content": prompt}], temperature=0.5)
        await message.reply(resp.choices[0].message.content)
    except Exception as e:
        print(f"[Q ERR] {e}")


@dp.message(F.chat.type.in_({"group", "supergroup"}), F.poll)
async def on_poll(message: types.Message):
    opts = [o.text for o in message.poll.options]
    save_msg(message.chat.id, message.message_id, message.from_user.first_name or "Учасник", f"[ОПИТУВАННЯ: {message.poll.question} | {', '.join(opts)}]")
    await analyze_chat(message, message.chat.id, message.message_id, message.poll.id, opts)

@dp.poll_answer()
async def on_poll_ans(ans: PollAnswer):
    if not ans.user:
        return
    cursor.execute("SELECT id, yes_options FROM events WHERE poll_id = ?", (ans.poll_id,))
    row = cursor.fetchone()
    if not row:
        return
    mention = f"@{ans.user.username}" if ans.user.username else ans.user.first_name
    if any(o in json.loads(row[1] or "[0]") for o in ans.option_ids):
        cursor.execute("INSERT OR IGNORE INTO reactions (event_id, user_id, user_mention) VALUES (?, ?, ?)", (row[0], ans.user.id, mention))
    else:
        cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (row[0], ans.user.id))
    conn.commit()

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def on_msg(message: types.Message):


