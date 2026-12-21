import asyncio
import html
import re
import time
from datetime import datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import db
import moder
import render
from config import AI_API_KEY, OWNER_ID
from render import btn, kb

router = Router()
router.message.filter(F.chat.type == "private", F.from_user.id == OWNER_ID)
router.callback_query.filter(F.from_user.id == OWNER_ID)


class AdminSG(StatesGroup):
    input = State()
    bcast = State()
    bcast_btn = State()
    bcast_ok = State()


TEXT_KEYS = {
    "header": "Шапка поста", "footer": "Подвал поста",
    "contact_btn": "Кнопка анонимной связи", "contact_link_btn": "Кнопка «Связаться»",
    "t_welcome": "Приветствие", "t_ask_type": "Вопрос о хештегах",
    "t_ask_contact": "Вопрос о контакте",
    "t_sent": "После отправки ({id})", "t_accepted": "Принят ({id})",
    "t_rejected": "Отклонён ({id}, {reason})", "t_published": "Опубликован ({id}, {link})",
    "t_not_sub": "Нет подписки", "t_limit": "Лимит ({time})", "t_banned": "Бан",
    "reject_reasons": "Причины отказа (по одной в строке)", "ai_rules": "Правила для ИИ",
}
PLAIN = {"contact_btn", "contact_link_btn", "reject_reasons", "ai_rules"}
PROMPTS = {
    "cooldown_min": "Сколько минут между постами? (0 — без паузы)",
    "sched": "Окно публикаций по МСК в формате <code>09:00-23:00</code>\n"
             "(<code>00:00-00:00</code> — круглосуточно, через полночь тоже можно: <code>20:00-02:00</code>)",
    "limit_hours": "Через сколько часов человек может прислать следующий тейк? (0 — без лимита)",
    "g_new": "Название новой категории (его видишь только ты), например <code>Тип</code> "
             "или <code>Тематика</code>:",
    "add_mod": "ID или @username модератора (он должен хотя бы раз нажать /start в боте):",
    "ban": "ID или @username для бана:",
    "unban": "ID или @username для разбана:",
    "pause_custom": "⏸ На сколько поставить паузу?\n\nПришли число минут, например <code>90</code>,\n"
                    "или время по МСК, до которого будет пауза, например <code>18:30</code>",
}
AI_MODES = {"off": "выкл", "advice": "советует", "auto": "решает сам"}
CONTACT_MODES = {
    "full": "контакт + связь через бота",
    "nobot": "только свой контакт",
    "off": "не спрашивать",
}
HOME = [btn("⬅️ В меню", "a:home")]
BTN_HELP = ("🔘 <b>Добавить кнопки-ссылки?</b>\n\n"
            "Пришли по одной кнопке в строке:\n"
            "<code>Наш канал - https://t.me/commscf</code>\n"
            "<code>Правила - https://t.me/...</code>\n\n"
            "Чтобы кнопки стояли в один ряд, раздели их <code>|</code>:\n"
            "<code>Канал - https://t.me/a | Чат - https://t.me/b</code>\n\n"
            "Вместо ссылки можно @username. У альбомов кнопки придут отдельным "
            "сообщением сразу под ним (так устроен Telegram).")
BTN_KB = kb([[btn("➡️ Без кнопок", "a:bcnb")], [btn("❌ Отмена", "a:home")]])


async def show(target, text, rows):
    markup = kb(rows)
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=markup)
        except Exception:
            await target.message.answer(text, reply_markup=markup)
        await target.answer()
    else:
        await target.answer(text, reply_markup=markup)


def until_time(hhmm: str) -> int:
    """Ближайший момент hh:mm по МСК (сегодня или завтра)."""
    now = datetime.now(moder.MSK)
    t = datetime.strptime(hhmm.strip(), "%H:%M")
    target = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return int(target.timestamp())


async def pause_state():
    """(идёт ли пауза, текст статуса)"""
    if await db.get_s("paused"):
        return True, "⏸ пауза (бессрочно)"
    until = await db.get_s("pause_until") or 0
    if until > time.time():
        return True, f"⏸ пауза до {datetime.fromtimestamp(until, moder.MSK):%d.%m %H:%M} МСК"
    return False, "▶️ работает"


async def menu(target):
    paused, status = await pause_state()
    mode = AI_MODES.get(await db.get_s("ai_mode"), "выкл")
    cmode = CONTACT_MODES.get(await db.get_s("contact_mode") or "full", CONTACT_MODES["full"])
    fw = "вкл" if await db.get_s("forward_mode") else "выкл"
    text = (f"⚙️ <b>Панель управления</b>\n\n"
            f"Статус: {status}\n"
            f"В очереди: {await db.queue_count()}  |  Кулдаун: {await db.get_s('cooldown_min'):g} мин\n"
            f"Расписание (МСК): {await db.get_s('sched_start')}–{await db.get_s('sched_end')}\n"
            f"Лимит тейков: раз в {await db.get_s('limit_hours'):g} ч  |  ИИ: {mode}\n"
            f"Контакты: {cmode}  |  Пересылка: {fw}")
    await show(target, text, [
        [btn("🎨 Оформление и тексты", "a:texts")],
        [btn("🏷 Хештеги", "a:tags"), btn(f"🤖 ИИ: {mode}", "a:ai")],
        [btn("📩 Контакты", "a:ct"), btn(f"📨 Пересылка: {fw}", "a:fw")],
        [btn("⏱ Кулдаун", "a:in:cooldown_min"), btn("🕘 Расписание", "a:in:sched"),
         btn("🔢 Лимит", "a:in:limit_hours")],
        [btn("👮 Модераторы", "a:mods"), btn("🚫 Баны", "a:bans")],
        [btn("📣 Рассылка", "a:bc"), btn("📊 Статистика", "a:stats")],
        [btn("📋 Очередь", "a:queue"),
         btn("▶️ Снять паузу", "a:pt:off") if paused else btn("⏸ Пауза", "a:pz")],
    ])


@router.message(Command("admin", "cancel"))
async def cmd_admin(message: Message, state: FSMContext):
    await state.clear()
    await menu(message)


@router.callback_query(F.data == "a:home")
async def cb_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await menu(cb)


# ---------- пересылка ----------
@router.callback_query(F.data.in_({"a:fw", "a:fwt"}))
async def cb_forward(cb: CallbackQuery):
    if cb.data == "a:fwt":
        await db.set_s("forward_mode", not await db.get_s("forward_mode"))
    on = await db.get_s("forward_mode")
    text = (f"📨 <b>Пересылка от бота: {'вкл' if on else 'выкл'}</b>\n\n"
            "• <b>вкл</b>: в канал пересылается превью, которое бот показал автору. "
            "Сверху «Переслано от» бота, зато сохраняются премиум-эмодзи. "
            "Кнопки под постом нет, ссылка «Связаться с автором» стоит в тексте\n"
            "• <b>выкл</b>: обычный пост от имени канала с кнопкой\n\n"
            "Если переслать не получится (например, автор удалил переписку с ботом), "
            "тейк выйдет обычным способом. Работает для тейков, отправленных после включения.")
    await show(cb, text, [[btn("🔄 Выключить" if on else "🔄 Включить", "a:fwt")], HOME])


# ---------- пауза ----------
@router.callback_query(F.data.in_({"a:pz", "a:pause"}))
async def cb_pause_menu(cb: CallbackQuery):
    start = await db.get_s("sched_start")
    await show(cb, "⏸ <b>Пауза публикаций</b>\n\nВо время паузы бот принимает тейки, модерация "
                   "и ИИ работают, но в канал ничего не выходит. Когда пауза закончится, тейки "
                   "пойдут по расписанию и кулдауну, по одному.", [
        [btn("30 мин", "a:pt:30"), btn("1 ч", "a:pt:60"), btn("3 ч", "a:pt:180")],
        [btn(f"🌅 До {start} (начало расписания)", "a:pt:morning")],
        [btn("✏️ Своё время", "a:in:pause_custom")],
        [btn("⏸ Бессрочно (до ручного снятия)", "a:pt:forever")],
        HOME])


@router.callback_query(F.data.startswith("a:pt:"))
async def cb_pause_set(cb: CallbackQuery):
    v = cb.data[5:]
    if v == "off":
        await db.set_s("paused", False)
        await db.set_s("pause_until", 0)
    elif v == "forever":
        await db.set_s("paused", True)
    elif v == "morning":
        await db.set_s("pause_until", until_time(await db.get_s("sched_start")))
    else:
        await db.set_s("pause_until", int(time.time()) + int(v) * 60)
    await menu(cb)


# ---------- контакты ----------
@router.callback_query(F.data.in_({"a:ct", "a:ctm"}))
async def cb_contacts(cb: CallbackQuery):
    order = list(CONTACT_MODES)
    cur = await db.get_s("contact_mode") or "full"
    if cur not in order:
        cur = "full"
    if cb.data == "a:ctm":
        cur = order[(order.index(cur) + 1) % len(order)]
        await db.set_s("contact_mode", cur)
    text = (f"📩 <b>Контакты: {CONTACT_MODES[cur]}</b>\n\n"
            "• <b>контакт + связь через бота</b>: автор оставляет @username или ссылку, "
            "пишет анонимно через бота или выбирает «без контакта»\n"
            "• <b>только свой контакт</b>: @username или ссылка либо «без контакта», "
            "анонимной переписки нет\n"
            "• <b>не спрашивать</b>: шага с контактом нет, в посте нет «Связаться с автором»\n\n"
            "Уже опубликованные тейки не меняются.")
    await show(cb, text, [[btn("🔄 Сменить режим", "a:ctm")], HOME])


# ---------- тексты и ввод ----------
@router.callback_query(F.data == "a:texts")
async def cb_texts(cb: CallbackQuery):
    keys = list(TEXT_KEYS)
    rows = [[btn(TEXT_KEYS[k], f"a:in:{k}") for k in keys[i:i + 2]] for i in range(0, len(keys), 2)]
    await show(cb, "🎨 Что меняем?\nВ скобках указаны подстановки, которые бот заменит сам.", rows + [HOME])


@router.callback_query(F.data.startswith("a:in:"))
async def cb_input(cb: CallbackQuery, state: FSMContext):
    key = cb.data[5:]
    if key.startswith("t_add:"):
        group = await db.get_group(int(key[6:]))
        if not group:
            return await cb.answer("Категория уже удалена", show_alert=True)
        prompt = (f"Пришли хештеги для категории «{html.escape(group['title'])}», по одному в строке:\n"
                  "<code>#обмен</code>\n<code>#подарок</code>\n\n/admin — отмена")
    elif key in TEXT_KEYS:
        cur = await db.get_s(key) or "<i>пусто</i>"
        if key in PLAIN:
            cur = html.escape(cur)
        await cb.message.answer(f"Сейчас «{TEXT_KEYS[key]}»:")
        await render.safe_send(cb.bot, cb.from_user.id, cur)
        prompt = "Пришли новый вариант. Можно с форматированием и премиум-эмодзи.\n«-» — очистить, /admin — отмена."
    else:
        prompt = PROMPTS[key] + "\n\n/admin — отмена"
    await state.set_state(AdminSG.input)
    await state.update_data(key=key)
    await cb.message.answer(prompt)
    await cb.answer()


@router.message(AdminSG.input)
async def on_input(message: Message, state: FSMContext):
    key = (await state.get_data())["key"]
    raw = (message.text or message.caption or "").strip()
    back_group = None
    try:
        if key in ("cooldown_min", "limit_hours"):
            v = float(raw.replace(",", "."))
            assert v >= 0
            await db.set_s(key, v)
        elif key == "sched":
            a, b = (datetime.strptime(x.strip(), "%H:%M").strftime("%H:%M") for x in raw.split("-"))
            await db.set_s("sched_start", a)
            await db.set_s("sched_end", b)
        elif key == "pause_custom":
            if ":" in raw:
                until = until_time(raw)
            else:
                mins = float(raw.replace(",", "."))
                assert mins > 0
                until = int(time.time() + mins * 60)
            await db.set_s("pause_until", until)
        elif key == "g_new":
            assert raw
            back_group = await db.add_group(raw[:40])
        elif key.startswith("t_add:"):
            gid = int(key[6:])
            names = [("#" + x.strip().lstrip("#").strip()).replace(" ", "_")
                     for x in raw.splitlines() if x.strip().lstrip("#").strip()]
            assert names
            for name in names:
                await db.add_tag(gid, name)
            back_group = gid
        elif key in ("add_mod", "ban", "unban"):
            uid = await db.find_user(raw)
            assert uid
            if key == "add_mod":
                await db.add_mod(uid)
            else:
                await db.set_ban(uid, key == "ban")
        else:
            assert raw
            await db.set_s(key, "" if raw == "-" else (raw if key in PLAIN else message.html_text))
    except Exception:
        return await message.answer("Не понял формат 🤔 Попробуй ещё раз или /admin для выхода.")
    await state.clear()
    await message.answer("✅ Сохранено")
    if back_group:
        await group_page(message, back_group)
    else:
        await menu(message)


# ---------- хештеги ----------
async def tags_page(target):
    groups = await db.list_groups()
    rows = []
    for g in groups:
        n = len(await db.list_tags(g["id"]))
        rows.append([btn(f"📂 {g['title']} ({n})", f"a:g:{g['id']}")])
    rows.append([btn("➕ Новая категория", "a:in:g_new")])
    text = ("🏷 <b>Хештеги</b>\n\nКатегории идут по порядку сверху вниз. Из каждой автор "
            "обязательно выбирает один хештег, а все выбранные встают в пост одной строкой.\n\n")
    text += ("Категорий нет, поэтому бот вообще не спрашивает хештеги." if not groups
             else "Нажми на категорию, чтобы добавить или удалить хештеги.")
    await show(target, text, rows + [HOME])


async def group_page(target, gid: int):
    group = await db.get_group(gid)
    if not group:
        return await tags_page(target)
    tags = await db.list_tags(gid)
    rows = [[btn(f"❌ {t['name']}", f"a:dt:{t['id']}")] for t in tags]
    rows += [[btn("➕ Добавить хештеги", f"a:in:t_add:{gid}")],
             [btn("⬆️ Выше", f"a:gu:{gid}"), btn("🗑 Удалить категорию", f"a:gx:{gid}")],
             [btn("⬅️ К категориям", "a:tags")]]
    text = (f"📂 <b>{html.escape(group['title'])}</b>\n\nАвтор обязательно выбирает один хештег "
            "из этой категории. Нажми на хештег, чтобы удалить его.")
    if not tags:
        text += "\n\n⚠️ Пока пусто, поэтому категория пропускается."
    await show(target, text, rows)


@router.callback_query(F.data == "a:tags")
async def cb_tags(cb: CallbackQuery):
    await tags_page(cb)


@router.callback_query(F.data.startswith("a:g:"))
async def cb_group(cb: CallbackQuery):
    await group_page(cb, int(cb.data[4:]))


@router.callback_query(F.data.startswith("a:gu:"))
async def cb_group_up(cb: CallbackQuery):
    await db.move_group_up(int(cb.data[5:]))
    await tags_page(cb)


@router.callback_query(F.data.startswith("a:gx:"))
async def cb_group_del(cb: CallbackQuery):
    gid = int(cb.data[5:])
    group = await db.get_group(gid)
    if not group:
        return await tags_page(cb)
    await show(cb, f"Удалить категорию «{html.escape(group['title'])}» вместе со всеми её хештегами?",
               [[btn("Да, удалить", f"a:gy:{gid}"), btn("Нет", f"a:g:{gid}")]])


@router.callback_query(F.data.startswith("a:gy:"))
async def cb_group_del2(cb: CallbackQuery):
    await db.del_group(int(cb.data[5:]))
    await tags_page(cb)


@router.callback_query(F.data.startswith("a:dt:"))
async def cb_del_tag(cb: CallbackQuery):
    tag = await db.get_tag(int(cb.data[5:]))
    if not tag:
        return await tags_page(cb)
    await db.del_tag(tag["id"])
    if str(tag["kind"]).isdigit():
        await group_page(cb, int(tag["kind"]))
    else:
        await tags_page(cb)


# ---------- ИИ ----------
@router.callback_query(F.data.in_({"a:ai", "a:aim", "a:ail"}))
async def cb_ai(cb: CallbackQuery):
    if cb.data == "a:aim":
        order = list(AI_MODES)
        cur = await db.get_s("ai_mode")
        await db.set_s("ai_mode", order[(order.index(cur) + 1) % len(order)])
    if cb.data == "a:ail":
        await db.set_s("ai_log", not await db.get_s("ai_log"))
    mode = await db.get_s("ai_mode")
    log = await db.get_s("ai_log")
    warn = "" if AI_API_KEY else "\n\n⚠️ В .env не указан AI_API_KEY, поэтому ИИ не будет работать."
    text = (f"🤖 <b>ИИ-модерация: {AI_MODES[mode]}</b>\n\n"
            "• <b>советует</b>: пишет вердикт в группе, решают модераторы\n"
            "• <b>решает сам</b>: уверенные тейки принимает или отклоняет без группы, "
            "в группу уходят только спорные\n\n"
            "📝 <b>Отчёты</b>: после решения ИИ в группу приходит короткая строка "
            "с кнопками, чтобы отменить решение\n\n"
            f"Правила:\n<i>{html.escape(await db.get_s('ai_rules'))}</i>{warn}")
    await show(cb, text, [
        [btn("🔄 Сменить режим", "a:aim")],
        [btn(f"📝 Отчёты в группу: {'вкл' if log else 'выкл'}", "a:ail")],
        [btn("✏️ Правила", "a:in:ai_rules")], HOME])


# ---------- модераторы и баны ----------
@router.callback_query(F.data == "a:mods")
async def cb_mods(cb: CallbackQuery):
    mods = await db.list_mods()
    rows = [[btn(f"❌ {m['name'] or m['id']}", f"a:dm:{m['id']}")] for m in mods]
    await show(cb, "👮 Модераторы могут только принимать и отклонять тейки.\n"
                   "Не забудь добавить их в группу модерации. Нажми на модератора, чтобы удалить.",
               rows + [[btn("➕ Добавить", "a:in:add_mod")], HOME])


@router.callback_query(F.data.startswith("a:dm:"))
async def cb_del_mod(cb: CallbackQuery):
    await db.del_mod(int(cb.data[5:]))
    await cb_mods(cb)


@router.callback_query(F.data == "a:bans")
async def cb_bans(cb: CallbackQuery):
    s = await db.stats()
    await show(cb, f"🚫 Забанено: {s['banned']}\nТакже банить можно кнопкой под тейком в группе.",
               [[btn("🚫 Забанить", "a:in:ban"), btn("✅ Разбанить", "a:in:unban")], HOME])


# ---------- статистика и очередь ----------
@router.callback_query(F.data == "a:stats")
async def cb_stats(cb: CallbackQuery):
    s = await db.stats()
    cats = "\n".join(f"  {html.escape(c or 'без хештегов')}: {n}" for c, n in s["cats"]) or "  пока пусто"
    await show(cb, f"📊 <b>Статистика</b>\n\n👥 Пользователей: {s['users']} (в бане {s['banned']})\n"
                   f"📝 Тейков всего: {s['total']}, за сутки: {s['day']}\n"
                   f"⏳ На проверке: {s['pending']}\n📋 В очереди: {s['approved']}\n"
                   f"📢 Опубликовано: {s['published']}\n❌ Отклонено: {s['rejected']}\n"
                   f"🤖 Решил ИИ: {s['ai']}\n\nПо хештегам:\n{cats}", [HOME])


@router.callback_query(F.data == "a:queue")
async def cb_queue(cb: CallbackQuery):
    await show(cb, f"📋 В очереди: {await db.queue_count()}",
               [[btn("🚀 Опубликовать следующий сейчас", "a:qn")],
                [btn("🗑 Очистить очередь", "a:qc")], HOME])


@router.callback_query(F.data == "a:qn")
async def cb_q_next(cb: CallbackQuery, bot: Bot):
    ok = await moder.tick(bot, force=True)
    await cb.answer("Опубликовано ✅" if ok else "Очередь пуста", show_alert=not ok)
    await cb_queue(cb)


@router.callback_query(F.data == "a:qc")
async def cb_q_clear(cb: CallbackQuery):
    await show(cb, "Точно убрать все тейки из очереди?",
               [[btn("Да, очистить", "a:qc2"), btn("Нет", "a:queue")]])


@router.callback_query(F.data == "a:qc2")
async def cb_q_clear2(cb: CallbackQuery):
    n = await db.clear_queue()
    await cb.answer(f"Снято с очереди: {n}", show_alert=True)
    await menu(cb)


# ---------- рассылка ----------
def parse_buttons(raw: str):
    """'Текст - ссылка | Текст2 - ссылка2' по строкам -> [[[текст, ссылка], ...], ...]"""
    rows = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = []
        for part in line.split("|"):
            m = re.match(r"^\s*(.+?)\s+[-—–]\s+(\S+)\s*$", part)
            url = render.normalize_contact(m.group(2)) if m else None
            if not url:
                raise ValueError(part.strip())
            row.append([m.group(1)[:64], url])
        rows.append(row)
    return rows


async def send_bc(bot: Bot, uid: int, ids: list, buttons):
    markup = kb([[btn(t, url=u) for t, u in row] for row in buttons]) if buttons else None
    if len(ids) > 1:
        await bot.copy_messages(uid, OWNER_ID, ids)
        if markup:
            await bot.send_message(uid, "👇", reply_markup=markup)
    else:
        await bot.copy_message(uid, OWNER_ID, ids[0], reply_markup=markup)


async def bc_preview(bot: Bot, state: FSMContext):
    d = await state.get_data()
    await bot.send_message(OWNER_ID, "👀 Так увидят рассылку:")
    try:
        await send_bc(bot, OWNER_ID, d["ids"], d.get("buttons"))
    except Exception as e:
        await state.set_state(AdminSG.bcast_btn)
        return await bot.send_message(
            OWNER_ID, f"😬 Не получилось: {html.escape(str(e))}\nПроверь ссылки и пришли кнопки ещё раз.",
            reply_markup=BTN_KB)
    await state.set_state(AdminSG.bcast_ok)
    n = len(await db.active_user_ids())
    await bot.send_message(OWNER_ID, f"Разослать {n} пользователям?",
                           reply_markup=kb([[btn("✅ Разослать", "a:bcgo"), btn("❌ Отмена", "a:home")]]))


@router.callback_query(F.data == "a:bc")
async def cb_bc(cb: CallbackQuery, state: FSMContext):
    await state.set_state(AdminSG.bcast)
    await cb.message.answer("📣 Пришли сообщение для рассылки (можно с фото, альбом и премиум-эмодзи).\n/admin — отмена")
    await cb.answer()


@router.message(AdminSG.bcast)
async def on_bc(message: Message, state: FSMContext):
    msgs = await render.gather(message)
    if msgs is None:
        return
    await state.set_state(AdminSG.bcast_btn)
    await state.update_data(ids=[m.message_id for m in msgs], buttons=[])
    await message.answer(BTN_HELP, reply_markup=BTN_KB, disable_web_page_preview=True)


@router.message(AdminSG.bcast_btn, F.text)
async def on_bc_btn(message: Message, state: FSMContext, bot: Bot):
    try:
        rows = parse_buttons(message.text)
        assert rows
    except Exception as e:
        return await message.answer(
            f"Не понял строку: <code>{html.escape(str(e))}</code>\n"
            "Формат: <code>Текст - ссылка</code>. Попробуй ещё раз или нажми «Без кнопок».",
            reply_markup=BTN_KB)
    await state.update_data(buttons=rows)
    await bc_preview(bot, state)


@router.callback_query(AdminSG.bcast_btn, F.data == "a:bcnb")
async def cb_bc_nobtn(cb: CallbackQuery, state: FSMContext, bot: Bot):
    await state.update_data(buttons=[])
    await cb.answer()
    await bc_preview(bot, state)


@router.callback_query(AdminSG.bcast_ok, F.data == "a:bcgo")
async def cb_bc_go(cb: CallbackQuery, state: FSMContext, bot: Bot):
    d = await state.get_data()
    ids, buttons = d["ids"], d.get("buttons")
    await state.clear()
    await cb.message.edit_text("🚀 Рассылка запущена, по окончании пришлю отчёт.")
    await cb.answer()

    async def run():
        ok = fail = 0
        for uid in await db.active_user_ids():
            try:
                await send_bc(bot, uid, ids, buttons)
                ok += 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.05)
        await bot.send_message(OWNER_ID, f"📣 Рассылка завершена: доставлено {ok}, не доставлено {fail}.")

    asyncio.create_task(run())
