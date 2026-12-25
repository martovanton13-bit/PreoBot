import asyncio, json, os, re, sqlite3, hmac, hashlib, struct, time
from zoneinfo import ZoneInfo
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
POLLINATIONS_API_KEY = "sk_T8o2XgTW1yKahN6vCGlXf7zlytnzb4Dd"
TIMEZONE = pytz.timezone("Europe/Kyiv")
SERVICE_SECRET = b"PreoKids_Super_Secret_Key_2026"
ADMIN_IDS = set()
MAIN_CHAT_ID = None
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
            await bot.send_message(cid, f"🚫 {mention} заблоковано в чаті на 1 годину за спам, а повідомлення видалено.")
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
        except Exception:
            pass
    res = base + ("\n\n" + "\n\n".join(docs) if docs else "")
    if not full:
        _cache["text"], _cache["ts"] = res[:5000], time.time()
    return res[:9500] if full else res[:5000]
async def ask_ai(prompt: str, max_t: int = 1200, j_mode: bool = False) -> str:
    if POLLINATIONS_API_KEY and "sk_" in POLLINATIONS_API_KEY:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post("https://" + "gen.pollinations.ai/v1/chat/completions", headers={"Authorization": f"Bearer {POLLINATIONS_API_KEY}", "Content-Type": "application/json"}, json={"model": "openai", "messages": [{"role": "user", "content": prompt}]}, timeout=25) as r:
                    if r.status == 200:
                        data = await r.json()
                        txt = data["choices"][0]["message"]["content"] or ""
                        if txt:
                            return txt[txt.find("{"):txt.rfind("}")+1] if j_mode and "{" in txt and "}" in txt else txt
                    print(f"[POLLINATIONS STATUS] {r.status} {await r.text()}")
        except Exception as e:
            print(f"[POLLINATIONS ERR] {e}")
    for mdl in ("llama-3.1-8b-instant", "qwen/qwen3-32b", "openai/gpt-oss-120b"):
        try:
            r = await ai_client.chat.completions.create(model=mdl, messages=[{"role": "user", "content": prompt}], temperature=0.3, max_tokens=max_t)
            txt = r.choices[0].message.content or ""
            if txt:
                return txt[txt.find("{"):txt.rfind("}")+1] if j_mode and "{" in txt and "}" in txt else txt
        except Exception as e:
            print(f"[GROQ {mdl} ERR] {e}")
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

@dp.message(F.chat.type == "private", F.text.startswith("/watch_pass"))
async def cmd_watch_pass(m: types.Message):
    if not ADMIN_IDS:
        ADMIN_IDS.add(m.from_user.id)
    if m.from_user.id not in ADMIN_IDS:
        return
    uid = m.from_user.id
    async def tick():
        try:
            await bot.send_message(uid, f"Новий пароль (на 30 сек):\n/service_mode pass^{get_pass()}")
        except Exception:
            pass
    await tick()
    scheduler.add_job(tick, "interval", seconds=30, id=f"pw_{uid}", replace_existing=True)

@dp.message(F.chat.type == "private", F.text.startswith("/stop_pass"))
async def cmd_stop_pass(m: types.Message):
    job = scheduler.get_job(f"pw_{m.from_user.id}")
    if job:
        job.remove()
    await m.reply("Автонадсилання паролів зупинено ✅")

@dp.message(F.text.regexp(r"^/service[_ ]mode\s+pass\^(\d{20})$"))
async def srv_toggle(m: types.Message):
    entered = re.match(r"^/service[_ ]mode\s+pass\^(\d{20})$", m.text.strip()).group(1)
    if entered in (get_pass(0), get_pass(-1)):
        st = not is_srv()
        cursor.execute("INSERT OR REPLACE INTO chat_memory VALUES (-999, ?, '')", ("ON" if st else "OFF",))
        conn.commit()
        ADMIN_IDS.add(m.from_user.id)
        await m.reply("Сервісний режим УВІМКНЕНО 🛠" if st else "Сервісний режим ВИМКНЕНО ✅")

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.poll)
async def on_poll(m: types.Message):
    if is_srv():
        return
    opts = [o.text for o in m.poll.options]
    save_msg(m.chat.id, m.message_id, m.from_user.first_name or "Учасник", f"[ОПИТУВАННЯ: {m.poll.question} | {', '.join(opts)}]")
    await analyze_chat(m, m.chat.id, m.message_id, m.poll.id, opts)

@dp.poll_answer()
async def on_poll_ans(a: PollAnswer):
    if not a.user:
        return
    r = cursor.execute("SELECT id, yes_options FROM events WHERE poll_id = ?", (a.poll_id,)).fetchone()
    if not r:
        return
    mention = f"@{a.user.username}" if a.user.username else a.user.first_name
    if any(o in json.loads(r[1] or "[0]") for o in a.option_ids):
        cursor.execute("INSERT OR IGNORE INTO reactions VALUES (?, ?, ?)", (r[0], a.user.id, mention))
    else:
        cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (r[0], a.user.id))
    conn.commit()
ANNOUNCE_REACTIONS = {}

@dp.message(lambda m: m.text and m.text.lower().startswith("/an"))
async def cmd_announce_repa(m: types.Message):
    raw_text = m.text[3:].strip()
    if not raw_text:
        return await m.reply("Вкажи день і час, наприклад: `/an субота 18:00`", parse_mode="Markdown")

    try:
        await m.delete()
    except Exception:
        pass

    try:
        tz = ZoneInfo("Europe/Kyiv")
        now = datetime.now(tz)

        time_match = re.search(r"(\d{1,2})[:.](\d{2})", raw_text)
        if not time_match:
            return await bot.send_message(m.chat.id, f"Не побачив час у «{raw_text}». Напиши, наприклад: `/an субота 18:00`", parse_mode="Markdown")

        hour, minute = int(time_match.group(1)), int(time_match.group(2))
        tl_arg = raw_text.lower()

        days_map = {
            "понеділок": 0, "пн": 0,
            "вівторок": 1, "вт": 1,
            "середа": 2, "середу": 2, "ср": 2,
            "четвер": 3, "чт": 3,
            "п'ятниця": 4, "пятница": 4, "п'ятницю": 4, "пт": 4,
            "субота": 5, "суботу": 5, "сб": 5,
            "неділя": 6, "неділю": 6, "нд": 6
        }

        target_date = now.date()
        if "завтра" in tl_arg:
            target_date = now.date() + timedelta(days=1)
        elif "післязавтра" in tl_arg:
            target_date = now.date() + timedelta(days=2)
        elif "сьогодні" in tl_arg or "сегодня" in tl_arg:
            target_date = now.date()
        else:
            for d_name, d_num in days_map.items():
                if d_name in tl_arg:
                    days_ahead = (d_num - now.weekday()) % 7
                    if days_ahead == 0 and (hour, minute) <= (now.hour, now.minute):
                        days_ahead = 7
                    target_date = now.date() + timedelta(days=days_ahead)
                    break

        repa_dt = datetime(target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=tz)
        remind_dt = repa_dt - timedelta(hours=5)
        pretty_time = repa_dt.strftime("%d.%m о %H:%M")

        ann_msg = await bot.send_message(
            m.chat.id,
            f"🎸 **Запланована репетиція ({raw_text} / {pretty_time})!**\n\nХто зможе бути — **ставте реакцію** на це повідомлення 👇",
            parse_mode="Markdown"
        )

        # Создаем список отметившихся для этого объявления
        ANNOUNCE_REACTIONS[ann_msg.message_id] = {}

        async def send_5h_reminder():
            users_dict = ANNOUNCE_REACTIONS.get(ann_msg.message_id, {})
            if users_dict:
                mentions = ", ".join(users_dict.values())
                who_block = f"\n\n👥 **Відмітились:** {mentions}\nОчікуємо вас на репетиції! 🔥"
            else:
                who_block = "\n\nПоки ніхто не поставив реакцію — відпишіться в чаті, хто буде! 👀"

            await bot.send_message(
                m.chat.id,
                f"⏰ **Нагадування про репетицію!**\n"
                f"Вже за **5 годин** (о **{repa_dt.strftime('%H:%M')}**) збираємось на репу! 🎶\n"
                f"Не забудьте інструменти, кабелі та гарний настрій — не запізнюйтесь!{who_block}",
                parse_mode="Markdown"
            )

        if remind_dt > now:
            scheduler.add_job(send_5h_reminder, "date", run_date=remind_dt, id=f"repa_5h_{ann_msg.message_id}", replace_existing=True)

    except Exception as e:
        await bot.send_message(m.chat.id, f"Помилка при створенні нагадування: `{e}`", parse_mode="Markdown")
@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def on_msg(m: types.Message):
    if not m.from_user or m.from_user.is_bot or await check_antispam(m):
        return
    tl = m.text.lower()
    if is_srv():
        if "@groq" in tl or "@preo_kids_bot" in tl:
            await m.reply("Я знаходжусь в сервісному режимі і не можу відповісти на ваше запитання, спробуйте пізніше 🛠")
        return
    save_msg(m.chat.id, m.message_id, m.from_user.first_name or "Учасник", m.text)
    if "@groq" in tl or "@preo_kids_bot" in tl:
        await bot.send_chat_action(m.chat.id, "typing")
        if any(w in tl for w in CANCEL_WORDS):
            for (eid,) in cursor.execute("SELECT id FROM events WHERE chat_id = ?", (m.chat.id,)).fetchall():
                if scheduler.get_job(f"event_{eid}"):
                    scheduler.remove_job(f"event_{eid}")
                cursor.execute("DELETE FROM reactions WHERE event_id = ?", (eid,))
            cursor.execute("DELETE FROM events WHERE chat_id = ?", (m.chat.id,))
            cursor.execute("DELETE FROM chat_logs WHERE chat_id = ?", (m.chat.id,))
            cursor.execute("DELETE FROM chat_memory WHERE chat_id = ?", (m.chat.id,))

            conn.commit()
            await m.reply("Готово! Видалив усі події, таймери та очистив історію 🗑")
        elif "дайджест" in tl or "запам'ятай" in tl:
            target_cid = MAIN_CHAT_ID or m.chat.id
            await daily_digest()
            await m.reply(f"Оновив пам'ять:\n\n{get_mem(target_cid)}")
        elif any(w in tl for w in ["сет-лист", "сетлист", "сетліст", "сет-ліст", "сет лист", "сет ліст", "порядок пісень", "порядок песен", "3 пісні", "три пісні"]):
            band_txt = await get_band(True)
            ans = await ask_ai(f"Ось база та список пісень гурту Preokids:\n---\n{band_txt}\n---\nЗапит: \"{m.text}\"\nСклади порядок із РІВНО 3 ПІСЕНЬ (не більше 3!) ВИКЛЮЧНО з нашого списку пісень вище українською мовою. Додай короткий коментар по енергетиці/переходах.", 800)
            await m.reply(ans or "Спробуй ще раз 🙏")
        else:
            target_cid = MAIN_CHAT_ID or m.chat.id
            q = m.text.replace("@groo", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()
            web_d = await asyncio.get_running_loop().run_in_executor(None, lambda: "\n".join([f"- {r.get('title')}: {r.get('body')}" for r in DDGS().text(q, max_results=3)])) if any(w in q.lower() for w in ["новини", "погода", "курс", "хто такий", "що таке", "знайди", "загугли", "коли вийде"]) else ""
            ans = await ask_ai(f"База:\n{await get_band()}\nДайджест:\n{get_mem(target_cid)}\nЧат:\n{get_chat(target_cid, 30)}\nІнтернет:\n{web_d}\nПитання від {m.from_user.first_name}: \"{q}\"\nВідповідай ВИКЛЮЧНО українською мовою, лаконічно і по суті, як учасник гурту.", 800)
            await m.reply(ans or "Сервіс перевантажений, спробуй за хвилинку 🙏")
    elif any(w in tl for w in TRIGGERS):
        await analyze_chat(m, m.chat.id, m.message_id)
@dp.message_reaction()
async def on_react(ev: MessageReactionUpdated):
    if ev.message_id in ANNOUNCE_REACTIONS:
        uid = ev.user.id if ev.user else (ev.actor_chat.id if ev.actor_chat else 0)
        tag = (f"@{ev.user.username}" if ev.user.username else ev.user.first_name) if ev.user else (ev.actor_chat.title if ev.actor_chat else "Учасник")
        if ev.new_reaction:
            ANNOUNCE_REACTIONS[ev.message_id][uid] = tag
        else:
            ANNOUNCE_REACTIONS[ev.message_id].pop(uid, None)
        return

    if not ev.user:
        return
    r = cursor.execute("SELECT id FROM events WHERE chat_id = ? AND message_id = ?", (ev.chat.id, ev.message_id)).fetchone()
    if not r:
        return
    mention = f"@{ev.user.username}" if ev.user.username else ev.user.first_name
    if ev.new_reaction:
        cursor.execute("INSERT OR IGNORE INTO reactions VALUES (?, ?, ?)", (r[0], ev.user.id, mention))
    else:
        cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (r[0], ev.user.id))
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
    print("Бот запущений!")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction", "callback_query", "poll_answer"])


if __name__ == "__main__":
    asyncio.run(main())

