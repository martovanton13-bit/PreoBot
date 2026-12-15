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
cursor.execute("CREATE TABLE IF NOT EXISTS chat_memory (chat_id INTEGER PRIMARY KEY, summary TEXT, updated_at TEXT)")
conn.commit()

TRIGGERS = ["репа", "репу", "репі", "репетиц", "реакц", "собираемся", "збираємось", "збираємося", "сбор", "збір", "встреча", "зустріч", "огонек", "вогник", "плюс", "+"]
CANCEL_WORDS = ["удали", "видали", "отмени", "скасуй", "перенос", "відміни", "не будет", "не буде", "очисти"]
_cache = {"text": "", "ts": 0}
_analyzing_chats = set()

def save_msg(cid: int, mid: int, sender: str, text: str):
    cursor.execute("INSERT INTO chat_logs (chat_id, message_id, sender, text, created_at) VALUES (?, ?, ?, ?, ?)", (cid, mid, sender, text, datetime.now(TIMEZONE).strftime("%d.%m %H:%M")))
    conn.commit()

def get_chat(cid: int, limit: int = 30) -> str:
    cursor.execute("SELECT message_id, sender, text, created_at FROM chat_logs WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (cid, limit))
    rows = cursor.fetchall()
    rows.reverse()
    return "\n".join([f"[ID:{r[0]} | {r[3]}] {r[1]}: {r[2]}" for r in rows])

def get_memory(cid: int) -> str:
    cursor.execute("SELECT summary FROM chat_memory WHERE chat_id = ?", (cid,))
    row = cursor.fetchone()
    return row[0] if row else "Поки що немає збереженого дайджесту."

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
            resp = await ai_client.chat.completions.create(model=mdl, messages=[{"role": "user", "content": prompt}], temperature=0.3, max_tokens=max_tokens)
            txt = resp.choices[0].message.content or ""
            if json_mode:
                s, e = txt.find("{"), txt.rfind("}")
                if s != -1 and e != -1:
                    return txt[s:e+1]
            return txt
        except Exception as e:
            print(f"[MDL {mdl} ERR] {e}")
    return ""

async def daily_digest():
    cursor.execute("SELECT DISTINCT chat_id FROM chat_logs")
    chats = [r[0] for r in cursor.fetchall()]
    for cid in chats:
        last_100 = get_chat(cid, 100)
        if not last_100:
            continue
        old_mem = get_memory(cid)
        prompt = f"""Ти помічник гурту PreoKids. Онови коротку пам'ять про важливі події чату.
Попередня пам'ять:
{old_mem}
Останні 100 повідомлень чату:
{last_100}
Завдання: Зроби стислу вижимку (до 10 пунктів) українською мовою: про що домовились учасники, які пісні обговорювали, хто що приносить, чи були зміни планів чи важливі деталі. Без води!"""
        summary = await ask_ai(prompt, max_tokens=600)
        if summary:
            now_str = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M")
            cursor.execute("INSERT OR REPLACE INTO chat_memory (chat_id, summary, updated_at) VALUES (?, ?, ?)", (cid, summary.strip(), now_str))
            conn.commit()
            print(f"[DIGEST OK] Оновлено пам'ять для чату {cid}")

async def cancel_event(message: types.Message, cid: int):
    cursor.execute("SELECT id FROM events WHERE chat_id = ?", (cid,))
    for (ev_id,) in cursor.fetchall():
        if scheduler.get_job(f"event_{ev_id}"):
            scheduler.remove_job(f"event_{ev_id}")
        cursor.execute("DELETE FROM reactions WHERE event_id = ?", (ev_id,))
    cursor.execute("DELETE FROM events WHERE chat_id = ?", (cid,))
    cursor.execute("DELETE FROM chat_logs WHERE chat_id = ?", (cid,))
    cursor.execute("DELETE FROM chat_memory WHERE chat_id = ?", (cid,))
    conn.commit()
    await message.reply("Готово! Я видалив усі заплановані події, таймери та очистив стару історію для цього чату ✅")

async def analyze_chat(message: types.Message, cid: int, last_mid: int, poll_id: str = None, opts: list = None):
    if cid in _analyzing_chats:
        return
    _analyzing_chats.add(cid)
    try:
        recent_chat = get_chat(cid, 15)
        if not recent_chat:
            return
        now = datetime.now(TIMEZONE)
        cursor.execute("SELECT event_time, description FROM events WHERE chat_id = ?", (cid,))
        ex = ", ".join([f"{e[1]} ({e[0]})" for e in cursor.fetchall()]) or "немає"
        p_hint = f"\nОпитування: {[(i, o) for i, o in enumerate(opts)]}. Вкажи yes_options — індекси згоди (напр. [0])." if poll_id and opts else ""
        prompt = f"""Зараз: {now.strftime('%Y-%m-%d %H:%M (%A)')} (рік {now.year}). Вже заплановані: {ex}.
Останні повідомлення (найважливіше — [ID:{last_mid}]):
{recent_chat}
Завдання: Проаналізуй САМЕ ОСТАННЄ повідомлення [ID:{last_mid}] у контексті останніх реплік. Чи домовляються там про нову репетицію/подію із зазначенням часу?{p_hint}
Збери пісні, які обговорювали для цієї репи (інакше 'не вказано'). Якщо така дата і час вже є у списку запланованих — поверни {{"found": false}}.
Поверни ТІЛЬКИ JSON: {{"found": true, "description": "суть українською", "songs": "пісні", "event_time": "YYYY-MM-DD HH:MM", "target_message_id": {last_mid}, "yes_options": [0]}}"""
        raw = await ask_ai(prompt, max_tokens=1500, json_mode=True)
        if not raw:
            return
        data = json.loads(raw)
        if data.get("found"):
            ev_time_str = data["event_time"]
            cursor.execute("SELECT id FROM events WHERE chat_id = ? AND event_time = ?", (cid, ev_time_str))
            if cursor.fetchone():
                return
            ev_dt = TIMEZONE.localize(datetime.strptime(ev_time_str, "%Y-%m-%d %H:%M"))
            rem_dt = ev_dt - timedelta(hours=5)
            if rem_dt > datetime.now(TIMEZONE):
                cursor.execute("INSERT INTO events (chat_id, message_id, poll_id, yes_options, description, songs, event_time) VALUES (?, ?, ?, ?, ?, ?, ?)", (cid, data.get("target_message_id", last_mid), poll_id, json.dumps(data.get("yes_options", [0])), data["description"], data.get("songs", "не вказано"), ev_time_str))
                ev_id = cursor.lastrowid
                conn.commit()
                scheduler.add_job(send_reminder, "date", run_date=rem_dt, args=[ev_id], id=f"event_{ev_id}")
                await message.reply(f"Записав! Нагадаю про «{data['description']}» о {rem_dt.strftime('%H:%M')} (за 5 год до репи) 🎸")
            else:
                await message.reply(f"Бачу подію на {ev_time_str}, але до неї менше 5 годин, таймер не ставив ⏰")
    except Exception as e:
        print(f"[AI ERR] {e}")
    finally:
        _analyzing_chats.discard(cid)

async def send_reminder(ev_id: int):
    cursor.execute("SELECT chat_id, description, songs, event_time FROM events WHERE id = ?", (ev_id,))
    row = cursor.fetchone()
    if not row:
        return
    cid, desc, songs, ev_time = row
    band = await get_band_info()
    mem = get_memory(cid)
    full_chat = get_chat(cid, 40)
    cursor.execute("SELECT user_mention FROM reactions WHERE event_id = ?", (ev_id,))
    mentions = ", ".join([r[0] for r in cursor.fetchall()]) or "друзі (ніхто ще не відмітився)"
    prompt = f"""Ти ввічливий помічник гурту PreoKids. База:\n{band}\nДайджест чату:\n{mem}\nОстанній чат:\n{full_chat}\nНапиши стисле нагадування ВИКЛЮЧНО українською про репу через 5 годин: "{desc}" о {ev_time}. Пісні: "{songs}" (доповни, якщо в чаті дописали ще). Відміть учасників: {mentions}. В кінці чітко підсумуй: які пісні граємо та о котрій репа! Без води."""
    ans = await ask_ai(prompt, max_tokens=600)
    if ans:
        await bot.send_message(chat_id=cid, text=ans)

async def answer_q(message: types.Message, cid: int):
    full_chat = get_chat(cid, 30)
