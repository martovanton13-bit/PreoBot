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
_cache = {"text": "", "ts": 0}
_analyzing_chats = set()
_spam_tracker = {}
_spam_warned = set()
_spam_lock = set()
_spam_muted_until = {}

async def check_antispam(message: types.Message) -> bool:
    uid = message.from_user.id
    cid = message.chat.id
    if uid in ADMIN_IDS:
        return False
    now_t = time.time()
    key = (cid, uid)
    if now_t < _spam_muted_until.get(key, 0):
        try:
            await message.delete()
        except Exception:
            pass
        return True
    history = [(t, mid) for t, mid in _spam_tracker.get(key, []) if now_t - t < 60]
    history.append((now_t, message.message_id))
    _spam_tracker[key] = history
    if len(history) >= 12:
        if key in _spam_lock:
            try:
                await message.delete()
            except Exception:
                pass
            return True
        _spam_lock.add(key)
        try:
            member = await bot.get_chat_member(cid, uid)
            if member.status in ("administrator", "creator"):
                _spam_tracker[key] = []
                return False
        except Exception:
            pass
        to_delete = [mid for _, mid in _spam_tracker.get(key, [])]
        _spam_tracker[key] = []
        mention = f"@{message.from_user.username}" if message.from_user.username else message.from_user.first_name
        if key not in _spam_warned:
            _spam_warned.add(key)
            await bot.send_message(cid, f"⚠️ {mention}, схоже, що ти розсилаєш спам! Всі спам-повідомлення видалено. Якщо це продовжиться, тебе буде заблоковано в чаті на 1 годину.")
        else:
            _spam_warned.discard(key)
            _spam_muted_until[key] = now_t + 3600
            try:
                until_dt = datetime.now(TIMEZONE) + timedelta(hours=1)
                await bot.restrict_chat_member(cid, uid, permissions=ChatPermissions(can_send_messages=False), until_date=until_dt)
                await bot.send_message(cid, f"🚫 {mention} заблоковано в чаті на 1 годину за спам, а повідомлення видалено.")
            except Exception as e:
                print(f"[MUTE ERR] {e}")
        for mid in to_delete:
            try:
                await bot.delete_message(cid, mid)
            except Exception:
                pass
        await asyncio.sleep(1.5)
        _spam_lock.discard(key)
        return True
    return False

def get_dynamic_pass(offset: int = 0) -> str:
    counter = int(time.time() // 30) + offset
    digest = hmac.new(SERVICE_SECRET, struct.pack(">Q", counter), hashlib.sha256).digest()
    num = int.from_bytes(digest[:12], "big") % (10**20)
    return f"{num:020d}"

def is_service_mode() -> bool:
    cursor.execute("SELECT summary FROM chat_memory WHERE chat_id = -999")
    row = cursor.fetchone()
    return row is not None and row[0] == "ON"

def set_service_mode(state: bool):
    cursor.execute("INSERT OR REPLACE INTO chat_memory (chat_id, summary, updated_at) VALUES (-999, ?, '')", ("ON" if state else "OFF",))
    conn.commit()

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
    cursor.execute("SELECT DISTINCT chat_id FROM chat_logs WHERE chat_id != -999")
    for (cid,) in cursor.fetchall():
        last_100 = get_chat(cid, 100)
        if not last_100:
            continue
        old_mem = get_memory(cid)
        prompt = f"Ти помічник гурту PreoKids. Попередня пам'ять:\n{old_mem}\nОстанні 100 повідомлень:\n{last_100}\nЗроби стислу вижимку (до 10 пунктів) українською мовою: про що домовились, які пісні обговорювали, хто що приносить. Без води!"
        summary = await ask_ai(prompt, max_tokens=600)
        if summary:
            cursor.execute("INSERT OR REPLACE INTO chat_memory (chat_id, summary, updated_at) VALUES (?, ?, ?)", (cid, summary.strip(), datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M")))
            conn.commit()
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
    if cid in _analyzing_chats or is_service_mode():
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
        prompt = f"Зараз: {now.strftime('%Y-%m-%d %H:%M (%A)')} (рік {now.year}). Вже заплановані: {ex}.\nОстанні повідомлення (найважливіше — [ID:{last_mid}]):\n{recent_chat}\nЗавдання: Проаналізуй САМЕ ОСТАННЄ повідомлення [ID:{last_mid}] у контексті останніх реплік. Чи домовляються там про нову репетицію/подію із зазначенням часу?{p_hint}\nЗбери пісні, які обговорювали для цієї репи (інакше 'не вказано'). Якщо така дата і час вже є у списку запланованих — поверни {{\"found\": false}}.\nПоверни ТІЛЬКИ JSON: {{\"found\": true, \"description\": \"суть українською\", \"songs\": \"пісні\", \"event_time\": \"YYYY-MM-DD HH:MM\", \"target_message_id\": {last_mid}, \"yes_options\": [0]}}"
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
    prompt = f"Ти ввічливий помічник гурту PreoKids. База:\n{band}\nДайджест:\n{mem}\nЧат:\n{full_chat}\nНапиши стисле нагадування ВИКЛЮЧНО українською про репу через 5 годин: \"{desc}\" о {ev_time}. Пісні: \"{songs}\". Відміть учасників: {mentions}. В кінці чітко підсумуй: які пісні граємо та о котрій репа! Без води."
    ans = await ask_ai(prompt, max_tokens=600)
    if ans:
        await bot.send_message(chat_id=cid, text=ans)

async def generate_setlist(message: types.Message, cid: int, user_req: str):
    await bot.send_chat_action(chat_id=cid, action="typing")
    full_band = ""
    for fn in ("Info.txt", "info.txt"):
        if os.path.exists(fn):
            with open(fn, "r", encoding="utf-8") as f:
                full_band = f.read().strip()
            break
    for doc_id in set(re.findall(r"document/d/([a-zA-Z0-9_-]+)", full_band)):
        url = "".join(["https://", "docs.", "google.", "com/document/d/", doc_id, "/export?format=txt"])
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(url, timeout=6) as r:
                    if r.status == 200:
                        full_band += f"\n\n--- ПОВНИЙ СПИСОК ПІСЕНЬ ---\n{(await r.text()).strip()}"
        except Exception:
            pass
    recent = get_chat(cid, 25)
    prompt = f"Ти професійний музичний продюсер гурту PreoKids.\nБаза та ПОВНИЙ список наших пісень:\n{full_band[:9000]}\nОстанній чат:\n{recent}\nЗапит від {message.from_user.first_name}: \"{user_req}\".\nЗавдання: Склади порядок із РІВНО 3 ПІСЕНЬ (ні в якому разі не більше і не менше 3!) ВИКЛЮЧНО з нашого реального списку пісень вище, українською мовою. Розстав їх: 1 — старт/розігрів, 2 — розвиток/контраст, 3 — яскравий фінал. Біля кожної напиши 1 коротке речення чому саме вона. Не вигадуй пісень!"
    ans = await ask_ai(prompt, max_tokens=600)
    await message.reply(ans if ans else "Не вдалося скласти сет-лист, спробуй ще раз за секунду 🙏")

async def answer_q(message: types.Message, cid: int):
    full_chat = get_chat(cid, 30)
    mem = get_memory(cid)
    q = message.text.replace("@Groq", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()
    band = await get_band_info()
    await bot.send_chat_action(chat_id=cid, action="typing")
    need_web = any(w in q.lower() for w in ["погода", "новини", "курс", "акорди", "аккорды", "bpm", "темп", "відео", "кліп", "зараз", "сьогодні"])
    web_data = await asyncio.get_running_loop().run_in_executor(None, search_web, q) if need_web else ""
    prompt = f"Ти швидкий, розумний ШІ-помічник гурту PreoKids.\nБаза:\n{band}\nДайджест:\n{mem}\nЧат:\n{full_chat}\nІнтернет:\n{web_data}\nПитання від {message.from_user.first_name}: \"{q}\".\nПРАВИЛА: 1) Відповідай ВИКЛЮЧНО українською мовою! 2) ПИШИ ДУЖЕ СТИСЛО І КОРОТКО (максимум 2-4 речення, без води!). 3) Якщо про гурт PreoKids чи чат — спирайся на базу, дайджест і чат, не вигадуй фактів. 4) Якщо про будь-що інше у світі — відповідай чітко, використовуючи свої знання та пошук."
    ans = await ask_ai(prompt, max_tokens=400)
    await message.reply(ans if ans else "Зараз сервіс трохи перевантажений, спробуй ще раз за хвилину 🙏")

@dp.message(F.chat.type == "private", F.text.startswith("/get_pass"))
async def cmd_get_pass(message: types.Message):
    if not ADMIN_IDS:
        ADMIN_IDS.add(message.from_user.id)
    if message.from_user.id not in ADMIN_IDS:
        return
    left = 30 - int(time.time() % 30)
    await message.reply(f"Поточний пароль (діє ще {left} сек):\n/service_mode pass^{get_dynamic_pass()}")

@dp.message(F.chat.type == "private", F.text.startswith("/watch_pass"))
async def cmd_watch_pass(message: types.Message):
    if not ADMIN_IDS:
        ADMIN_IDS.add(message.from_user.id)
    if message.from_user.id not in ADMIN_IDS:
        return
    uid = message.from_user.id
    async def send_tick():
        try:
            await bot.send_message(uid, f"Новий пароль (на 30 сек):\n/service_mode pass^{get_dynamic_pass()}")
        except Exception:
            pass
    await send_tick()
    scheduler.add_job(send_tick, "interval", seconds=30, id=f"pass_watch_{uid}", replace_existing=True)

@dp.message(F.chat.type == "private", F.text.startswith("/stop_pass"))
async def cmd_stop_pass(message: types.Message):
    job = scheduler.get_job(f"pass_watch_{message.from_user.id}")
    if job:
        job.remove()
        await message.reply("Автонадсилання паролів зупинено ✅")

@dp.message(F.text.regexp(r"^/service[_ ]mode\s+pass\^(\d{20})$"))
async def cmd_service_mode(message: types.Message):
    m = re.match(r"^/service[_ ]mode\s+pass\^(\d{20})$", message.text.strip())
    if not m:
        return
    entered = m.group(1)
    if entered in (get_dynamic_pass(0), get_dynamic_pass(-1)):
        new_state = not is_service_mode()
        set_service_mode(new_state)
        ADMIN_IDS.add(message.from_user.id)
        await message.reply("Сервісний режим УВІМКНЕНО 🛠" if new_state else "Сервісний режим ВИМКНЕНО ✅")

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.poll)
async def on_poll(message: types.Message):
    if is_service_mode():
        return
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

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.voice)
async def on_voice(message: types.Message):
    if not message.from_user or message.from_user.is_bot:
        return
    if await check_antispam(message):
        return
    if is_service_mode():
        return
    try:
        file_info = await bot.get_file(message.voice.file_id)
        buf = io.BytesIO()
        await bot.download_file(file_info.file_path, destination=buf)
        buf.seek(0)
        buf.name = "voice.ogg"
        tr = await ai_client.audio.transcriptions.create(file=buf, model="whisper-large-v3-turbo", response_format="text")
        text = (tr if isinstance(tr, str) else getattr(tr, "text", "")).strip()
        if text:
            sender = message.from_user.first_name or "Учасник"
            save_msg(message.chat.id, message.message_id, sender, f"[Голосове]: {text}")
            await message.reply(f"🎙 Розшифровка: {text}")
            if any(w in text.lower() for w in TRIGGERS):
                await analyze_chat(message, message.chat.id, message.message_id)
    except Exception as e:
        print(f"[VOICE ERR] {e}")

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def on_msg(message: types.Message):
    if not message.from_user or message.from_user.is_bot:
        return
    if await check_antispam(message):
        return
    if is_service_mode():
        tl = message.text.lower()
        if "@groq" in tl or "@preo_kids_bot" in tl:
            await message.reply("Я знаходжусь в сервісному режимі і не можу відповісти на ваше запитання, спробуйте пізніше 🛠")
        return
    save_msg(message.chat.id, message.message_id, message.from_user.first_name or "Учасник", message.text)
    tl = message.text.lower()
    if "@groq" in tl or "@preo_kids_bot" in tl:
        if any(w in tl for w in CANCEL_WORDS):
            await cancel_event(message, message.chat.id)
        elif "дайджест" in tl or "запам'ятай" in tl:
            await daily_digest()
            await message.reply(f"Оновив пам'ять за останні 100 повідомлень:\n\n{get_memory(message.chat.id)}")
        elif any(w in tl for w in ["сет-лист", "сетлист", "сет лист", "порядок пісень", "порядок песен", "3 пісні", "три пісні"]):
            await generate_setlist(message, message.chat.id, message.text)
        else:
            await answer_q(message, message.chat.id)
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
    scheduler.add_job(daily_digest, "cron", hour=23, minute=0, id="daily_digest_job", replace_existing=True)
    scheduler.start()
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="Bot is alive!"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 8080))).start()
    print("Бот запущений з усіма функціями!")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction", "poll_answer"])

if __name__ == "__main__":
    asyncio.run(main())
