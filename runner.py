import ast, os, shutil, sys, time
from groq import Groq

GROQ_API_KEY = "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"
MAIN_FILE = "bot.py"
BACKUP_FILE = os.path.join("backup", "bot.py")

def check_syntax(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            ast.parse(f.read())
        return True, 0, ""
    except SyntaxError as e:
        return False, e.lineno or 1, f"Line {e.lineno}: {e.msg}"
    except Exception as e:
        return False, 1, str(e)

def ai_autofix(path: str, lineno: int, err_info: str) -> bool:
    print(f"[AUTOFIX] {err_info}. Виправляю через ШІ...")
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        start_i = max(0, lineno - 40)
        end_i = min(len(lines), lineno + 60)
        chunk = "".join(lines[start_i:end_i])
        client = Groq(api_key=GROQ_API_KEY)
        prompt = f"Виправ ТІЛЬКИ відступи (пробіли) та синтаксис у фрагменті Python ({err_info}). Збережи базовий рівень відступів фрагмента. Поверни ТІЛЬКИ виправлений код без ```:\n{chunk}"
        resp = client.chat.completions.create(model="llama-3.3-70b-versatile", messages=[{"role": "user", "content": prompt}], temperature=0.1, max_tokens=2500)
        fixed = (resp.choices[0].message.content or "").strip()
        for p in ("```python", "```"):
            if fixed.startswith(p):
                fixed = fixed[len(p):]
        if fixed.endswith("```"):
            fixed = fixed[:-3]
        new_lines = lines[:start_i] + [l + "\n" for l in fixed.strip("\n").splitlines()] + lines[end_i:]
        ast.parse("".join(new_lines))
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        print("[AUTOFIX] Успішно виправлено!")
        return True
    except Exception as e:
        print(f"[AUTOFIX FAIL] {e}")
        return False

def start():
    os.makedirs("backup", exist_ok=True)
    ok, lineno, err = check_syntax(MAIN_FILE)
    if not ok:
        if ai_autofix(MAIN_FILE, lineno, err):
            ok = True
        elif os.path.exists(BACKUP_FILE):
            print("[BACKUP] Відновлюю з backup/bot.py...")
            shutil.copyfile(BACKUP_FILE, MAIN_FILE)
            ok, _, _ = check_syntax(MAIN_FILE)
    if ok and os.path.exists(MAIN_FILE):
        shutil.copyfile(MAIN_FILE, BACKUP_FILE)
        print("[OK] Запускаю бота...")
        os.execvp(sys.executable, [sys.executable, MAIN_FILE])
    else:
        print("[FATAL] Файл пошкоджено.")
        time.sleep(10)

if __name__ == "__main__":
    start()
