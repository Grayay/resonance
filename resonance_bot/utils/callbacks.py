from __future__ import annotations

import logging
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery

logger = logging.getLogger(__name__)


def is_stale_callback_error(error: Exception) -> bool:
    if not isinstance(error, TelegramBadRequest):
        return False
    message = error.message.casefold()
    return any(
        reason in message
        for reason in ("query is too old", "response timeout expired", "query id is invalid")
    )


async def answer_callback(callback: CallbackQuery, *args: Any, **kwargs: Any) -> None:
    try:
        await callback.answer(*args, **kwargs)
    except TelegramBadRequest as error:
        if not is_stale_callback_error(error):
            raise
        logger.info("Telegram rejected an expired or invalid callback acknowledgement")
