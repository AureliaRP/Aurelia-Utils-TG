"""Keep the current draft when the user leaves the editor or the bot restarts."""

from aiogram import BaseMiddleware

STEP_PREFIX = "step:"


def step_kb(markup):
    if markup is None:
        return None
    rows = [
        [
            button.model_copy(update={"callback_data": STEP_PREFIX + button.callback_data})
            if button.callback_data else button
            for button in row
        ]
        for row in markup.inline_keyboard
    ]
    return markup.model_copy(update={"inline_keyboard": rows})


async def remember_step(state, sent):
    await state.update_data(wizard_message_id=sent.message_id, wizard_chat_id=sent.chat.id)
    return sent


async def checkpoint(state, db, user_id: int) -> None:
    data = await state.get_data()
    if data.get("type") and data.get("page_data"):
        payload = {
            k: v
            for k, v in data.items()
            if k not in {"flow_message_id", "flow_chat_id", "wizard_message_id", "wizard_chat_id"}
        }
        await db.save_draft(user_id, payload)


async def park_flow(state, user_id, db, cfg=None) -> None:
    await checkpoint(state, db, user_id)
    await state.clear()


async def invalidate_previews(db, cfg, user_id):
    from media import safe_unlink

    for path in await db.clear_previews(user_id):
        safe_unlink(path, cfg.work_dir, "preview_")
    draft = await db.get_draft(user_id)
    if draft:
        safe_unlink(draft.get("preview_path"), cfg.work_dir, "preview_")
        safe_unlink(draft.get("wizard_png"), cfg.work_dir, "preview_")
        draft["preview_path"] = None
        draft["wizard_png"] = None
        await db.save_draft(user_id, draft)


class DraftCheckpointMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        result = await handler(event, data)
        state, db = data.get("state"), data.get("db")
        user = getattr(event, "from_user", None)
        if state and db and user:
            await checkpoint(state, db, user.id)
        return result


class DraftPreviewRecoveryMiddleware(BaseMiddleware):
    """Preview actions keep working after home navigation or an FSM restart."""

    async def __call__(self, handler, event, data):
        callback = getattr(event, "data", "") or ""
        state, db = data.get("state"), data.get("db")
        step = callback.startswith(STEP_PREFIX)
        if step:
            current = await state.get_data() if state else {}
            msg = event.message
            active = (current.get("wizard_chat_id"), current.get("wizard_message_id"))
            if not msg or (msg.chat.id, msg.message_id) != active:
                await event.answer("Эта кнопка от другого шага", show_alert=True)
                return
            callback = callback.removeprefix(STEP_PREFIX)
            event = event.model_copy(update={"data": callback})

        direct = {
            "draft:save",
            "draft:fields",
            "draft:back",
            "draft:export",
            "draft:text",
            "draft:image",
            "draft:theme",
            "draft:wide:0",
            "draft:wide:1",
        }
        is_draft = callback in direct or callback.startswith(
            ("df:", "dc:", "dx:", "fields:d:", "group:d:")
        )
        if callback.startswith("stamp:"):
            parts = callback.split(":")
            is_draft = len(parts) > 2 and parts[2] == "d"
        if callback.startswith("hoi4:"):
            parts = callback.split(":")
            is_draft = len(parts) > 2 and parts[2] == "d"
        step_action = callback in {"compose:finish", "draft:back"} or callback.startswith(
            ("wiz:", "img:", "imgcap:", "pimg:", "dt:", "draft:wide:", "stamp:pick:d:")
        ) or (callback.startswith("hoi4:") and is_draft)
        if not step and state and (step_action or is_draft):
            current = await state.get_data()
        if not step and state and step_action:
            mid = current.get("wizard_message_id")
            msg = event.message
            if mid and (msg.chat.id, msg.message_id) != (current.get("wizard_chat_id"), mid):
                await event.answer("Эта кнопка от другого шага", show_alert=True)
                return
        if is_draft and state and db:
            if not current.get("type"):
                stored = await db.get_draft(event.from_user.id)
                if stored:
                    from states import NewPage

                    await state.set_data(stored)
                    await state.set_state(NewPage.review)
                    current = stored
                else:
                    from ui import home_kb

                    await event.answer()
                    await event.message.answer(
                        'Этот черновик уже закрыт. Сохраненные карточки находятся в разделе "Мои карточки"',
                        reply_markup=home_kb(),
                    )
                    return
            # A stale preview must never edit a different, newer draft.
            previews = current.get("preview_messages") or []
            msg = event.message
            wizard_panel = msg.message_id == current.get("wizard_message_id") and msg.chat.id == current.get("wizard_chat_id")
            if callback in direct and (getattr(msg, "photo", None) or getattr(msg, "document", None)) and not wizard_panel:
                if not any(
                    p.get("chat_id") == msg.chat.id
                    and p.get("message_id") == msg.message_id
                    for p in previews
                ):
                    await event.answer(
                        "Это старый предпросмотр. Открой текущий черновик из меню",
                        show_alert=True,
                    )
                    return
        return await handler(event, data)


async def remember_preview(state, message):
    current = await state.get_data()
    previews = list(current.get("preview_messages") or [])
    item = {"chat_id": message.chat.id, "message_id": message.message_id}
    if item not in previews:
        previews.append(item)
    await state.update_data(preview_messages=previews)
