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
from map_generator import MAX_CONTINENTS, MAX_ISLANDS, MAX_LAKES, MAX_RIVERS, SIZES, MapCounts, render_map_png, render_map_preview
from ui import ib

router = Router(name="maps")
map_lock = asyncio.Lock()
POLYUSA = {
    "none": ("Без полярных", False, False),
    "north": ("Северный", True, False),
    "south": ("Южный", False, True),
    "both": ("Оба", True, True),
}
STEPS = (
    ("width", "Размер PNG", "Выбери разрешение для скачивания"),
    ("seed", "Сид", "Пришли число или слово в 1 строку. Тот же сид с теми же настройками повторит карту"),
    ("continents", "Материки", "Выбери число отдельных материков без учета полярных"),
    ("islands", "Острова", "Сколько островов добавить вдоль берегов и в архипелагах?"),
    ("lakes", "Озера", "Сколько озер добавить внутри материков?"),
    ("pole", "Полярные материки", "Выбери, у каких полюсов будет суша у края карты"),
    ("rivers", "Реки", "Выбери число главных рек. Притоки добавляются автоматически"),
    ("review", "Вид карты", "Выбери контур или рельеф и скачай PNG"),
)
COUNTS = {
    "continents": (1, MAX_CONTINENTS, (1, 3, 5, MAX_CONTINENTS)),
    "islands": (0, MAX_ISLANDS, (0, 30, 80, MAX_ISLANDS)),
    "lakes": (0, MAX_LAKES, (0, 10, 30, MAX_LAKES)),
    "rivers": (0, MAX_RIVERS, (0, 15, 40, MAX_RIVERS)),
}
LAST_STEP = len(STEPS) - 1


class MapSetup(StatesGroup):
    options = State()


def novyi_sid() -> str:
    return str(100_000_000 + randbelow(900_000_000))


def _chislo(n):
    return f"{n:,}".replace(",", " ")


def _amount(n, prefix=""):
    if n is None:
        return "авто"
    return (prefix if n else "") + _chislo(n)


def opisanie(d: dict) -> str:
    width = d["map_width"]
    counts = (
        f'Материки - {_amount(d["map_continents"])}'
        f' - Острова - {_amount(d["map_islands"], "до ")}'
        f' - Озера - {_amount(d["map_lakes"], "до ")}'
    )
    return (
        f'{_chislo(width)} × {_chislo(width // 2)} PNG - Полюса - {POLYUSA[d["map_pole"]][0]}'
        + f'\n{counts}\nГлавные реки - {_amount(d["map_rivers"], "до ")}'
        + f'\nВид - {"Рельеф" if d.get("map_relief") else "Контур"}'
        + f'\nСид <code>{escape(d["map_seed"])}</code>'
    )


def _render_args(d):
    _, north, south = POLYUSA[d["map_pole"]]
    return dict(north=north, south=south, relief=d.get("map_relief", False), counts=MapCounts(
        continents=d["map_continents"], islands=d["map_islands"], lakes=d["map_lakes"],
        rivers=d["map_rivers"],
    ))


def _choice(label, action, value, active):
    return ib(("✓ " if active else "") + label, f"maps:{action}:{value}")


def _styli(d):
    relief = d.get("map_relief", False)
    return [_choice("Контур", "style", 0, not relief), _choice("Рельеф", "style", 1, relief)]


def _step_markup(d, key, step):
    rows = []
    if key == "width":
        rows.append([_choice(f"{w // 1024}К", key, w, d["map_width"] == w) for w in SIZES])
    elif key == "seed":
        rows.append([ib("Другой сид", "maps:random")])
    elif key in COUNTS:
        _, _, presets = COUNTS[key]
        current = d[f"map_{key}"]
        buttons = [_choice(_chislo(n), key, n, n == current) for n in presets]
        rows.extend([buttons, [_choice("Авто", key, "auto", current is None)]])
    elif key == "pole":
        poles = [_choice(v[0], key, p, d["map_pole"] == p) for p, v in POLYUSA.items()]
        rows.extend([poles[:2], poles[2:]])
    elif key == "review":
        rows.append(_styli(d))

    nav = []
    if step:
        nav.append(ib("Назад", "maps:back"))
    if step < LAST_STEP:
        nav.append(ib("Дальше", "maps:next"))
    else:
        nav.append(ib("Скачать PNG", "maps:render"))
    return InlineKeyboardMarkup(inline_keyboard=[*rows, nav, [ib("В меню", "menu:home")]])


async def show_map_step(msg: Message, state: FSMContext, **changes) -> None:
    d = await state.get_data()
    d.update(changes)
    step = d["map_step"]
    key, title, hint = STEPS[step]
    if key in COUNTS:
        lo, hi, _ = COUNTS[key]
        hint += f" Пришли число от {_chislo(lo)} до {_chislo(hi)} или выбери кнопку"
    caption = f"<b>{step + 1}/{len(STEPS)} - {title}</b>\n{hint}\n\n{opisanie(d)}"
    args = _render_args(d)
    preview_key = (d["map_seed"], args["north"], args["south"], args["counts"], args["relief"])
    preview = d.get("map_preview") if preview_key == d.get("map_preview_key") else None
    if preview is None:
        async with map_lock:
            preview = await asyncio.to_thread(render_map_preview, d["map_seed"], **args)
    kwargs = dict(caption=caption, reply_markup=_step_markup(d, key, step), parse_mode="HTML")
    try:
        sent = await msg.answer_photo(BufferedInputFile(preview, filename="map.jpg"), **kwargs)
    except TelegramBadRequest:
        sent = await msg.answer_document(BufferedInputFile(preview, filename="map.jpg"), **kwargs)
    await state.update_data(
        **changes, map_preview=preview, map_preview_key=preview_key,
        map_message_id=sent.message_id, map_chat_id=sent.chat.id,
    )


@router.message(Command("maps"))
@router.callback_query(F.data == "maps:open")
async def open_maps(target: Message | CallbackQuery, state: FSMContext, db: Db) -> None:
    if isinstance(target, CallbackQuery):
        await target.answer()
        msg = target.message
    else:
        msg = target
    await park_flow(state, target.from_user.id, db)
    await state.set_data(dict(
        map_step=0, map_seed=novyi_sid(), map_width=SIZES[0], map_pole="none",
        map_continents=None, map_islands=None, map_lakes=None,
        map_rivers=None, map_relief=False,
    ))
    await state.set_state(MapSetup.options)
    await show_map_step(msg, state)


def _parse_count(key, raw):
    if raw == "auto":
        return None
    lo, hi, _ = COUNTS[key]
    raw = "".join(raw.split())
    if len(raw) <= len(str(hi)) and raw.isascii() and raw.isdecimal() and lo <= int(raw) <= hi:
        return int(raw)
    raise ValueError


@router.message(MapSetup.options, F.text, ~F.text.startswith("/"))
async def set_map_value(msg: Message, state: FSMContext) -> None:
    d = await state.get_data()
    key = STEPS[d["map_step"]][0]
    raw = msg.text.strip()
    if key == "seed":
        if not raw or len(raw) > 48 or not raw.isprintable():
            await msg.answer("Пришли сид в 1 строку, до 48 знаков")
            return
        value = raw
    elif key in COUNTS:
        lo, hi, _ = COUNTS[key]
        try:
            value = _parse_count(key, raw)
        except ValueError:
            await msg.answer(f"Пришли число от {_chislo(lo)} до {_chislo(hi)}")
            return
    else:
        await msg.answer("Выбери вариант кнопкой под картой")
        return
    await show_map_step(msg, state, **{f"map_{key}": value})


@router.callback_query(MapSetup.options, F.data.startswith("maps:"))
async def options(q: CallbackQuery, state: FSMContext) -> None:
    d = await state.get_data()
    if not q.message or (q.message.chat.id, q.message.message_id) != (d.get("map_chat_id"), d.get("map_message_id")):
        await q.answer("Выбери на последнем экране", show_alert=True)
        return

    await q.answer()
    _, action, *args = q.data.split(":")
    step = d["map_step"]
    key = STEPS[step][0]
    if action == "render" and step == LAST_STEP:
        await sdelat_kartu(q.message, state, d)
        return
    changes = {}
    if action == "next" and step < LAST_STEP:
        changes["map_step"] = step + 1
    elif action == "back" and step:
        changes["map_step"] = step - 1
    elif action == "options" and step == LAST_STEP:
        changes["map_step"] = 0
    elif action == "random" and key in {"seed", "review"}:
        changes.update(map_seed=novyi_sid(), map_step=1)
    elif action == "style" and key == "review" and args in (["0"], ["1"]):
        changes["map_relief"] = args[0] == "1"
    elif action == key and len(args) == 1:
        value = args[0]
        if key == "width" and value in {str(w) for w in SIZES}:
            changes["map_width"] = int(value)
        elif key == "pole" and value in POLYUSA:
            changes["map_pole"] = value
        elif key in COUNTS:
            try:
                count = _parse_count(key, value)
            except ValueError:
                return
            changes[f"map_{key}"] = count
    if changes:
        await show_map_step(q.message, state, **changes)


async def sdelat_kartu(msg: Message, state: FSMContext, d: dict) -> None:
    sid, width = d["map_seed"], d["map_width"]
    args = _render_args(d)
    wait = await msg.answer("Готовлю PNG")
    try:
        async with map_lock:
            png = await asyncio.to_thread(render_map_png, sid, width, **args)
        short = blake2b(png, digest_size=4).hexdigest()
        sent = await msg.answer_document(
            BufferedInputFile(png, filename=f"map_{width}_{short}.png"),
            caption=opisanie(d), parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                _styli(d),
                [ib("К настройкам", "maps:options"), ib("Другой сид", "maps:random")],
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
