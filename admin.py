from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from aiogram import Router
from aiogram.filters import BaseFilter, Command
from aiogram.types import CallbackQuery, Message, TelegramObject

from config import Config

log = logging.getLogger(__name__)
router = Router(name="admin")

def admin_ids() -> set[int]:
    parts = os.getenv("ADMIN_IDS", "").replace(";", ",").split(",")
    return {int(part) for part in map(str.strip, parts) if part.isdecimal()}


def is_admin(user_id: int | None) -> bool:
    return user_id is not None and int(user_id) in admin_ids()


class AdminFilter(BaseFilter):
    async def __call__(self, event: TelegramObject) -> bool:
        user = getattr(event, "from_user", None)
        if user is None and hasattr(event, "message"):
            user = getattr(event.message, "from_user", None)
        return is_admin(getattr(user, "id", None))


def _state_path(cfg: Config) -> Path:
    return Path(cfg.work_dir).resolve() / "bot_runtime_state.json"


def get_maintenance(cfg: Config) -> bool:
    return bool(_read_state(_state_path(cfg)).get("maintenance", False))


def _read_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def set_maintenance(cfg: Config, on: bool) -> None:
    path = _state_path(cfg)
    state = _read_state(path)
    state["maintenance"] = on
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
    tmp.replace(path)


@router.message(Command("admin"), AdminFilter())
async def admin_help(msg: Message) -> None:
    await msg.answer(
        "Команды администратора\n\n"
        "/maint - статус техработ\n"
        "/maint_on - включить техработы\n"
        "/maint_off - выключить\n"
        "/admin - эта справка"
    )


@router.message(Command("maint"), AdminFilter())
async def maint_status(msg: Message, cfg: Config) -> None:
    on = get_maintenance(cfg)
    await msg.answer(f"Техработы: {'вкл' if on else 'выкл'}")


@router.message(Command("maint_on"), AdminFilter())
async def maint_on(msg: Message, cfg: Config) -> None:
    set_maintenance(cfg, True)
    log.warning("Maintenance ON by admin %s", msg.from_user.id if msg.from_user else "?")
    await msg.answer("Техработы включены")


@router.message(Command("maint_off"), AdminFilter())
async def maint_off(msg: Message, cfg: Config) -> None:
    set_maintenance(cfg, False)
    log.warning("Maintenance OFF by admin %s", msg.from_user.id if msg.from_user else "?")
    await msg.answer("Техработы выключены")

async def maintenance_middleware(handler, event, data):
    cfg: Config | None = data.get("cfg")
    if cfg is None or not get_maintenance(cfg):
        return await handler(event, data)

    user = getattr(event, "from_user", None)
    uid = getattr(user, "id", None)
    if is_admin(uid):
        return await handler(event, data)

    text = "Бот на техработах\nЗайди позже"
    try:
        if isinstance(event, CallbackQuery):
            await event.answer("техработы", show_alert=True)
            if event.message:
                await event.message.answer(text)
        elif isinstance(event, Message):
            await event.answer(text)
    except Exception:
        log.exception("maintenance reply failed")
    return None
