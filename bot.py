import asyncio, json, os, re, sqlite3, hmac, hashlib, struct, time, io
from datetime import datetime, timedelta
import pytz, aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.types import MessageReactionUpdated, PollAnswer, ChatPermissions
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from groq import AsyncGroq
from ddgs import DDGS

TELEGRAM_TOKEN = "9238911886:AAGRjFIvOGuuS1XwgxcnjiKdccu_GO9ZKNI"
GROQ_API_KEY = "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"
TIMEZONE = pytz.timezone("Europe/Kyiv")
SERVICE_SECRET = b"PreoKids_Super_Secret_Key_2026"
ADMIN_IDS = set()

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
_cache, _analyzing = {"text": "", "ts": 0}, set()
_spam_hist, _spam_warn, _spam_lock, _spam_mute = {}, set(), set(), {}

async def check_antispam(m: types.Message) -> bool:
    uid, cid, now_t = m.from_user.id, m.chat.id, time.time()
    key = (cid, uid)
    if now_t < _spam_mute.get(key, 0):
        try:
            await m.delete()
        except Exception:
            pass
        return True
    hist = [(t, mid) for t, mid in _spam_hist.get(key, []) if now_t - t < 60] + [(now_t, m.message_id)]
    _spam_hist[key] = hist
    if len(hist) < 12:
        return False
    if key in _spam_lock:
        try:
            await m.delete()
        except Exception:
            pass
        return True
    _spam_lock.add(key)
    to_del = [mid for _, mid in _spam_hist.get(key, [])]
    _spam_hist[key] = []
    mention = f"@{m.from_user.username}" if m.from_user.username else m.from_user.first_name
    if key not in _spam_warn:
        _spam_warn.add(key)
        await bot.send_message(cid, f"⚠️ {mention}, схоже, що ти розсилаєш спам! Всі спам-повідомлення видалено. Якщо це продовжиться, тебе буде заблоковано в чаті на 1 годину.")
    else:
        _spam_warn.discard(key)
        _spam_mute[key] = now_t + 3600
        try:
            await bot.restrict_chat_member(cid, uid, permissions=ChatPermissions(can_send_messages=False), until_date=datetime.now(TIMEZONE) + timedelta(hours=1))
            await bot.send_message(cid, f"🚫 {mention} заблоковано в чаті на 1 годину за спам, а повідомлення видалено.")
        except Exception:
            await bot.send_message(cid, f"🚫 {mention} мав би отримати бан на 1 годину (але він власник групи, повідомлення видалено) 😅")
    for mid in to_del:
        try:
            await bot.delete_message(cid, mid)
        except Exception:
            pass
    await asyncio.sleep(1.5)
    _spam_lock.discard(key)
    return True

def get_pass(off: int = 0) -> str:
    d = hmac.new(SERVICE_SECRET, struct.pack(">Q", int(time.time() // 30) + off), hashlib.sha256).digest()
    return f"{int.from_bytes(d[:12], 'big') % (10**20):020d}"

def is_srv() -> bool:
    r = cursor.execute("SELECT summary FROM chat_memory WHERE chat_id = -999").fetchone()
    return bool(r and r[0] == "ON")

def save_msg(cid: int, mid: int, s: str, t: str):
    cursor.execute("INSERT INTO chat_logs (chat_id, message_id, sender, text, created_at) VALUES (?, ?, ?, ?, ?)", (cid, mid, s, t, datetime.now(TIMEZONE).strftime("%d.%m %H:%M")))
    conn.commit()

def get_chat(cid: int, lim: int = 30) -> str:
    rows = cursor.execute("SELECT message_id, sender, text, created_at FROM chat_logs WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (cid, lim)).fetchall()
    return "\n".join([f"[ID:{r[0]} | {r[3]}] {r[1]}: {r[2]}" for r in reversed(rows)])

def get_mem(cid: int) -> str:
    r = cursor.execute("SELECT summary FROM chat_memory WHERE chat_id = ?", (cid,)).fetchone()
    return r[0] if r else "Поки що немає дайджесту."

async def get_band(full: bool = False) -> str:
    if not full and _cache["text"] and time.time() - _cache["ts"] < 300:
        return _cache["text"]
    base = next((open(f, encoding="utf-8").read().strip() for f in ("Info.txt", "info.txt") if os.path.exists(f)), "")
    if not base:
        return "Info.txt не знайдено."
    docs = []
    for did in set(re.findall(r"document/d/([a-zA-Z0-9_-]+)", base)):
        try:
            async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as s:
                async with s.get(f"https://google.com{did}/export?format=txt", timeout=15) as r:
                    if r.status == 200:
                        docs.append(f"--- GOOGLE DOC ---\n{(await r.text()).strip()}")
        except Exception as e:
            print(f"[DOC ERR] {e}")
    res = base + ("\n\n" + "\n\n".join(docs) if docs else "")
    if not full:
        _cache["text"], _cache["ts"] = res[:5000], time.time()
    return res[:9500] if full else res[:5000]

async def ask_ai(prompt: str, max_t: int = 1200, j_mode: bool = False) -> str:
    for mdl in ("openai/gpt-oss-120b", "llama-3.3-70b-versatile"):
        try:
            r = await ai_client.chat.completions.create(model=mdl, messages=[{"role": "user", "content": prompt}], temperature=0.3, max_tokens=max_t)
            txt = r.choices[0].message.content or ""
            if j_mode and "{" in txt and "}" in txt:
                return txt[txt.find("{"):txt.rfind("}")+1]
            return txt
        except Exception as e:
            print(f"[MDL {mdl} ERR] {e}")
    return ""

async def daily_digest():
    for (cid,) in cursor.execute("SELECT DISTINCT chat_id FROM chat_logs WHERE chat_id != -999").fetchall():
        c = get_chat(cid, 100)
        if not c:
            continue
        s = await ask_ai(f"Попередня пам'ять:\n{get_mem(cid)}\nОстанні 100 повідомлень:\n{c}\nЗроби стислу вижимку (до 10 пунктів) українською про домовленості, пісні та деталі. Без води!", 600)
        if s:
            cursor.execute("INSERT OR REPLACE INTO chat_memory VALUES (?, ?, ?)", (cid, s.strip(), datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M")))
            conn.commit()

async def analyze_chat(m: types.Message, cid: int, mid: int, pid: str = None, opts: list = None):
    if cid in _analyzing or is_srv():
        return
    _analyzing.add(cid)
    try:
        now = datetime.now(TIMEZONE)
        ex = ", ".join([f"{e[1]} ({e[0]})" for e in cursor.execute("SELECT event_time, description FROM events WHERE chat_id = ?", (cid,)).fetchall()]) or "немає"
        ph = f" Опитування: {[(i, o) for i, o in enumerate(opts)]}, вкажи yes_options." if pid and opts else ""
        raw = await ask_ai(f"Зараз: {now.strftime('%Y-%m-%d %H:%M (%A)')}. Заплановані: {ex}.\nЧат (важливе [ID:{mid}]):\n{get_chat(cid, 15)}\nЧи домовляються в [ID:{mid}] про нову репу із часом?{ph} Збери пісні (або 'не вказано'). Якщо дата вже є — {{\"found\": false}}. ТІЛЬКИ JSON: {{\"found\": true, \"description\": \"суть укр\", \"songs\": \"пісні\", \"event_time\": \"YYYY-MM-DD HH:MM\", \"target_message_id\": {mid}, \"yes_options\": [0]}}", 1200, True)
        if not raw:
            return
        d = json.loads(raw)
        if d.get("found") and not cursor.execute("SELECT id FROM events WHERE chat_id = ? AND event_time = ?", (cid, d["event_time"])).fetchone():
            rem = TIMEZONE.localize(datetime.strptime(d["event_time"], "%Y-%m-%d %H:%M")) - timedelta(hours=5)
            if rem > datetime.now(TIMEZONE):
                cursor.execute("INSERT INTO events (chat_id, message_id, poll_id, yes_options, description, songs, event_time) VALUES (?, ?, ?, ?, ?, ?, ?)", (cid, d.get("target_message_id", mid), pid, json.dumps(d.get("yes_options", [0])), d["description"], d.get("songs", "не вказано"), d["event_time"]))
                eid = cursor.lastrowid
                conn.commit()
                scheduler.add_job(send_rem, "date", run_date=rem, args=[eid], id=f"event_{eid}")
                await m.reply(f"Записав! Нагадаю про «{d['description']}» о {rem.strftime('%H:%M')} (за 5 год до репи) 🎸")
    except Exception as e:
        print(f"[AI ERR] {e}")
    finally:
        _analyzing.discard(cid)

async def send_rem(eid: int):
    r = cursor.execute("SELECT chat_id, description, songs, event_time FROM events WHERE id = ?", (eid,)).fetchone()
    if not r:
        return
    cid, desc, songs, et = r
    mentions = ", ".join([x[0] for x in cursor.execute("SELECT user_mention FROM reactions WHERE event_id = ?", (eid,)).fetchall()]) or "друзі"
    ans = await ask_ai(f"База:\n{await get_band()}\nДайджест:\n{get_mem(cid)}\nЧат:\n{get_chat(cid, 40)}\nНапиши стисле нагадування УКРАЇНСЬКОЮ про репу через 5 год: \"{desc}\" о {et}. Пісні: \"{songs}\". Відміть: {mentions}. В кінці чітко підсумуй пісні та час!", 600)
    if ans:
        await bot.send_message(cid, ans)

@dp.message(F.chat.type == "private", F.text.startswith("/get_pass"))
async def cmd_get_pass(m: types.Message):
    if not ADMIN_IDS:
        ADMIN_IDS.add(m.from_user.id)
    if m.from_user.id not in ADMIN_IDS:
        return
    left = 30 - int(time.time() % 30)
    await m.reply(f"Поточний пароль (діє ще {left} сек):\n/service_mode pass^{get_pass()}")

