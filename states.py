from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram.fsm.state import State, StatesGroup

from media import map_images, page_images, safe_unlink

if TYPE_CHECKING:
    from aiogram.fsm.context import FSMContext

    from config import Config
    from db import Db


class StampDocument(StatesGroup):
    wait = State()
    position = State()


class StampFontUpload(StatesGroup):
    wait = State()


class FontUpload(StatesGroup):
    wait = State()


class FontSearch(StatesGroup):
    wait = State()


class Navigation(StatesGroup):
    paste = State()
    search = State()


class NewPage(StatesGroup):
    field = State()
    image = State()
    image_caption = State()
    map_image = State()
    map_caption = State()
    battle_text = State()
    battle_flag = State()
    theme = State()
    review = State()
    edit_value = State()
    custom_name = State()
    custom_value = State()
    section = State()
    quick = State()
    battle_text = State()
    battle_flag = State()


class EditPage(StatesGroup):
    value = State()
    custom_name = State()
    custom_value = State()
    section = State()
    image = State()
    image_caption = State()
    map_image = State()
    map_caption = State()
    battle_text = State()
    battle_flag = State()


async def clear_flow(state: FSMContext, user_id: int, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    safe_unlink(d.get("preview_path"), cfg.work_dir, "preview_")
    safe_unlink(d.get("wizard_png"), cfg.work_dir, "preview_")
    data = d.get("page_data") or {}
    for path in list(page_images(data)) + list(map_images(data)):
        if await db.drop_unattached_media(path, user_id):
            safe_unlink(path, cfg.work_dir, "media_")
    await state.clear()
