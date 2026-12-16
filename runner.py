import ast, os, shutil, sys, time
from groq import Groq

GROQ_API_KEY = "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"
MAIN_FILE = "bot.py"
BACKUP_DIR = "backup"
BACKUP_FILE = os.path.join(BACKUP_DIR, "bot.py")

def check_syntax(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            code = f.read()
        ast.parse(code)
        return True, ""
    except SyntaxError as e:
        return False, f"Line {e.lineno}: {e.msg} -> {e.text}"
    except Exception as e:
        return False, str(e)

def ai_autofix(path: str, err_info: str) -> bool:
    print(f"[AUTOFIX] Знайдено помилку: {err_info}. Виправляю пробіли через ШІ...")
    try:
        with open(path, "r", encoding="utf-8") as f:
            broken_code = f.read()
        client = Groq(api_key=GROQ_API_KEY)
        prompt = f"""Ти експерт Python. У коді Telegram-бота збилися пробіли, відступи або дужки:
Помилка: {err_info}

Виправ ТІЛЬКИ відступи, пробіли та синтаксис, не змінюючи логіку!
Поверни ТІЛЬКИ чистий Python-код без пояснень і без ```.

Код:
{broken_code}"""
        resp = client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=8000
        )
        fixed = (resp.choices[0].message.content or "").strip()
        for prefix in ("```python", "```"):
            if fixed.startswith(prefix):
                fixed = fixed[len(prefix):]
        if fixed.endswith("```"):
            fixed = fixed[:-3]
        fixed = fixed.strip()
        ast.parse(fixed)
        with open(path, "w", encoding="utf-8") as f:
            f.write(fixed)
        print("[AUTOFIX] Пробіли успішно виправлено!")
        return True
    except Exception as e:
        print(f"[AUTOFIX FAIL] {e}")
        return False

def start():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ok, err = check_syntax(MAIN_FILE)
    if not ok:
        if ai_autofix(MAIN_FILE, err):
            ok = True
        elif os.path.exists(BACKUP_FILE):
            print("[BACKUP] Відновлюю код із папки backup/bot.py...")
            shutil.copyfile(BACKUP_FILE, MAIN_FILE)
            ok, _ = check_syntax(MAIN_FILE)

    if ok and os.path.exists(MAIN_FILE):
        shutil.copyfile(MAIN_FILE, BACKUP_FILE)
        print("[OK] Резервну копію в папці backup/ оновлено. Запускаю бота...")
        os.execvp(sys.executable, [sys.executable, MAIN_FILE])
    else:
        print("[FATAL] Файл пошкоджено.")
        time.sleep(10)

if __name__ == "__main__":
    start()
