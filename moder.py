import asyncio
import html
import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message, ReplyParameters

import ai
import db
import render
from config import CHANNEL_ID, MOD_GROUP_ID, MOD_TOPIC_ID, OWNER_ID
from render import btn, kb

router = Router()
MSK = ZoneInfo("Europe/Moscow")
AI_NAME = "🤖 ИИ"
_lock = asyncio.Lock()

STATUS = {
    "pending": "⏳ Ждёт решения",
    "approved": "✅ Принят, в очереди",
    "rejected": "❌ Отклонён",
    "published": "📢 Опубликован",
    "cancelled": "🗑 Снят с очереди",
    "failed": "⚠️ Ошибка публикации",
}


def who(u) -> str:
    return u.full_name + (f" (@{u.username})" if u.username else "")


def thread_kw() -> dict:
    return {"message_thread_id": MOD_TOPIC_ID} if MOD_TOPIC_ID else {}


async def is_staff(uid) -> bool:
    return uid == OWNER_ID or await db.is_mod(uid)


async def reasons_list():
    return [r.strip() for r in (await db.get_s("reject_reasons")).split("\n") if r.strip()]


async def ctrl_text(take) -> str:
    u = await db.get_user(take["user_id"])
    name = html.escape(u["name"] or "?") if u else "?"
    uname = f"@{u['username']}" if u and u["username"] else "без username"
    lines = [f"🆕 <b>Тейк #{take['id']}</b>"]
    if take["edited"]:
        lines.append("✏️ <i>изменён автором</i>")
    lines += [f"👤 {name} ({uname}, <code>{take['user_id']}</code>)",
              f"🏷 {render.tags_line(take)}"]
    c = take.get("contact")
    if c in (None, "bot"):
        lines.append("📇 Контакт: анонимно через бота")
    elif c:
        lines.append(f"📇 Контакт: {html.escape(c)}")
    else:
        lines.append("📇 Контакт: не указан")
    if take["ai_note"]:
        lines.append(f"🤖 ИИ: {html.escape(take['ai_note'])}")
    lines.append(f"📌 {STATUS.get(take['status'], take['status'])}")
    if take["decided_by"]:
        lines.append(f"👮 {html.escape(take['decided_by'])}")
    if take["reason"]:
        lines.append(f"💬 Причина: {html.escape(take['reason'])}")
    return "\n".join(lines)


def ctrl_kb(take):
    s, i = take["status"], take["id"]
    row = []
    if s in ("pending", "rejected", "failed", "cancelled"):
        row.append(btn("✅ Принять" if s == "pending" else "✅ Всё-таки принять", f"mA:{i}"))
    if s in ("pending", "approved"):
        row.append(btn("❌ Отклонить", f"mR:{i}"))
    rows = [row] if row else []
    rows.append([btn("🚫 Бан автора", f"mB:{i}")])
    return kb(rows)


async def refresh_ctrl(bot: Bot, take):
    if not take or not take["ctrl_msg"]:
        return
    try:
        await bot.edit_message_text(await ctrl_text(take), chat_id=MOD_GROUP_ID,
                                    message_id=take["ctrl_msg"], reply_markup=ctrl_kb(take))
    except Exception:
        pass


async def delete_mod_msgs(bot: Bot, take):
    for mid in json.loads(take["mod_msgs"] or "[]"):
        try:
            await bot.delete_message(MOD_GROUP_ID, mid)
        except Exception:
            pass


async def submit(bot: Bot, tid: int):
    """ИИ-проверка. Уверенные решения ИИ принимает сам, спорные идут в группу модерации."""
    try:
        take = await db.get_take(tid)
        mode = await db.get_s("ai_mode")
        verdict = None
        if mode != "off":
            plain = (f"{render.tags_line(take)}\n"
                     f"Контакт автора: {take.get('contact') or 'не указан'}\n"
                     f"{render.to_plain(take['html'])}")
            verdict = await ai.check(plain, bool(json.loads(take["media"])), await db.get_s("ai_rules"))
            note = f"{verdict['decision']} — {verdict.get('reason', '')}" if verdict else "не ответил"
            await db.update_take(tid, ai_note=note)
            take = await db.get_take(tid)

        # ИИ уверен: решает сам, в группу ничего не уходит
        if mode == "auto" and verdict and verdict["decision"] in ("approve", "reject"):
            approve = verdict["decision"] == "approve"
            await decide(bot, tid, approve, AI_NAME, None if approve else verdict.get("reason"))
            if await db.get_s("ai_log"):
                take = await db.get_take(tid)
                ctrl = await bot.send_message(MOD_GROUP_ID, await ctrl_text(take),
                                              reply_markup=ctrl_kb(take), **thread_kw())
                await db.update_take(tid, ctrl_msg=ctrl.message_id,
                                     mod_msgs=json.dumps([ctrl.message_id]))
            return

        # ИИ сомневается, выключен или не ответил: тейк идёт людям
        content = await render.send_take(bot, MOD_GROUP_ID, take, await render.build_text(take),
                                         thread=MOD_TOPIC_ID)
        ctrl = await bot.send_message(MOD_GROUP_ID, await ctrl_text(take), reply_markup=ctrl_kb(take),
                                      reply_parameters=ReplyParameters(message_id=content[0].message_id),
                                      **thread_kw())
        await db.update_take(tid, ctrl_msg=ctrl.message_id,
                             mod_msgs=json.dumps([m.message_id for m in content] + [ctrl.message_id]))
    except Exception as e:
        logging.exception("submit failed")
        await render.safe_send(bot, OWNER_ID, f"⚠️ Тейк #{tid} не удалось обработать: "
                                              f"{html.escape(str(e))}")


async def decide(bot: Bot, tid: int, approve: bool, by: str, reason: str | None = None) -> bool:
    take = await db.get_take(tid)
    new = "approved" if approve else "rejected"
    if not take or take["status"] in ("published", new):
        return False
    await db.update_take(tid, status=new, decided=db.now(), decided_by=by,
                         reason=None if approve else reason)
    if not approve:
        await db.set_last_take(take["user_id"], 0)  # после отказа можно сразу прислать исправленный
    key = "t_accepted" if approve else "t_rejected"
    text = (await db.get_s(key)).replace("{id}", str(tid)).replace(
        "{reason}", html.escape(reason or "не указана"))
    await render.safe_send(bot, take["user_id"], text)
    await refresh_ctrl(bot, await db.get_take(tid))
    return True


# ---------- кнопки в группе модерации ----------
@router.message(Command("id"))
async def cmd_id(message: Message):
    text = f"ID этого чата: <code>{message.chat.id}</code>"
    if message.is_topic_message:
        text += f"\nID этой темы: <code>{message.message_thread_id}</code>"
    await message.reply(text)


@router.callback_query(F.data.startswith("mA:"))
async def cb_accept(cb: CallbackQuery, bot: Bot):
    if not await is_staff(cb.from_user.id):
        return await cb.answer("Нет прав", show_alert=True)
    ok = await decide(bot, int(cb.data[3:]), True, who(cb.from_user))
    await cb.answer("Принято ✅" if ok else "Уже обработан")


@router.callback_query(F.data.startswith("mR:"))
async def cb_reject_menu(cb: CallbackQuery):
    if not await is_staff(cb.from_user.id):
        return await cb.answer("Нет прав", show_alert=True)
    tid = int(cb.data[3:])
    rows = [[btn(r[:50], f"rr:{tid}:{i}")] for i, r in enumerate(await reasons_list())]
    rows.append([btn("Без причины", f"rr:{tid}:-1"), btn("↩️ Назад", f"mK:{tid}")])
    await cb.message.edit_reply_markup(reply_markup=kb(rows))
    await cb.answer()


@router.callback_query(F.data.startswith("rr:"))
async def cb_reject(cb: CallbackQuery, bot: Bot):
    if not await is_staff(cb.from_user.id):
        return await cb.answer("Нет прав", show_alert=True)
    _, tid, idx = cb.data.split(":")
    reasons, i = await reasons_list(), int(idx)
    reason = reasons[i] if 0 <= i < len(reasons) else None
    ok = await decide(bot, int(tid), False, who(cb.from_user), reason)
    if not ok:
        await refresh_ctrl(bot, await db.get_take(int(tid)))
    await cb.answer("Отклонено ❌" if ok else "Уже обработан")


@router.callback_query(F.data.startswith("mK:"))
async def cb_back(cb: CallbackQuery, bot: Bot):
    await refresh_ctrl(bot, await db.get_take(int(cb.data[3:])))
    await cb.answer()


@router.callback_query(F.data.startswith("mB:"))
async def cb_ban(cb: CallbackQuery, bot: Bot):
    if cb.from_user.id != OWNER_ID:
        return await cb.answer("Банить может только владелец", show_alert=True)
    tid = int(cb.data[3:])
    take = await db.get_take(tid)
    await db.set_ban(take["user_id"], True)
    if take["status"] in ("pending", "approved"):
        await decide(bot, tid, False, who(cb.from_user), "блокировка автора")
    await cb.answer("🚫 Автор забанен", show_alert=True)


# ---------- публикация ----------
def in_window(start: str, end: str) -> bool:
    t = datetime.now(MSK).strftime("%H:%M")
    if start == end:
        return True
    if start < end:
        return start <= t < end
    return t >= start or t < end  # окно через полночь, например 22:00-02:00


async def publish(bot: Bot, take) -> bool:
    tid = take["id"]
    msgs = None
    ids = json.loads(take.get("preview_msgs") or "[]")
    if ids and await db.get_s("forward_mode"):
        try:
            msgs = await bot.forward_messages(CHANNEL_ID, take["user_id"], ids)
        except Exception:
            logging.warning("Тейк #%s: переслать не вышло, публикую обычным способом", tid)
            msgs = None
    if not msgs:
        album = len(json.loads(take["media"] or "[]")) > 1
        contact = await render.contact_of(take)
        text = await render.build_text(take, contact if album else None)
        markup = kb([[btn(contact[1], url=contact[0])]]) if contact and not album else None
        try:
            msgs = await render.send_take(bot, CHANNEL_ID, take, text, markup)
        except Exception as e:
            logging.exception("publish failed")
            await db.update_take(tid, status="failed")
            await refresh_ctrl(bot, await db.get_take(tid))
            await render.safe_send(bot, OWNER_ID, f"⚠️ Не удалось опубликовать тейк #{tid}: {html.escape(str(e))}")
            return False
    await db.update_take(tid, status="published", published=db.now(), channel_msg=msgs[0].message_id)
    await db.set_s("last_post_at", db.now())
    text = (await db.get_s("t_published")).replace("{id}", str(tid)).replace(
        "{link}", render.post_link(msgs[0].message_id))
    await render.safe_send(bot, take["user_id"], text)
    await refresh_ctrl(bot, await db.get_take(tid))
    return True


async def tick(bot: Bot, force: bool = False) -> bool:
    async with _lock:
        if not force:
            if await db.get_s("paused"):
                return False
            until = await db.get_s("pause_until") or 0
            if until:
                if time.time() < until:
                    return False
                await db.set_s("pause_until", 0)
                await render.safe_send(bot, OWNER_ID, "▶️ Пауза закончилась, тейки снова "
                                                      "публикуются по расписанию.")
            if not in_window(await db.get_s("sched_start"), await db.get_s("sched_end")):
                return False
            if time.time() - await db.get_s("last_post_at") < await db.get_s("cooldown_min") * 60:
                return False
        take = await db.next_approved()
        if not take:
            return False
        return await publish(bot, take)
