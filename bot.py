async def answer_q(message: types.Message, cid: int):
    full_chat = get_chat(cid, 30)
    mem = get_memory(cid)
    q = message.text.replace("@Groq", "").replace("@groq", "").replace("@Preo_kids_bot", "").strip()
    band = await get_band_info()
    await bot.send_chat_action(chat_id=cid, action="typing")
    need_web = any(w in q.lower() for w in ["погода", "новини", "курс", "акорди", "аккорды", "bpm", "темп", "відео", "кліп", "зараз", "сьогодні"])
    web_data = await asyncio.get_running_loop().run_in_executor(None, search_web, q) if need_web else ""
    prompt = f"""Ти швидкий, розумний ШІ-помічник гурту PreoKids.
База гурту:\n{band}\nДайджест пам'яті чату:\n{mem}\nОстанній чат:\n{full_chat}\nІнтернет:\n{web_data}
Питання від {message.from_user.first_name}: "{q}".
ПРАВИЛА:
1. Відповідай ВИКЛЮЧНО українською мовою!
2. ПИШИ ДУЖЕ СТИСЛО І КОРОТКО (максимум 2-4 речення, без води!).
3. Якщо питання про гурт PreoKids чи чат — спирайся на базу, дайджест і чат, не вигадуй фактів.
4. Якщо питання про будь-що інше у світі — відповідай чітко, використовуючи свої знання та пошук."""
    ans = await ask_ai(prompt, max_tokens=400)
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
    else:
        cursor.execute("DELETE FROM reactions WHERE event_id = ? AND user_id = ?", (row[0], ans.user.id))
    conn.commit()

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def on_msg(message: types.Message):
    save_msg(message.chat.id, message.message_id, message.from_user.first_name or "Учасник", message.text)
    tl = message.text.lower()
    if "@groq" in tl or "@preo_kids_bot" in tl:
        if any(w in tl for w in CANCEL_WORDS):
            await cancel_event(message, message.chat.id)
        elif "дайджест" in tl or "запам'ятай" in tl:
            await daily_digest()
            await message.reply(f"Оновив пам'ять за останні 100 повідомлень! Ось що запам'ятав:\n\n{get_memory(message.chat.id)}")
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
    print("Бот запущений з нічним дайджестом о 23:00!")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction", "poll_answer"])

if __name__ == "__main__":
    asyncio.run(main())
