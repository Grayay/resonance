from __future__ import annotations

import asyncio
import contextlib
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, ErrorEvent

from resonance_bot.config import get_settings
from resonance_bot.db import build_engine, build_session_factory
from resonance_bot.handlers import admin_router, navigation_router, user_router
from resonance_bot.middleware import UserSyncMiddleware
from resonance_bot.scheduler import PersistentScheduler
from resonance_bot.services.notifications import NotificationService
from resonance_bot.services.registration import RegistrationService
from resonance_bot.utils.callbacks import answer_callback, is_stale_callback_error

logger = logging.getLogger(__name__)


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )


async def handle_error(event: ErrorEvent) -> bool:
    update = event.update
    if update.callback_query and is_stale_callback_error(event.exception):
        logger.info("Skipped error reply for an expired or invalid callback")
        return True
    logger.exception("Unhandled update error", exc_info=event.exception)
    try:
        if update.message:
            await update.message.answer("Что-то пошло не так. Попробуй ещё раз чуть позже.")
        elif update.callback_query:
            await answer_callback(update.callback_query, "Произошла ошибка", show_alert=True)
    except Exception:
        logger.exception("Could not report error to user")
    return True


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    bot = Bot(
        settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
    registration_service = RegistrationService(
        session_factory, offer_ttl_minutes=settings.waitlist_offer_ttl_minutes
    )
    notifications = NotificationService(bot, session_factory, settings)
    scheduler = PersistentScheduler(
        bot,
        session_factory,
        settings,
        registration_service,
        notifications,
    )
    dispatcher = Dispatcher()
    middleware = UserSyncMiddleware(session_factory)
    dispatcher.message.outer_middleware(middleware)
    dispatcher.callback_query.outer_middleware(middleware)
    # Match explicit navigation before admin wizard handlers accept free-form text.
    dispatcher.include_routers(navigation_router, admin_router, user_router)
    dispatcher.error.register(handle_error)

    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Меню участника"),
            BotCommand(command="admin", description="Панель администратора"),
        ]
    )
    scheduler_task = asyncio.create_task(scheduler.run(), name="persistent-scheduler")
    try:
        await dispatcher.start_polling(
            bot,
            settings=settings,
            session_factory=session_factory,
            registration_service=registration_service,
            notifications=notifications,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        scheduler.stop()
        scheduler_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await scheduler_task
        await bot.session.close()
        await engine.dispose()


def main() -> None:
    try:
        asyncio.run(run())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")


if __name__ == "__main__":
    main()

