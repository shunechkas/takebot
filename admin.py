import asyncio
import html
from datetime import datetime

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
    bcast_ok = State()


TEXT_KEYS = {
    "header": "Шапка поста", "footer": "Подвал поста",
    "contact_btn": "Кнопка анонимной связи", "contact_link_btn": "Кнопка «Связаться»",
    "t_welcome": "Приветствие", "t_ask_type": "Вопрос о типе", "t_ask_cat": "Вопрос о категории",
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
    "add_type": "Новый хештег типа, например <code>#обмен</code>:",
    "add_cat": "Новый хештег категории, например <code>#косплей</code>:",
    "add_mod": "ID или @username модератора (он должен хотя бы раз нажать /start в боте):",
    "ban": "ID или @username для бана:",
    "unban": "ID или @username для разбана:",
}
AI_MODES = {"off": "выкл", "advice": "советует", "auto": "решает сам"}
HOME = [btn("⬅️ В меню", "a:home")]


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


async def menu(target):
    paused = await db.get_s("paused")
    mode = AI_MODES[await db.get_s("ai_mode")]
    text = (f"⚙️ <b>Панель управления</b>\n\n"
            f"Статус: {'⏸ пауза' if paused else '▶️ работает'}\n"
            f"В очереди: {await db.queue_count()}  |  Кулдаун: {await db.get_s('cooldown_min'):g} мин\n"
            f"Расписание (МСК): {await db.get_s('sched_start')}–{await db.get_s('sched_end')}\n"
            f"Лимит тейков: раз в {await db.get_s('limit_hours'):g} ч  |  ИИ: {mode}")
    await show(target, text, [
        [btn("🎨 Оформление и тексты", "a:texts")],
        [btn("🏷 Хештеги", "a:tags"), btn(f"🤖 ИИ: {mode}", "a:ai")],
        [btn("⏱ Кулдаун", "a:in:cooldown_min"), btn("🕘 Расписание", "a:in:sched"),
         btn("🔢 Лимит", "a:in:limit_hours")],
        [btn("👮 Модераторы", "a:mods"), btn("🚫 Баны", "a:bans")],
        [btn("📣 Рассылка", "a:bc"), btn("📊 Статистика", "a:stats")],
        [btn("📋 Очередь", "a:queue"), btn("▶️ Возобновить" if paused else "⏸ Пауза", "a:pause")],
    ])


@router.message(Command("admin", "cancel"))
async def cmd_admin(message: Message, state: FSMContext):
    await state.clear()
    await menu(message)


@router.callback_query(F.data == "a:home")
async def cb_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await menu(cb)


@router.callback_query(F.data == "a:pause")
async def cb_pause(cb: CallbackQuery):
    await db.set_s("paused", not await db.get_s("paused"))
    await menu(cb)


# ---------- тексты ----------
@router.callback_query(F.data == "a:texts")
async def cb_texts(cb: CallbackQuery):
    keys = list(TEXT_KEYS)
    rows = [[btn(TEXT_KEYS[k], f"a:in:{k}") for k in keys[i:i + 2]] for i in range(0, len(keys), 2)]
    await show(cb, "🎨 Что меняем?\nВ скобках указаны подстановки, которые бот заменит сам.", rows + [HOME])


@router.callback_query(F.data.startswith("a:in:"))
async def cb_input(cb: CallbackQuery, state: FSMContext):
    key = cb.data[5:]
    await state.set_state(AdminSG.input)
    await state.update_data(key=key)
    if key in TEXT_KEYS:
        cur = await db.get_s(key) or "<i>пусто</i>"
        if key in PLAIN:
            cur = html.escape(cur)
        await cb.message.answer(f"Сейчас «{TEXT_KEYS[key]}»:")
        await render.safe_send(cb.bot, cb.from_user.id, cur)
        prompt = "Пришли новый вариант. Можно с форматированием и премиум-эмодзи.\n«-» — очистить, /admin — отмена."
    else:
        prompt = PROMPTS[key] + "\n\n/admin — отмена"
    await cb.message.answer(prompt)
    await cb.answer()


@router.message(AdminSG.input)
async def on_input(message: Message, state: FSMContext):
    key = (await state.get_data())["key"]
    raw = (message.text or message.caption or "").strip()
    try:
        if key in ("cooldown_min", "limit_hours"):
            v = float(raw.replace(",", "."))
            assert v >= 0
            await db.set_s(key, v)
        elif key == "sched":
            a, b = (datetime.strptime(x.strip(), "%H:%M").strftime("%H:%M") for x in raw.split("-"))
            await db.set_s("sched_start", a)
            await db.set_s("sched_end", b)
        elif key in ("add_type", "add_cat"):
            assert raw
            name = ("#" + raw.lstrip("#")).replace(" ", "_")
            await db.add_tag(key[4:], name)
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
    await menu(message)


# ---------- хештеги ----------
@router.callback_query(F.data == "a:tags")
async def cb_tags(cb: CallbackQuery):
    rows = []
    for kind, title in (("type", "Тип"), ("cat", "Категория")):
        rows.append([btn(f"— {title} —", "a:tags")])
        rows += [[btn(f"❌ {t['name']}", f"a:dt:{t['id']}")] for t in await db.list_tags(kind)]
    rows.append([btn("➕ Тип", "a:in:add_type"), btn("➕ Категория", "a:in:add_cat")])
    await show(cb, "🏷 Хештеги. Нажми на хештег, чтобы удалить его.", rows + [HOME])


@router.callback_query(F.data.startswith("a:dt:"))
async def cb_del_tag(cb: CallbackQuery):
    await db.del_tag(int(cb.data[5:]))
    await cb_tags(cb)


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
    cats = "\n".join(f"  {c}: {n}" for c, n in s["cats"]) or "  пока пусто"
    await show(cb, f"📊 <b>Статистика</b>\n\n👥 Пользователей: {s['users']} (в бане {s['banned']})\n"
                   f"📝 Тейков всего: {s['total']}, за сутки: {s['day']}\n"
                   f"⏳ На проверке: {s['pending']}\n📋 В очереди: {s['approved']}\n"
                   f"📢 Опубликовано: {s['published']}\n❌ Отклонено: {s['rejected']}\n"
                   f"🤖 Решил ИИ: {s['ai']}\n\nПо категориям:\n{cats}", [HOME])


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
    await state.set_state(AdminSG.bcast_ok)
    await state.update_data(ids=[m.message_id for m in msgs])
    n = len(await db.active_user_ids())
    await message.answer(f"Разослать {n} пользователям?",
                         reply_markup=kb([[btn("✅ Разослать", "a:bcgo"), btn("❌ Отмена", "a:home")]]))


@router.callback_query(AdminSG.bcast_ok, F.data == "a:bcgo")
async def cb_bc_go(cb: CallbackQuery, state: FSMContext, bot: Bot):
    ids = (await state.get_data())["ids"]
    await state.clear()
    await cb.message.edit_text("🚀 Рассылка запущена, по окончании пришлю отчёт.")
    await cb.answer()

    async def run():
        ok = fail = 0
        for uid in await db.active_user_ids():
            try:
                if len(ids) > 1:
                    await bot.copy_messages(uid, OWNER_ID, ids)
                else:
                    await bot.copy_message(uid, OWNER_ID, ids[0])
                ok += 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.05)
        await bot.send_message(OWNER_ID, f"📣 Рассылка завершена: доставлено {ok}, не доставлено {fail}.")

    asyncio.create_task(run())
