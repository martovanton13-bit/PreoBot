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
_cache = {"text": "", "ts": 0}

def save_msg(cid: int, mid: int, sender: str, text: str):
    cursor.execute("INSERT INTO chat_logs (chat_id, message_id, sender, text, created_at) VALUES (?, ?, ?, ?, ?)", (cid, mid, sender, text, datetime.now(TIMEZONE).strftime("%d.%m %H:%M")))
    conn.commit()

def get_chat(cid: int, limit: int = 40) -> str:
    cursor.execute("SELECT message_id, sender, text, created_at FROM chat_logs WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (cid, limit))
    rows = cursor.fetchall()
    rows.reverse()
    return "\n".join([f"[ID:{r[0]} | {r[3]}] {r[1]}: {r[2]}" for r in rows])

async def get_band_info() -> str:
    now_ts = datetime.now().timestamp()
    if _cache["text"] and (now_ts - _cache["ts"] < 300):
        return _cache["text"]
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
                async with s.get(url, timeout=5) as r:
                    if r.status == 200:
                        docs.append(f"--- GOOGLE DOC ---\n{(await r.text()).strip()}")
        except Exception:
            pass
    res = (base + ("\n\n" + "\n\n".join(docs) if docs else ""))[:4500]
    _cache["text"] = res
    _cache["ts"] = now_ts
    return res

def search_web(q: str) -> str:
    try:
        with DDGS() as d:
            return "\n".join([f"- {r.get('title')}: {r.get('body')}" for r in d.text(q, max_results=3)]) or ""
    except Exception:
        return ""

async def ask_ai(prompt: str, max_tokens: int = 1200, json_mode: bool = False) -> str:
    models = ("openai/gpt-oss-120b", "llama-3.3-70b-versatile")
    for mdl in models:
        try:
            resp = await ai_client.chat.completions.create(
                model=mdl,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=max_tokens
            )
            txt = resp.choices[0].message.content or ""
            if json_mode:
                s, e = txt.find("{"), txt.rfind("}")
                if s != -1 and e != -1:
                    return txt[s:e+1]
            return txt
        except Exception as e:
            print(f"[MDL {mdl} ERR] {e}")
    return ""


async def cancel_event(message: types.Message, cid: int):
    cursor.execute("SELECT id, description, event_time FROM events WHERE chat_id = ? ORDER BY id DESC LIMIT 1", (cid,))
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

async def analyze_chat(message: types.Message, cid: int, last_mid: int, poll_id: str = None, opts: list = None):
    full_chat = get_chat(cid, 40)
    if not full_chat:
        return
    now = datetime.now(TIMEZONE)
    cursor.execute("SELECT event_time, description FROM events WHERE chat_id = ?", (cid,))
    ex = ", ".join([f"{e[1]} ({e[0]})" for e in cursor.fetchall()]) or "немає"
    p_hint = f"\nОпитування: {[(i, o) for i, o in enumerate(opts)]}. Вкажи yes_options — індекси згоди (напр. [0])." if poll_id and opts else ""
    prompt = f"""Зараз: {now.strftime('%Y-%m-%d %H:%M (%A)')} (рік {now.year}). Вже заплановані: {ex}.
Чат:
{full_chat}
Завдання: Знайди найновішу домовленість про майбутню репетицію/подію із зазначенням часу ТА проханням ставити реакції або опитуванням.{p_hint}
Збери пісні, які обговорювали для цієї репи (інакше 'не вказано').
Поверни ТІЛЬКИ валідний JSON без зайвого тексту:
{{"found": true, "description": "суть українською", "songs": "пісні", "event_time": "YYYY-MM-DD HH:MM", "target_message_id": {last_mid}, "yes_options": [0]}}
Якщо нової події з часом немає, поверни {{"found": false}}."""
    raw = await ask_ai(prompt, max_tokens=1500, json_mode=True)
    print(f"[RAW AI] {raw}")
    if not raw:
        return
    try:
        data = json.loads(raw)
        if data.get("found"):
            ev_dt = TIMEZONE.localize(datetime.strptime(data["event_time"], "%Y-%m-%d %H:%M"))
            rem_dt = ev_dt - timedelta(hours=5)
            if rem_dt > datetime.now(TIMEZONE):
                cursor.execute("INSERT INTO events (chat_id, message_id, poll_id, yes_options, description, songs, event_time) VALUES (?, ?, ?, ?, ?, ?, ?)", (cid, data.get("target_message_id", last_mid), poll_id, json.dumps(data.get("yes_options", [0])), data["description"], data.get("songs", "не вказано"), data["event_time"]))
                ev_id = cursor.lastrowid
                conn.commit()
                scheduler.add_job(send_reminder, "date", run_date=rem_dt, args=[ev_id], id=f"event_{ev_id}")
                await message.reply(f"Записав! Нагадаю про «{data['description']}» о {rem_dt.strftime('%H:%M')} (за 5 год до репи) 🎸")
            else:
                await message.reply(f"Бачу подію на {data['event_time']}, але до неї менше 5 годин, таймер не ставив ⏰")
    except Exception as e:
        print(f"[AI ERR] {e}")

    try:
        data = json.loads(raw)
        if data.get("found"):
            ev_dt = TIMEZONE.localize(datetime.strptime(data["event_time"], "%Y-%m-%d %H:%M"))
            rem_dt = ev_dt - timedelta(hours=5)
            if rem_dt > datetime.now(TIMEZONE):
                cursor.execute("INSERT INTO events (chat_id, message_id, poll_id, yes_options, description, songs, event_time) VALUES (?, ?, ?, ?, ?, ?, ?)", (cid, data.get("target_message_id", last_mid), poll_id, json.dumps(data.get("yes_options", [0])), data["description"], data.get("songs", "не вказано"), data["event_time"]))
                ev_id = cursor.lastrowid
                conn.commit()
                scheduler.add_job(send_reminder, "date", run_date=rem_dt, args=[ev_id], id=f"event_{ev_id}")
                await message.reply(f"Записав! Нагадаю про «{data['description']}» о {rem_dt.strftime('%H:%M')} (за 5 год до репи) 🎸")
            else:
                await message.reply(f"Бачу подію на {data['event_time']}, але до неї менше 5 годин, таймер не ставив ⏰")
    except Exception as e:
        print(f"[AI ERR] {e}")

async def send_reminder(ev_id: int):
    cursor.execute("SELECT chat_id, description, songs, event_time FROM events WHERE id = ?", (ev_id,))
    row = cursor.fetchone()
    if not row:
        return
    cid, desc, songs, ev_time = row
    band = await get_band_info()
    full_chat = get_chat(cid, 50)
    cursor.execute("SELECT user_mention FROM reactions WHERE event_id = ?", (ev_id,))
    mentions = ", ".join([r[0] for r in cursor.fetchall()]) or "друзі (ніхто ще не відмітився)"
    prompt = f"""Ти ввічливий помічник гурту PreoKids. База:\n{band}\nЧат:\n{full_chat}\nНапиши стисле нагадування ВИКЛЮЧНО українською про репу через 5 годин: "{desc}" о {ev_time}. Пісні: "{songs}" (доповни, якщо в чаті дописали ще). Відміть учасників: {mentions}. В кінці чітко підсумуй: які пісні граємо та о котрій репа! Без води."""
    ans = await ask_ai(prompt, max_tokens=400)
    if ans:
        await bot.send_message(chat_id=cid, text=ans)

async def answer_q(message: types.Message, cid: int):
    full_chat = get_chat(cid, 30)
    q = message.text.replace("@Groq", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()
    band = await get_band_info()
    await bot.send_chat_action(chat_id=cid, action="typing")
    need_web = any(w in q.lower() for w in ["погода", "новини", "курс", "акорди", "аккорды", "bpm", "темп", "відео", "кліп", "зараз", "сьогодні"])
    web_data = await asyncio.get_running_loop().run_in_executor(None, search_web, q) if need_web else ""
    prompt = f"""Ти швидкий, розумний ШІ-помічник гурту PreoKids.
База гурту:\n{band}\nЧат:\n{full_chat}\nІнтернет:\n{web_data}
Питання від {message.from_user.first_name}: "{q}".
ПРАВИЛА:
1. Відповідай ВИКЛЮЧНО українською мовою!
2. ПИШИ ДУЖЕ СТИСЛО І КОРОТКО (максимум 2-4 речення, без води та довгих промов!).
3. Якщо питання про наш гурт PreoKids чи чат — спирайся на базу та чат, не вигадуй фактів.
4. Якщо питання про будь-що інше у світі (Ілон Маск, Шевченко, погода, музика) — відповідай чітко, використовуючи свої знання та пошук."""
    ans = await ask_ai(prompt, max_tokens=300)
    await message.reply(ans if ans else "Зараз сервіс трохи перевантажений, спробуй ще раз за хвилину 🙏")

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
    else:cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (row[0], ans.user.id))
    conn.commit()

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def on_msg(message: types.Message):
    save_msg(message.chat.id, message.message_id, message.from_user.first_name or "Учасник", message.text)
    tl = message.text.lower()
    if "@groq" in tl or "@preo_kids_bot" in tl:
        await (cancel_event(message, message.chat.id) if any(w in tl for w in CANCEL_WORDS) else answer_q(message, message.chat.id))
    elif any(w in tl for w in TRIGGERS):
        await analyze_chat(message, message.chat.id, message.message_id)

@dp.message_reaction()
async def on_react(ev: MessageReactionUpdated):
    if not ev.user:
        return
    cursor.execute("SELECT id FROM events WHERE chat_id = ? AND message_id = ?", (ev.chat.id, ev.message_id))
    row = cursor.fetchone()
    if not row:
        return
    mention = f"@{ev.user.username}" if ev.user.username else ev.user.first_name
    if ev.new_reaction:
        cursor.execute("INSERT OR IGNORE INTO reactions (event_id, user_id, user_mention) VALUES (?, ?, ?)", (row[0], ev.user.id, mention))
    else:
        cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (row[0], ev.user.id))
    conn.commit()

async def main():
    try:
        cursor.execute("SELECT poll_id FROM events LIMIT 1")
    except sqlite3.OperationalError:
        cursor.execute("DROP TABLE events")
        cursor.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, message_id INTEGER, poll_id TEXT, yes_options TEXT, description TEXT, songs TEXT, event_time TEXT)")
        conn.commit()
    scheduler.start()
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="Bot is alive!"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 8080))).start()
    print("Бот запущений!")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction", "poll_answer"])

if __name__ == "__main__":
    asyncio.run(main())
