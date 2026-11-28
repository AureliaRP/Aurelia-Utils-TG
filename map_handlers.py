from __future__ import annotations

import asyncio
from contextlib import suppress
from hashlib import blake2b
from html import escape
from secrets import randbelow

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message

from db import Db
from drafts import park_flow
from map_generator import SIZES, render_map
from ui import ib

router = Router(name="maps")
map_lock = asyncio.Lock()
POLYUSA = {
    "none": ("Без полярных", False, False),
    "north": ("Северный", True, False),
    "south": ("Южный", False, True),
    "both": ("Оба", True, True),
}


class MapSetup(StatesGroup):
    options = State()
    seed = State()


def novyi_sid() -> str:
    return str(100_000_000 + randbelow(900_000_000))


def opisanie(sid: str, width: int, pole: str) -> str:
    return f"{width} × {width // 2} PNG\n{POLYUSA[pole][0]}\nСид <code>{escape(sid)}</code>"


async def show_map_options(msg: Message, state: FSMContext) -> None:
    d = await state.get_data()
    sid, width, pole = d["map_seed"], d["map_width"], d["map_pole"]
    sizes = [
        ib(("✓ " if w == width else "") + f"{w // 1024}К", f"maps:size:{w}")
        for w in SIZES
    ]
    poles = [
        ib(("✓ " if key == pole else "") + value[0], f"maps:pole:{key}")
        for key, value in POLYUSA.items()
    ]
    markup = InlineKeyboardMarkup(inline_keyboard=[
        sizes,
        poles[:2],
        poles[2:],
        [ib("Свой сид", "maps:seed"), ib("Другой сид", "maps:random")],
        [ib("Сгенерировать", "maps:render")],
        [ib("В меню", "menu:home")],
    ])
    sent = await msg.answer(
        "<b>Карта с нуля</b>\n\n" + opisanie(sid, width, pole),
        reply_markup=markup, parse_mode="HTML",
    )
    await state.set_state(MapSetup.options)
    await state.update_data(map_message_id=sent.message_id, map_chat_id=sent.chat.id)


@router.message(Command("maps"))
@router.callback_query(F.data == "maps:open")
async def open_maps(target: Message | CallbackQuery, state: FSMContext, db: Db) -> None:
    if isinstance(target, CallbackQuery):
        await target.answer()
        msg = target.message
    else:
        msg = target
    await park_flow(state, target.from_user.id, db)
    await state.set_data(dict(map_seed=novyi_sid(), map_width=SIZES[0], map_pole="none"))
    await show_map_options(msg, state)


@router.callback_query(MapSetup.seed, F.data == "maps:options")
async def seed_back(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    await show_map_options(q.message, state)


@router.message(MapSetup.seed, F.text, ~F.text.startswith("/"))
async def set_seed(msg: Message, state: FSMContext) -> None:
    sid = msg.text.strip()
    if not sid or len(sid) > 48 or not sid.isprintable():
        await msg.answer("Пришли сид в 1 строку, до 48 знаков")
        return
    await state.update_data(map_seed=sid)
    await show_map_options(msg, state)


@router.callback_query(MapSetup.options, F.data.startswith("maps:"))
async def options(q: CallbackQuery, state: FSMContext) -> None:
    d = await state.get_data()
    if (q.message.chat.id, q.message.message_id) != (d["map_chat_id"], d["map_message_id"]):
        await q.answer("Выбери на последнем экране", show_alert=True)
        return

    _, action, *args = q.data.split(":")
    if action == "render":
        if map_lock.locked():
            await q.answer("Сейчас собирается другая карта. Нажми еще раз через пару секунд", show_alert=True)
            return
        async with map_lock:
            await q.answer()
            await sdelat_kartu(q.message, state, d)
        return

    await q.answer()
    if action == "seed":
        await q.message.answer(
            "Пришли число или слово. Тот же сид повторит карту",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[ib("Назад", "maps:options")]]),
        )
        await state.set_state(MapSetup.seed)
        return
    if action == "size" and args and args[0] in {str(w) for w in SIZES}:
        await state.update_data(map_width=int(args[0]))
    elif action == "pole" and args and args[0] in POLYUSA:
        await state.update_data(map_pole=args[0])
    elif action == "random":
        await state.update_data(map_seed=novyi_sid())
    await show_map_options(q.message, state)


async def sdelat_kartu(msg: Message, state: FSMContext, d: dict) -> None:
    sid, width, pole = d["map_seed"], d["map_width"], d["map_pole"]
    _, north, south = POLYUSA[pole]
    wait = await msg.answer("Рисую берега")
    try:
        preview, png = await asyncio.to_thread(render_map, sid, width, north=north, south=south)
        short = blake2b(sid.encode("utf-8"), digest_size=4).hexdigest()
        await msg.answer_photo(
            BufferedInputFile(preview, filename="map.jpg"),
            caption=opisanie(sid, width, pole), parse_mode="HTML",
        )
        sent = await msg.answer_document(
            BufferedInputFile(png, filename=f"map_{width}_{short}.png"),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [ib("Настройки карты", "maps:options"), ib("Другой сид", "maps:random")],
                [ib("В меню", "menu:home")],
            ]),
        )
        await state.update_data(map_message_id=sent.message_id, map_chat_id=sent.chat.id)
    finally:
        with suppress(TelegramBadRequest):
            await wait.delete()


@router.callback_query(F.data.startswith("maps:"))
async def expired(q: CallbackQuery) -> None:
    await q.answer("Открой генератор карт из меню", show_alert=True)
