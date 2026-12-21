import asyncio
import html
import json
import logging
import re

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup, InputMediaDocument,
                           InputMediaPhoto, InputMediaVideo, Message)

import db
from config import CHANNEL_ID, CHANNEL_LINK, OWNER_ID

BOT_USERNAME = ""

_TG_EMOJI = re.compile(r'<tg-emoji emoji-id="[^"]*">(.*?)</tg-emoji>', re.S)
_TAG = re.compile(r"<[^>]+>")
_albums: dict[str, list[Message]] = {}


def btn(text, data=None, url=None):
    if url:
        return InlineKeyboardButton(text=text, url=url)
    return InlineKeyboardButton(text=text, callback_data=data)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def strip_custom_emoji(s: str) -> str:
    """Премиум-эмодзи -> обычные эмодзи-аналоги."""
    return _TG_EMOJI.sub(r"\1", s)


def to_plain(s: str) -> str:
    return html.unescape(_TAG.sub("", s or ""))


def plain_len(s: str) -> int:
    return len(to_plain(s).encode("utf-16-le")) // 2


async def gather(message: Message):
    """Склеивает альбом. Первое сообщение получает весь список, остальные — None."""
    gid = message.media_group_id
    if not gid:
        return [message]
    bucket = _albums.setdefault(gid, [])
    bucket.append(message)
    if len(bucket) > 1:
        return None
    await asyncio.sleep(1.5)
    return sorted(_albums.pop(gid), key=lambda m: m.message_id)


def extract_media(m: Message):
    if m.photo:
        return {"type": "photo", "file_id": m.photo[-1].file_id}
    if m.video:
        return {"type": "video", "file_id": m.video.file_id}
    if m.animation:
        return {"type": "animation", "file_id": m.animation.file_id}
    if m.document:
        return {"type": "document", "file_id": m.document.file_id}
    return None


def tags_line(take: dict) -> str:
    """Новые тейки хранят все хештеги в поле tags, старые — в type_tag и cat_tag."""
    if take.get("tags") is not None:
        return take["tags"]
    return f"{take.get('type_tag') or ''} {take.get('cat_tag') or ''}".strip()


async def build_text(take: dict, contact: tuple | None = None) -> str:
    parts = [await db.get_s("header"), take["html"], tags_line(take), await db.get_s("footer")]
    if contact:
        link, label = contact
        parts.append(f'<a href="{html.escape(link, quote=True)}">{html.escape(label)}</a>')
    return "\n\n".join(p for p in parts if p and p.strip())


def normalize_contact(raw: str) -> str | None:
    """@username или ссылка -> ссылка. Не похоже на контакт -> None."""
    raw = raw.strip()
    if re.fullmatch(r"@[A-Za-z0-9_]{4,32}", raw):
        return f"https://t.me/{raw[1:]}"
    if re.fullmatch(r"(t\.me|telegram\.me)/\S+", raw):
        return "https://" + raw
    if re.fullmatch(r"https?://[^\s\"<>]+", raw):
        return raw
    return None


async def contact_of(take: dict):
    """(ссылка, текст кнопки) или None, если автор не оставил контакт."""
    c = take.get("contact")
    if c == "":
        return None
    if c is None or c == "bot":
        start = f"?start=c{take['id']}" if take.get("id") else ""
        return f"https://t.me/{BOT_USERNAME}{start}", await db.get_s("contact_btn")
    return c, await db.get_s("contact_link_btn")


async def send_take(bot: Bot, chat_id: int, take: dict, text: str, markup=None, thread=None):
    media = take["media"]
    if isinstance(media, str):
        media = json.loads(media or "[]")
    kw = {"message_thread_id": thread} if thread else {}

    async def _send(t):
        if not media:
            return [await bot.send_message(chat_id, t, reply_markup=markup, **kw)]
        if len(media) == 1:
            x = media[0]
            sender = {"photo": bot.send_photo, "video": bot.send_video,
                      "animation": bot.send_animation, "document": bot.send_document}[x["type"]]
            return [await sender(chat_id, x["file_id"], caption=t, reply_markup=markup, **kw)]
        kinds = {"photo": InputMediaPhoto, "video": InputMediaVideo, "document": InputMediaDocument}
        group = [kinds[x["type"]](media=x["file_id"], caption=t if i == 0 else None)
                 for i, x in enumerate(media)]
        return await bot.send_media_group(chat_id, group, **kw)

    try:
        return await _send(text)
    except TelegramBadRequest:
        if "<tg-emoji" not in text:
            raise
        return await _send(strip_custom_emoji(text))  # канал без премиум-эмодзи


async def safe_send(bot: Bot, chat_id: int, text: str, markup=None):
    if not text or not text.strip():
        if not markup:
            return None
        text = "👌"
    try:
        return await bot.send_message(chat_id, text, reply_markup=markup)
    except TelegramForbiddenError:
        return None
    except TelegramBadRequest:
        try:
            return await bot.send_message(chat_id, strip_custom_emoji(text), reply_markup=markup)
        except Exception:
            logging.exception("safe_send failed")
            return None


async def is_subscribed(bot: Bot, uid: int) -> bool:
    if uid == OWNER_ID:
        return True
    try:
        m = await bot.get_chat_member(CHANNEL_ID, uid)
    except Exception:
        logging.warning("Не удалось проверить подписку: бот точно админ в канале?")
        return True
    return m.status in ("creator", "administrator", "member") or \
        (m.status == "restricted" and getattr(m, "is_member", False))


def post_link(msg_id: int) -> str:
    if "t.me/+" not in CHANNEL_LINK and "joinchat" not in CHANNEL_LINK:
        return f"{CHANNEL_LINK.rstrip('/')}/{msg_id}"
    cid = str(CHANNEL_ID)
    return f"https://t.me/c/{cid[4:] if cid.startswith('-100') else cid.lstrip('-')}/{msg_id}"
