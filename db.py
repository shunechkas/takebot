import json
import time

import aiosqlite

from config import DB_PATH

DEFAULTS = {
    "header": "",
    "footer": "",
    "contact_btn": "✉️ Написать автору",
    "contact_link_btn": "📩 Связаться с автором",
    "t_welcome": "Привет! 👋\n\nОтправь сюда свой тейк одним сообщением: текст, фото или альбом.",
    "t_ask_type": "Выбери хештег:",
    "t_ask_cat": "Выбери категорию:",
    "t_ask_contact": "Как с тобой связаться? 📇\n\nПришли @username или любую ссылку: на анонимные "
                     "вопросы, профиль и т.д. Не хочешь оставлять контакт? Выбери вариант кнопкой ниже.",
    "t_sent": "✅ Тейк #{id} отправлен на проверку! Сообщу, когда будет решение.",
    "t_accepted": "🎉 Тейк #{id} принят и скоро появится в канале!",
    "t_rejected": "😔 Тейк #{id} отклонён.\nПричина: {reason}",
    "t_published": "📢 Тейк #{id} опубликован: {link}",
    "t_not_sub": "Чтобы отправлять тейки, подпишись на канал 👇",
    "t_limit": "⏳ Следующий тейк можно отправить через {time}.",
    "t_banned": "🚫 Ты заблокирован в этом боте.",
    "reject_reasons": "Нарушение правил канала\nНет фото работы\nСпам или реклама",
    "cooldown_min": 15,
    "sched_start": "09:00",
    "sched_end": "23:00",
    "limit_hours": 6,
    "paused": False,
    "ai_mode": "off",
    "ai_rules": "Отклоняй рекламу сторонних каналов, оскорбления, мошенничество и тейки, "
                "не связанные с покупкой или продажей творчества.",
    "ai_log": False,
    "last_post_at": 0,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, username TEXT, name TEXT, joined INTEGER,
    banned INTEGER DEFAULT 0, last_take INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS mods (id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS tags (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS tag_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, pos INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS takes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
    type_tag TEXT, cat_tag TEXT, html TEXT, media TEXT,
    status TEXT, created INTEGER, decided INTEGER, decided_by TEXT, reason TEXT,
    ai_note TEXT, edited INTEGER DEFAULT 0, mod_msgs TEXT, ctrl_msg INTEGER,
    published INTEGER, channel_msg INTEGER);
"""

_db: aiosqlite.Connection | None = None


def now() -> int:
    return int(time.time())


async def init():
    global _db
    _db = await aiosqlite.connect(DB_PATH)
    _db.row_factory = aiosqlite.Row
    await _db.executescript(SCHEMA)
    for col in ("contact TEXT", "preview_msgs TEXT", "tags TEXT"):
        try:
            await _db.execute(f"ALTER TABLE takes ADD COLUMN {col}")
        except Exception:
            pass  # колонка уже есть
    for k, v in DEFAULTS.items():
        await _db.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                          (k, json.dumps(v, ensure_ascii=False)))
    if not await get_s("tags_v2"):
        # один раз: старые «тип» и «категория» превращаются в обычные категории хештегов
        if await _one("SELECT COUNT(*) FROM tags") == 0:
            for kind, names in (("type", ["#покупка", "#продажа"]),
                                ("cat", ["#арт", "#фикрайтерство", "#значки", "#другоетворчество"])):
                for name in names:
                    await _db.execute("INSERT INTO tags(kind, name) VALUES(?, ?)", (kind, name))
        pos = 0
        for kind, title in (("type", "Тип"), ("cat", "Категория")):
            if await _one("SELECT COUNT(*) FROM tags WHERE kind=?", kind):
                pos += 1
                cur = await _db.execute("INSERT INTO tag_groups(title, pos) VALUES(?, ?)", (title, pos))
                await _db.execute("UPDATE tags SET kind=? WHERE kind=?", (str(cur.lastrowid), kind))
        await set_s("tags_v2", True)
    await _db.commit()


async def _one(sql, *args):
    cur = await _db.execute(sql, args)
    row = await cur.fetchone()
    return row[0] if row else None


async def _row(sql, *args):
    cur = await _db.execute(sql, args)
    row = await cur.fetchone()
    return dict(row) if row else None


async def _all(sql, *args):
    cur = await _db.execute(sql, args)
    return [dict(r) for r in await cur.fetchall()]


async def _exec(sql, *args):
    cur = await _db.execute(sql, args)
    await _db.commit()
    return cur


# ---------- настройки ----------
async def get_s(key):
    val = await _one("SELECT value FROM settings WHERE key=?", key)
    return json.loads(val) if val is not None else DEFAULTS.get(key)


async def set_s(key, value):
    await _exec("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                key, json.dumps(value, ensure_ascii=False))


# ---------- пользователи ----------
async def upsert_user(u):
    await _exec("""INSERT INTO users(id, username, name, joined) VALUES(?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET username=excluded.username, name=excluded.name""",
                u.id, (u.username or "").lower(), u.full_name, now())


async def get_user(uid):
    return await _row("SELECT * FROM users WHERE id=?", uid)


async def is_banned(uid):
    return bool(await _one("SELECT banned FROM users WHERE id=?", uid))


async def set_ban(uid, value: bool):
    await _db.execute("INSERT OR IGNORE INTO users(id, joined) VALUES(?, ?)", (uid, now()))
    await _exec("UPDATE users SET banned=? WHERE id=?", int(value), uid)


async def set_last_take(uid, ts):
    await _exec("UPDATE users SET last_take=? WHERE id=?", ts, uid)


async def find_user(raw: str):
    raw = raw.strip()
    if raw.lstrip("-").isdigit():
        return int(raw)
    return await _one("SELECT id FROM users WHERE username=?", raw.lstrip("@").lower())


async def active_user_ids():
    return [r["id"] for r in await _all("SELECT id FROM users WHERE banned=0")]


# ---------- модераторы ----------
async def list_mods():
    return await _all("SELECT m.id, u.name, u.username FROM mods m LEFT JOIN users u ON u.id=m.id")


async def is_mod(uid):
    return bool(await _one("SELECT 1 FROM mods WHERE id=?", uid))


async def add_mod(uid):
    await _exec("INSERT OR IGNORE INTO mods(id) VALUES(?)", uid)


async def del_mod(uid):
    await _exec("DELETE FROM mods WHERE id=?", uid)


# ---------- категории хештегов ----------
async def list_groups():
    return await _all("SELECT * FROM tag_groups ORDER BY pos, id")


async def get_group(gid):
    return await _row("SELECT * FROM tag_groups WHERE id=?", gid)


async def add_group(title) -> int:
    pos = (await _one("SELECT COALESCE(MAX(pos), 0) FROM tag_groups")) + 1
    cur = await _exec("INSERT INTO tag_groups(title, pos) VALUES(?, ?)", title, pos)
    return cur.lastrowid


async def del_group(gid):
    await _db.execute("DELETE FROM tags WHERE kind=?", (str(gid),))
    await _exec("DELETE FROM tag_groups WHERE id=?", gid)


async def move_group_up(gid):
    ids = [g["id"] for g in await list_groups()]
    if gid not in ids:
        return
    i = ids.index(gid)
    if i == 0:
        return
    ids[i - 1], ids[i] = ids[i], ids[i - 1]
    for pos, x in enumerate(ids):
        await _db.execute("UPDATE tag_groups SET pos=? WHERE id=?", (pos, x))
    await _db.commit()


# ---------- хештеги ----------
async def list_tags(kind):
    return await _all("SELECT * FROM tags WHERE kind=? ORDER BY id", str(kind))


async def get_tag(tid):
    return await _row("SELECT * FROM tags WHERE id=?", tid)


async def add_tag(kind, name):
    await _exec("INSERT INTO tags(kind, name) VALUES(?, ?)", str(kind), name)


async def del_tag(tid):
    await _exec("DELETE FROM tags WHERE id=?", tid)


# ---------- тейки ----------
async def create_take(**f) -> int:
    cols, qs = ",".join(f), ",".join("?" * len(f))
    cur = await _exec(f"INSERT INTO takes({cols}) VALUES({qs})", *f.values())
    return cur.lastrowid


async def update_take(tid, **f):
    sets = ",".join(f"{k}=?" for k in f)
    await _exec(f"UPDATE takes SET {sets} WHERE id=?", *f.values(), tid)


async def get_take(tid):
    return await _row("SELECT * FROM takes WHERE id=?", tid)


async def next_approved():
    return await _row("SELECT * FROM takes WHERE status='approved' ORDER BY decided, id LIMIT 1")


async def queue_count():
    return await _one("SELECT COUNT(*) FROM takes WHERE status='approved'")


async def clear_queue():
    cur = await _exec("UPDATE takes SET status='cancelled' WHERE status='approved'")
    return cur.rowcount


async def stats():
    s = {
        "users": await _one("SELECT COUNT(*) FROM users"),
        "banned": await _one("SELECT COUNT(*) FROM users WHERE banned=1"),
        "total": await _one("SELECT COUNT(*) FROM takes"),
        "day": await _one("SELECT COUNT(*) FROM takes WHERE created>?", now() - 86400),
        "ai": await _one("SELECT COUNT(*) FROM takes WHERE decided_by='🤖 ИИ'"),
    }
    for st in ("pending", "approved", "published", "rejected"):
        s[st] = await _one("SELECT COUNT(*) FROM takes WHERE status=?", st)
    cur = await _db.execute(
        "SELECT COALESCE(tags, TRIM(COALESCE(type_tag, '') || ' ' || COALESCE(cat_tag, ''))), "
        "COUNT(*) FROM takes WHERE status='published' GROUP BY 1 ORDER BY 2 DESC LIMIT 15")
    s["cats"] = await cur.fetchall()
    return s
