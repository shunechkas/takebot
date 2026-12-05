import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import admin
import db
import moder
import render
import takes
from config import BOT_TOKEN


async def scheduler(bot: Bot):
    while True:
        try:
            await moder.tick(bot)
        except Exception:
            logging.exception("scheduler error")
        await asyncio.sleep(20)


async def main():
    logging.basicConfig(level=logging.INFO)
    await db.init()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                                      link_preview_is_disabled=True))
    render.BOT_USERNAME = (await bot.get_me()).username
    dp = Dispatcher()
    dp.include_routers(admin.router, moder.router, takes.router)
    asyncio.create_task(scheduler(bot))
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
