from datetime import UTC, datetime
from itertools import count
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import Chat, Message, Update, User

from resonance_bot.config import Settings
from resonance_bot.db.models import Event
from resonance_bot.handlers import admin_router, navigation_router, user_router
from resonance_bot.middleware import UserSyncMiddleware
from resonance_bot.states import EventCreation, EventEdit, FeedbackComment


@pytest.fixture
async def menu_chat(session_factory, monkeypatch):
    settings = Settings(
        _env_file=None,
        bot_token="123456:TEST",
        superadmin_id=1,
        database_url="sqlite+aiosqlite://",
        main_channel_id="@test",
        community_contact="@organizer",
        bot_username="test_bot",
    )
    dispatcher = Dispatcher()
    dispatcher.message.outer_middleware(UserSyncMiddleware(session_factory))
    for router in (navigation_router, admin_router, user_router):
        monkeypatch.setattr(router, "_parent_router", None)
        dispatcher.include_router(router)
    bot = Bot(settings.bot_token)
    request = AsyncMock(return_value=True)
    monkeypatch.setattr(bot.session, "make_request", request)
    update_ids = count(1)

    def state_for(actor=1):
        return dispatcher.fsm.get_context(bot=bot, chat_id=actor, user_id=actor)

    async def send(text, *, actor=1):
        update_id = next(update_ids)
        message = Message(
            message_id=update_id,
            date=datetime.now(UTC),
            chat=Chat(id=actor, type="private"),
            from_user=User(id=actor, is_bot=False, first_name=f"User {actor}"),
            text=text,
        )
        request.reset_mock()
        await dispatcher.feed_update(
            bot,
            Update(update_id=update_id, message=message),
            settings=settings,
            session_factory=session_factory,
        )
        return [call.args[1] for call in request.await_args_list]

    try:
        yield send, state_for
    finally:
        await dispatcher.fsm.close()
        await bot.session.close()


@pytest.mark.parametrize("wizard", [EventCreation.title, EventEdit.value], ids=["create", "edit"])
async def test_admin_command_clears_active_wizard(menu_chat, wizard):
    send, state_for = menu_chat
    state = state_for()
    await state.set_state(wizard)
    await state.set_data({"title": "Незавершённое действие"})

    [panel] = await send("/admin")

    assert panel.text == "<b>Панель администратора</b>"
    assert panel.reply_markup.keyboard[-1][0].text == "Меню участника"
    assert await state.get_state() is None
    assert await state.get_data() == {}


async def test_denied_admin_command_keeps_state(menu_chat):
    send, state_for = menu_chat
    state = state_for(2)
    await state.set_state(FeedbackComment.text)
    await state.set_data({"registration_id": 12})

    [denial] = await send("/admin", actor=2)

    assert denial.text == "Эта команда доступна только администраторам."
    assert await state.get_state() == FeedbackComment.text.state
    assert await state.get_data() == {"registration_id": 12}


async def test_participant_menu_exits_title_edit_without_renaming_event(
    menu_chat, event_id, session_factory
):
    send, state_for = menu_chat
    state = state_for()
    await state.set_state(EventEdit.value)
    await state.set_data({"event_id": event_id, "field": "title"})
    async with session_factory() as session:
        original_title = (await session.get(Event, event_id)).title

    [menu] = await send("Меню участника")

    assert menu.text == "Меню участника"
    assert menu.reply_markup.keyboard[0][0].text == "Записаться на событие"
    assert await state.get_state() is None
    assert await state.get_data() == {}
    async with session_factory() as session:
        assert (await session.get(Event, event_id)).title == original_title


@pytest.mark.parametrize(
    "wizard", [EventCreation.title, FeedbackComment.text], ids=["admin", "participant"]
)
async def test_start_exits_stale_wizard_and_opens_deep_link(menu_chat, event_id, wizard):
    send, state_for = menu_chat
    state = state_for()
    await state.set_state(wizard)
    await state.set_data({"title": "Незавершённое действие"})

    menu, card = await send(f"/start event_{event_id}")

    assert menu.reply_markup.keyboard[0][0].text == "Записаться на событие"
    assert any(
        button.callback_data == f"event:register:{event_id}"
        for row in card.reply_markup.inline_keyboard
        for button in row
    )
    assert await state.get_state() is None
    assert await state.get_data() == {}


async def test_regular_wizard_input_still_advances_and_cancel_clears_it(menu_chat):
    send, state_for = menu_chat
    state = state_for()
    await state.set_state(EventCreation.title)
    await state.set_data({"publication_target": "main"})

    [prompt] = await send("Новое название")

    assert "Введи текст анонса" in prompt.text
    assert await state.get_state() == EventCreation.description.state
    assert await state.get_data() == {"publication_target": "main", "title": "Новое название"}

    [confirmation] = await send("/cancel")
    assert confirmation.text == "Действие отменено."
    assert await state.get_state() is None
    assert await state.get_data() == {}
