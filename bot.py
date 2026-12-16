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
    print("Бот запущений з розшифровкою голосових!")
    await dp.start_polling(bot, allowed_updates=["message", "message_reaction", "poll_answer"])

if __name__ == "__main__":
    asyncio.run(main())
