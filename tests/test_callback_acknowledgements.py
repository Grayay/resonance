from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery

from resonance_bot.config import Settings
from resonance_bot.db.models import Event, EventStatus
from resonance_bot.handlers import admin
from resonance_bot.main import handle_error
from resonance_bot.services.notifications import NotificationService
from resonance_bot.utils.callbacks import answer_callback

EXPIRED_QUERY = "Bad Request: query is too old and response timeout expired or query ID is invalid"


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        bot_token="123456:TEST",
        superadmin_id=1,
        database_url="sqlite+aiosqlite://",
        main_channel_id="@test",
        community_contact="@organizer",
        bot_username="test_bot",
    )


def bad_request(message=EXPIRED_QUERY):
    method = AnswerCallbackQuery(callback_query_id="callback")
    return TelegramBadRequest(method=method, message=message)


def make_callback(data, *, stale=False):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=1),
        answer=AsyncMock(side_effect=bad_request() if stale else None),
        message=SimpleNamespace(answer=AsyncMock(), edit_reply_markup=AsyncMock()),
    )


@pytest.mark.parametrize("stale", [False, True], ids=["fresh", "stale"])
async def test_cancel_prompt_is_sent_even_if_acknowledgement_expires(
    stale, event_id, session_factory, settings
):
    callback = make_callback(f"admin:event:{event_id}:cancel", stale=stale)

    await admin.admin_ask_cancel_event(callback, session_factory, settings)

    callback.answer.assert_awaited_once_with()
    callback.message.answer.assert_awaited_once()
    prompt = callback.message.answer.call_args
    assert prompt.args[0].startswith("Точно отменить мероприятие?")
    assert [row[0].callback_data for row in prompt.kwargs["reply_markup"].inline_keyboard] == [
        f"admin:cancelconfirm:{event_id}",
        "admin:cancelabort",
    ]


@pytest.mark.parametrize("stale", [False, True], ids=["fresh", "stale"])
async def test_confirm_cancellation_attempts_acknowledgement_before_db_and_notifications(
    stale, event_id, session_factory, settings
):
    callback = make_callback(f"admin:cancelconfirm:{event_id}")
    notifications = AsyncMock(spec=NotificationService)
    notifications.event_participant_ids.return_value = [2]

    async def acknowledge():
        async with session_factory() as session:
            assert (await session.get(Event, event_id)).status == EventStatus.REGISTRATION_OPEN
        notifications.event_participant_ids.assert_not_awaited()
        notifications.broadcast.assert_not_awaited()
        if stale:
            raise bad_request()

    callback.answer.side_effect = acknowledge
    await admin.admin_cancel_event(callback, session_factory, settings, notifications)

    callback.answer.assert_awaited_once_with()
    async with session_factory() as session:
        assert (await session.get(Event, event_id)).status == EventStatus.CANCELLED
    notifications.event_participant_ids.assert_awaited_once_with(event_id)
    notifications.broadcast.assert_awaited_once()
    notifications.disable_channel_registration.assert_awaited_once_with(event_id)
    callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
    callback.message.answer.assert_awaited_once_with("Мероприятие отменено, участники уведомлены.")


async def test_abort_removes_confirmation_buttons_even_if_acknowledgement_expires():
    callback = make_callback("admin:cancelabort", stale=True)

    await admin.admin_abort_cancel_event(callback)

    callback.answer.assert_awaited_once_with("Отмена не выполнена")
    callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)


async def test_missing_event_is_reported_by_message_after_single_acknowledgement(
    session_factory, settings
):
    callback = make_callback("admin:cancelconfirm:42", stale=True)
    notifications = AsyncMock(spec=NotificationService)

    await admin.admin_cancel_event(callback, session_factory, settings, notifications)

    callback.answer.assert_awaited_once_with()
    callback.message.answer.assert_awaited_once_with("Мероприятие не найдено.")
    notifications.broadcast.assert_not_awaited()


async def test_unauthorized_cancellation_attempts_only_permission_alert(
    event_id, session_factory, settings
):
    callback = make_callback(f"admin:cancelconfirm:{event_id}", stale=True)
    callback.from_user.id = 2
    notifications = AsyncMock(spec=NotificationService)

    await admin.admin_cancel_event(callback, session_factory, settings, notifications)

    callback.answer.assert_awaited_once_with("Недостаточно прав", show_alert=True)
    callback.message.answer.assert_not_awaited()
    notifications.broadcast.assert_not_awaited()
    async with session_factory() as session:
        assert (await session.get(Event, event_id)).status == EventStatus.REGISTRATION_OPEN


@pytest.mark.parametrize(
    "message", ["query is too old", "response timeout expired", "query ID is invalid"]
)
async def test_answer_callback_logs_recognized_stale_errors(message, caplog):
    callback = make_callback("admin:cancelabort")
    callback.answer.side_effect = bad_request(message)

    with caplog.at_level(logging.INFO, logger="resonance_bot.utils.callbacks"):
        await answer_callback(callback, "Ответ", show_alert=True)

    callback.answer.assert_awaited_once_with("Ответ", show_alert=True)
    assert "expired or invalid callback acknowledgement" in caplog.text


async def test_answer_callback_reraises_unrelated_bad_requests():
    callback = make_callback("admin:cancelabort")
    error = bad_request("Bad Request: MESSAGE_TOO_LONG")
    callback.answer.side_effect = error

    with pytest.raises(TelegramBadRequest) as raised:
        await answer_callback(callback)

    assert raised.value is error


@pytest.mark.parametrize("stale", [False, True], ids=["unrelated-error", "expired-query"])
async def test_error_handler_does_not_retry_expired_callbacks(stale):
    callback = make_callback("admin:cancelabort", stale=stale)
    error = bad_request() if stale else bad_request("Bad Request: MESSAGE_TOO_LONG")
    event = SimpleNamespace(
        update=SimpleNamespace(message=None, callback_query=callback), exception=error
    )

    assert await handle_error(event) is True

    if stale:
        callback.answer.assert_not_awaited()
    else:
        callback.answer.assert_awaited_once_with("Произошла ошибка", show_alert=True)
    callback.message.answer.assert_not_awaited()
