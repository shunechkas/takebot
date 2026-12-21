import asyncio
import json
import time

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import db
import moder
import render
from config import CHANNEL_LINK, OWNER_ID
from render import btn, kb

router = Router()
router.message.filter(F.chat.type == "private")

CANCEL = kb([[btn("❌ отмена", "x")]])
CONTENT = F.text | F.photo | F.video | F.animation | F.document


class TakeSG(StatesGroup):
    content = State()
    tags = State()
    contact = State()
    confirm = State()


class ContactSG(StatesGroup):
    writing = State()


async def contact_mode() -> str:
    return await db.get_s("contact_mode") or "full"


async def contact_kb():
    rows = []
    if await contact_mode() == "full":
        rows.append([btn("🤖 анонимно через бота", "cn:bot")])
    rows += [[btn("🚫 без контакта", "cn:none")], [btn("❌ Отмена", "x")]]
    return kb(rows)


def fmt_wait(sec: int) -> str:
    h, m = divmod((sec + 59) // 60, 60)
    return f"{h} ч {m} мин" if h else f"{m} мин"


async def limit_left(uid: int) -> int:
    hours = await db.get_s("limit_hours")
    u = await db.get_user(uid)
    if not hours or not u:
        return 0
    return max(0, int((u["last_take"] or 0) + hours * 3600 - time.time()))


async def ask_sub(bot: Bot, uid: int):
    text = await db.get_s("t_not_sub")
    markup = kb([[btn("📢 Подписаться", url=CHANNEL_LINK)],
                 [btn("✅ Я подписался", "chk")]])
    await render.safe_send(bot, uid, text, markup)


async def gate(bot: Bot, uid: int) -> bool:
    if await db.is_banned(uid):
        await render.safe_send(bot, uid, await db.get_s("t_banned"))
        return False
    if not await render.is_subscribed(bot, uid):
        await ask_sub(bot, uid)
        return False
    return True


def edit_kb(tid):
    return kb([[btn("✏️ изменить тейк", f"ed:{tid}")]])


_tasks = set()


def bg(coro):
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


# ---------- старт и подписка ----------
@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext, bot: Bot):
    await state.clear()
    await db.upsert_user(message.from_user)
    arg = command.args or ""
    if arg.startswith("c") and arg[1:].isdigit():
        take = await db.get_take(int(arg[1:]))
        if not take or await db.is_banned(message.from_user.id):
            return await message.answer("Тейк не найден.")
        if take.get("contact") not in (None, "bot"):
            return await message.answer("Автор не принимает сообщения через бота.")
        if take["user_id"] == message.from_user.id:
            return await message.answer("Это твой тейк 🙂")
        await state.set_state(ContactSG.writing)
        await state.update_data(to=take["user_id"], tid=take["id"])
        return await message.answer(
            f"✉️ напиши сообщение автору тейка #{take['id']}. бот перешлёт его анонимно, "
            "ответ придёт сюда. Если хочешь, чтобы автор написал тебе напрямую, укажи свой контакт",
            reply_markup=CANCEL)
    if await gate(bot, message.from_user.id):
        await state.set_state(TakeSG.content)
        await message.answer(await db.get_s("t_welcome"))


@router.callback_query(F.data == "chk")
async def cb_check(cb: CallbackQuery, state: FSMContext, bot: Bot):
    if not await render.is_subscribed(bot, cb.from_user.id):
        return await cb.answer("подписка не найдена", show_alert=True)
    try:
        await cb.message.delete()
    except Exception:
        pass
    await state.set_state(TakeSG.content)
    await render.safe_send(bot, cb.from_user.id, await db.get_s("t_welcome"))
    await cb.answer("спасибо за подписку! :3")


@router.callback_query(F.data == "x")
async def cb_cancel(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await cb.message.answer("Отменено. Как будешь готов, просто пришли новый тейк.")
    await cb.answer()


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено.")


# ---------- приём тейка ----------
@router.message(StateFilter(None, TakeSG.content), CONTENT)
async def on_content(message: Message, state: FSMContext, bot: Bot):
    msgs = await render.gather(message)
    if msgs is None:
        return
    uid = message.from_user.id
    await db.upsert_user(message.from_user)
    if not await gate(bot, uid):
        return
    data = await state.get_data()
    if not data.get("edit_id") and uid != OWNER_ID:
        left = await limit_left(uid)
        if left:
            return await message.answer((await db.get_s("t_limit")).replace("{time}", fmt_wait(left)))

    media, html_text = [], ""
    for m in msgs:
        x = render.extract_media(m)
        if x:
            media.append(x)
        if not html_text and (m.text or m.caption):
            html_text = m.html_text  # сохраняет форматирование и премиум-эмодзи
    if not html_text.strip():
        return await message.answer("добавь к тейку текст с описанием")

    await state.update_data(html=html_text, media=media)
    if data.get("edit_id"):
        return await show_preview(message.chat.id, state, bot)
    await state.update_data(picked=[], step=0)
    await ask_tags(message.chat.id, state, bot)


# ---------- хештеги: категории по очереди ----------
async def is_multi(gid) -> bool:
    return bool(await db.get_s(f"gmulti_{gid}"))


async def current_group(state: FSMContext):
    """Следующая категория, в которой есть хештеги (пустые пропускаются)."""
    groups = await db.list_groups()
    i = (await state.get_data()).get("step", 0)
    while i < len(groups):
        tags = await db.list_tags(groups[i]["id"])
        if tags:
            return i, groups[i], tags
        i += 1
    return i, None, None


async def tags_kb(state: FSMContext, group, tags):
    multi = await is_multi(group["id"])
    sel = (await state.get_data()).get("sel", [])
    rows = []
    for t in tags:
        mark = "✅ " if multi and t["id"] in sel else ""
        rows.append([btn(mark + t["name"], f"tg:{t['id']}")])
    if multi:
        rows.append([btn(f"➡️ готово ({len(sel)})", "tg:done")])
    rows.append([btn("❌ Отмена", "x")])
    return kb(rows)


async def ask_tags(chat_id: int, state: FSMContext, bot: Bot, msg: Message | None = None):
    i, group, tags = await current_group(state)
    if group is None:
        # категории кончились (или их нет вовсе): собираем строку хештегов
        picked = (await state.get_data()).get("picked", [])
        await state.update_data(tags=" ".join(picked))
        return await after_tags(chat_id, state, bot, msg)
    await state.update_data(step=i, sel=[])
    await state.set_state(TakeSG.tags)
    text = await db.get_s("t_ask_type")
    markup = await tags_kb(state, group, tags)
    if msg:
        try:
            return await msg.edit_text(text, reply_markup=markup)
        except Exception:
            pass
    await bot.send_message(chat_id, text, reply_markup=markup)


@router.callback_query(TakeSG.tags, F.data == "tg:done")
async def cb_tags_done(cb: CallbackQuery, state: FSMContext, bot: Bot):
    i, group, tags = await current_group(state)
    d = await state.get_data()
    sel = d.get("sel", [])
    names = [t["name"] for t in tags or [] if t["id"] in sel]
    if not group or not names:
        return await cb.answer("выбери хотя бы один хештег", show_alert=True)
    await state.update_data(picked=d.get("picked", []) + names, step=i + 1)
    await ask_tags(cb.from_user.id, state, bot, cb.message)
    await cb.answer()


@router.callback_query(TakeSG.tags, F.data.startswith("tg:"))
async def cb_tag(cb: CallbackQuery, state: FSMContext, bot: Bot):
    tag = await db.get_tag(int(cb.data[3:]))
    i, group, tags = await current_group(state)
    if not tag or not group or tag["kind"] != str(group["id"]):
        return await cb.answer("Этот хештег уже удалён", show_alert=True)
    if await is_multi(group["id"]):
        sel = (await state.get_data()).get("sel", [])
        sel = [x for x in sel if x != tag["id"]] if tag["id"] in sel else sel + [tag["id"]]
        await state.update_data(sel=sel)
        try:
            await cb.message.edit_reply_markup(reply_markup=await tags_kb(state, group, tags))
        except Exception:
            pass
        return await cb.answer()
    picked = (await state.get_data()).get("picked", []) + [tag["name"]]
    await state.update_data(picked=picked, step=i + 1)
    await ask_tags(cb.from_user.id, state, bot, cb.message)
    await cb.answer()

async def ask_tags(chat_id: int, state: FSMContext, bot: Bot, msg: Message | None = None):
    i, group, tags = await current_group(state)
    if group is None:
        # категории кончились (или их нет вовсе): собираем строку хештегов
        picked = (await state.get_data()).get("picked", [])
        await state.update_data(tags=" ".join(picked))
        return await after_tags(chat_id, state, bot, msg)
    await state.update_data(step=i)
    await state.set_state(TakeSG.tags)
    rows = [[btn(t["name"], f"tg:{t['id']}")] for t in tags] + [[btn("❌ Отмена", "x")]]
    text = await db.get_s("t_ask_type")
    if msg:
        try:
            return await msg.edit_text(text, reply_markup=kb(rows))
        except Exception:
            pass
    await bot.send_message(chat_id, text, reply_markup=kb(rows))


@router.callback_query(TakeSG.tags, F.data.startswith("tg:"))
async def cb_tag(cb: CallbackQuery, state: FSMContext, bot: Bot):
    tag = await db.get_tag(int(cb.data[3:]))
    i, group, _ = await current_group(state)
    if not tag or not group or tag["kind"] != str(group["id"]):
        return await cb.answer("Этот хештег уже удалён", show_alert=True)
    picked = (await state.get_data()).get("picked", []) + [tag["name"]]
    await state.update_data(picked=picked, step=i + 1)
    await ask_tags(cb.from_user.id, state, bot, cb.message)
    await cb.answer()


async def after_tags(chat_id: int, state: FSMContext, bot: Bot, msg: Message | None = None):
    if await contact_mode() == "off":
        # шаг с контактом выключен: сразу к превью, в посте не будет «Связаться с автором»
        await state.update_data(contact="")
        if msg:
            try:
                await msg.delete()
            except Exception:
                pass
        return await show_preview(chat_id, state, bot)
    await state.set_state(TakeSG.contact)
    text, markup = await db.get_s("t_ask_contact"), await contact_kb()
    if msg:
        try:
            return await msg.edit_text(text, reply_markup=markup)
        except Exception:
            pass
    await bot.send_message(chat_id, text, reply_markup=markup)


# ---------- контакт (по желанию) ----------
@router.callback_query(TakeSG.contact, F.data.startswith("cn:"))
async def cb_contact_choice(cb: CallbackQuery, state: FSMContext, bot: Bot):
    use_bot = cb.data == "cn:bot" and await contact_mode() == "full"
    await state.update_data(contact="bot" if use_bot else "")
    try:
        await cb.message.delete()
    except Exception:
        pass
    await show_preview(cb.from_user.id, state, bot)
    await cb.answer()


@router.message(TakeSG.contact, F.text)
async def on_contact_input(message: Message, state: FSMContext, bot: Bot):
    link = render.normalize_contact(message.text)
    if not link:
        return await message.answer(
            "пришли @username или ссылку, которая начинается с https:// "
            "или t.me/, либо выбери вариант кнопкой.", reply_markup=await contact_kb())
    await state.update_data(contact=link)
    await show_preview(message.chat.id, state, bot)


async def show_preview(chat_id: int, state: FSMContext, bot: Bot):
    d = await state.get_data()
    take = {k: d.get(k) for k in ("html", "media", "type_tag", "cat_tag", "tags", "contact")}
    text = await render.build_text(take, await render.contact_of(take))
    limit = (1024 if d["media"] else 4096) - 30
    if render.plain_len(text) > limit:
        await state.set_state(TakeSG.content)
        return await render.safe_send(
            bot, chat_id, f"слишком длинный тейк! лимит {render.plain_len(text)} из {limit} символов "
                          "(считая оформление). попробуй сократить и пришли заново")
    await state.set_state(TakeSG.confirm)
    await bot.send_message(chat_id, "так твой тейк будет выглядеть в канале:")
    ids = []
    try:
        msgs = await render.send_take(bot, chat_id, take, text)
        ids = [m.message_id for m in msgs]
    except Exception:
        await bot.send_message(chat_id, "не получилось показать превью, но тейк можно отправить")
    await state.update_data(preview_ids=ids)
    await bot.send_message(chat_id, "все верно?", reply_markup=kb([
        [btn("✅ отправить", "ok")], [btn("✏️ переписать", "rw"), btn("❌ отменить", "x")]]))


@router.callback_query(TakeSG.confirm, F.data == "rw")
async def cb_rewrite(cb: CallbackQuery, state: FSMContext):
    await state.set_state(TakeSG.content)
    await cb.message.edit_text("хорошо, пришли тейк заново")
    await cb.answer()


async def fix_preview(bot: Bot, uid: int, tid: int):
    """В превью подставляем ссылку анонимной связи с номером тейка (нужно для пересылки)."""
    take = await db.get_take(tid)
    ids = json.loads(take.get("preview_msgs") or "[]")
    if not ids or take.get("contact") not in (None, "bot"):
        return
    text = await render.build_text(take, await render.contact_of(take))
    try:
        if json.loads(take["media"] or "[]"):
            await bot.edit_message_caption(chat_id=uid, message_id=ids[0], caption=text)
        else:
            await bot.edit_message_text(text, chat_id=uid, message_id=ids[0])
    except Exception:
        pass


@router.callback_query(TakeSG.confirm, F.data == "ok")
async def cb_ok(cb: CallbackQuery, state: FSMContext, bot: Bot):
    d = await state.get_data()
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    uid, media = cb.from_user.id, json.dumps(d["media"])
    preview = json.dumps(d.get("preview_ids") or [])
    if d.get("edit_id"):
        take = await db.get_take(d["edit_id"])
        if not take or take["user_id"] != uid or take["status"] != "pending":
            return await cb.message.answer("Тейк уже проверен, изменить его нельзя.")
        await moder.delete_mod_msgs(bot, take)
        await db.update_take(take["id"], html=d["html"], media=media, edited=1, ai_note=None,
                             preview_msgs=preview)
        tid = take["id"]
        await cb.message.answer(f"✏️ Тейк #{tid} обновлён и снова на проверке.", reply_markup=edit_kb(tid))
    else:
        tid = await db.create_take(user_id=uid, tags=d.get("tags", ""),
                                   html=d["html"], media=media, contact=d.get("contact", ""),
                                   preview_msgs=preview, status="pending", created=db.now())
        await db.set_last_take(uid, db.now())
        await cb.message.answer((await db.get_s("t_sent")).replace("{id}", str(tid)),
                                reply_markup=edit_kb(tid))
    await fix_preview(bot, uid, tid)
    bg(moder.submit(bot, tid))
    await cb.answer()


@router.callback_query(F.data.startswith("ed:"))
async def cb_edit(cb: CallbackQuery, state: FSMContext):
    take = await db.get_take(int(cb.data[3:]))
    if not take or take["user_id"] != cb.from_user.id or take["status"] != "pending":
        return await cb.answer("тейк уже проверен, изменить его нельзя", show_alert=True)
    await state.clear()
    await state.set_state(TakeSG.content)
    await state.update_data(edit_id=take["id"], type_tag=take["type_tag"], cat_tag=take["cat_tag"],
                            tags=take.get("tags"), contact=take.get("contact"))
    await cb.message.answer("пришли новую версию тейка\n"
                            "хештеги и способ связи останутся такими же", reply_markup=CANCEL)
    await cb.answer()


# ---------- «Написать автору» ----------
@router.message(ContactSG.writing)
async def on_contact(message: Message, state: FSMContext, bot: Bot):
    msgs = await render.gather(message)
    if msgs is None:
        return
    d = await state.get_data()
    await state.clear()
    if await db.is_banned(message.from_user.id):
        return
    reply = kb([[btn("↩️ ответить", f"re:{message.from_user.id}:{d['tid']}")]])
    try:
        await bot.send_message(d["to"], f"✉️ сообщение по тейку #{d['tid']}:")
        if len(msgs) > 1:
            await bot.copy_messages(d["to"], message.chat.id, [m.message_id for m in msgs])
            await bot.send_message(d["to"], "ответить можно кнопкой ниже", reply_markup=reply)
        else:
            await bot.copy_message(d["to"], message.chat.id, message.message_id, reply_markup=reply)
        await message.answer("успешно отправлено! ответ придёт сюда.")
    except Exception:
        await message.answer("не удалось доставить: собеседник заблокировал бота.")


@router.callback_query(F.data.startswith("re:"))
async def cb_reply(cb: CallbackQuery, state: FSMContext):
    _, to, tid = cb.data.split(":")
    await state.clear()
    await state.set_state(ContactSG.writing)
    await state.update_data(to=int(to), tid=int(tid))
    await cb.message.answer("напиши ответ", reply_markup=CANCEL)
    await cb.answer()


# ---------- подсказки ----------
@router.message(StateFilter(TakeSG.tags, TakeSG.contact, TakeSG.confirm))
async def hint_buttons(message: Message):
    await message.answer("выбери вариант кнопками выше или /cancel для отмены")


@router.message()
async def hint_any(message: Message):
    await message.answer("пришли тейк текстом, с фото или альбомом")
