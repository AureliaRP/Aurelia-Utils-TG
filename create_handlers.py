from __future__ import annotations

import json
import logging
from contextlib import suppress
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config import Config
from db import Db
from locales import tr
from field_validation import field_error, data_error, field_prompt
from log_sink import (
    spawn_cancel,
    spawn_create_started,
    spawn_created_page_log,
    spawn_export,
    spawn_page_saved,
    spawn_render_error,
)
from media import (
    MAX_PAGE_IMAGES,
    BadImage,
    image_caption,
    map_images,
    page_images,
    parliament_party_names,
    split_parliament_image_role,
    safe_unlink,
    save_image,
    set_image_caption,
    set_map_images,
    set_page_images,
)
from models import Page
from parser import ParsedPage, parse_section, parse_text
from renderer import render_error_text, render_page
from parliament_layout import PARLIAMENT_LAYOUT_VERSION
from states import NewPage, clear_flow
from stats import spawn_milestone_broadcast
from templates import get_template
from text_export import send_page_text
from themes import get_theme, theme_allowed
from version import BOT_NAME
from wiki_layout import WIDE_LAYOUT_VERSION, has_wide_layout
from ui import (
    CREATE,
    NO_IMAGE_TYPES,
    HELP,
    STATS,
    MY_PAGES,
    SETTINGS,
    THEMES_BTN,
    draft_kb,
    olddoc_options_kb,
    edit_value_kb,
    fields_kb,
    field_sections_kb,
    image_caption_kb,
    image_kb,
    layout_button,
    parliament_assets_kb,
    main_menu,
    page_actions_kb,
    progress_text,
    quick_kb,
    render_progress,
    send_png,
    themes_kb,
    types_kb,
    wizard_kb,
    flow_show,
)

router = Router(name="create")
log = logging.getLogger(__name__)
IMAGE_CAPTION_LIMIT = 500
FIELD_QUESTIONS = {
    "official_name": "Как страна называется в документах?",
    "capital": "Как называется столица?",
    "population": "Сколько человек живет на этой территории?",
    "administrative_center": "Из какого города управляют регионом?",
    "full_name": "Как записать полное имя?",
    "part_of": "В ходе какой войны или кампании произошла битва?",
    "description": "Что стоит знать с первого взгляда?",
}


async def wizard_screen(target, state: FSMContext, db: Db, cfg: Config, text: str, markup, *, stage=None):
    draft = await state.get_data()
    if draft.get("creation_mode") != "wizard":
        return await flow_show(target, state, text, markup)

    await state.update_data(wizard_stage=stage or await state.get_state())
    data = draft.get("page_data") or {}
    if not data.get("title"):
        return await flow_show(target, state, text, markup)

    msg = target.message if hasattr(target, "message") else target
    uid = state.key.user_id
    box = make_draft(draft, uid)
    box.data = dict(box.data)
    s = await db.get_settings(uid)
    font = s.font or "default"
    params = [box.type, box.theme, data, font, s.watermark, BOT_NAME]
    if has_wide_layout(box.type, box.theme) and data.get("_horizontal") is True:
        params.append(WIDE_LAYOUT_VERSION)
    key = sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
    old = draft.get("wizard_png")
    path = cfg.work_dir / old if old else None
    fresh = key != draft.get("wizard_key") or not path or not path.is_file()
    if fresh:
        try:
            path = await render_page(box, cfg.work_dir, "standard", watermark=s.watermark, font_key=font, user_id=uid)
        except Exception:
            log.exception("wizard preview failed for user %s", uid)
            return await flow_show(target, state, tr("step_render_failed") + "\n\n" + text, markup, as_new=True)
        await state.update_data(wizard_png=path.name, wizard_key=key)
        if path.name != old:
            safe_unlink(old, cfg.work_dir, "preview_")

    mid = draft.get("wizard_message_id")
    if draft.get("wizard_chat_id") != msg.chat.id:
        mid = None
    if not mid and draft.get("flow_chat_id") == msg.chat.id:
        mid = draft.get("flow_message_id")
    if not mid and getattr(target, "data", None) == "draft:resume":
        mid = msg.message_id
    if button := layout_button("draft:wide", box.type, box.theme, data.get("_horizontal") is True):
        markup = InlineKeyboardMarkup(inline_keyboard=[*markup.inline_keyboard, [button]])
    sent = await send_png(msg, path, text, markup, replace=mid, parse_mode="HTML")
    if mid and mid != sent.message_id and callable(getattr(msg.bot, "edit_message_reply_markup", None)):
        with suppress(TelegramBadRequest):
            await msg.bot.edit_message_reply_markup(chat_id=msg.chat.id, message_id=mid)
    await state.update_data(wizard_message_id=sent.message_id, wizard_chat_id=sent.chat.id)
    return sent


async def ask_field(msg: Message | CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    tpl = get_template(d["type"], d.get("page_data") or {})
    i = int(d.get("i", 0))

    if i >= len(tpl.wizard):
        ptype = d.get("type") or ""
        if ptype == "superevent":
            from hoi4_handlers import show_media
            await show_media(msg, state, "d", d.get("page_data") or {}, db, cfg, wizard=True)
            return
        if ptype in NO_IMAGE_TYPES:
            await state.set_state(NewPage.theme)
            await wizard_screen(
                msg,
                state,
                db,
                cfg,
                tr("choose_theme"),
                themes_kb("dt", d.get("theme", "light"), ptype),
            )
            return
        await state.set_state(NewPage.image)
        if ptype == "parliament":
            await state.update_data(image_mode="parliament_assets")
            await _show_parliament_assets(msg, state, db, cfg, return_to="theme")
            return
        await state.update_data(image_mode="initial")
        await ask_images(msg, state, db, cfg)
        return

    f = tpl.get_field(tpl.wizard[i])
    hint = FIELD_QUESTIONS.get(f.key, tr("field_hint") if f.multiline else "Напиши значение")
    s = tr("field_prompt", label=f.label, hint=hint, step=i + 1, total=len(tpl.wizard))
    if f.key == "title":
        s = tr("superevent_name_prompt" if tpl.key == "superevent" else "stamp_name_prompt" if tpl.key == "stamp" else "name_prompt")
    current = (d.get("page_data") or {}).get(f.key)
    s += field_prompt(d["type"],f.key,current)
    if current:
        s += "\n\n" + tr("current_value", value=str(current)[:260])
    await state.set_state(NewPage.field)
    markup = wizard_kb(can_skip=f.key != "title")
    if tpl.key == "stamp":
        from stamp_controls import option_kb
        markup = option_kb(f.key, "d", markup)
        if f.key in ("stamp_shape", "stamp_color", "stamp_wear"):
            s = f"{f.label}\n\nВыбери кнопкой или напиши свое значение" + field_prompt("stamp", f.key, current)
    await wizard_screen(msg, state, db, cfg, s, markup)


async def ask_images(msg, state, db, cfg, note=""):
    draft = await state.get_data()
    kind = draft["type"]
    count = len(page_images(draft.get("page_data") or {}))
    tpl = get_template(kind, draft.get("page_data") or {})
    limit = 1 if kind in ("news", "superevent", "mirotorets", "stamp") else MAX_PAGE_IMAGES
    text = tr("send_image", label=tpl.image_label.lower(), max_mb=cfg.max_image_mb, count=count, max_count=limit)
    await wizard_screen(msg, state, db, cfg, (note + "\n\n" if note else "") + text, image_kb(count, kind))


async def resume_wizard(q, state, db, cfg, draft):
    if draft.get("creation_mode") != "wizard":
        return False
    stage = draft.get("wizard_stage")
    if stage == NewPage.field.state:
        await ask_field(q, state, db, cfg)
    elif stage == NewPage.image.state:
        await state.set_state(NewPage.image)
        if draft.get("image_mode") == "parliament_assets":
            await _show_parliament_assets(q, state, db, cfg)
        else:
            await ask_images(q, state, db, cfg)
    elif stage == NewPage.image_caption.state:
        await state.set_state(NewPage.image_caption)
        text = tr("image_caption_prompt", number=(draft.get("caption_i") or 0) + 1, limit=IMAGE_CAPTION_LIMIT)
        await wizard_screen(q, state, db, cfg, text, image_caption_kb())
    elif stage == NewPage.map_image.state:
        await ask_map_images(q, state, db, cfg)
    elif stage == NewPage.theme.state:
        await state.set_state(NewPage.theme)
        await wizard_screen(q, state, db, cfg, tr("choose_theme"), themes_kb("dt", draft["theme"], draft["type"]))
    elif stage == "hoi4":
        from hoi4_handlers import show_media
        await show_media(q, state, "d", draft["page_data"], db, cfg, wizard=True)
    else:
        return False
    return True


def _parliament_asset_state(data: dict) -> tuple[bool, list[tuple[str, bool]], dict[str, str], dict[str, str]]:
    images = page_images(data or {})
    captions = {path: image_caption(data or {}, path, i) for i, path in enumerate(images)}
    flag_path = ""
    party_map: dict[str, str] = {}
    fallback = []
    for path in images:
        role, clean = split_parliament_image_role(captions.get(path) or "")
        if role == "flag" and not flag_path:
            flag_path = path
        elif role == "party_logo" and clean:
            party_map[clean.casefold().replace("ё", "е")] = path
        else:
            fallback.append(path)
    if not flag_path and fallback:
        flag_path = fallback[0]
    parties = parliament_party_names(data or {})
    rows = [(name, name.casefold().replace("ё", "е") in party_map) for name in parties]
    return bool(flag_path), rows, party_map, captions


async def _show_parliament_assets(msg, state: FSMContext, db: Db, cfg: Config, note: str | None = None, return_to: str | None = None) -> None:
    d = await state.get_data()
    data = d.get("page_data") or {}
    flag_set, rows, _party_map, _captions = _parliament_asset_state(data)
    total = len(rows)
    ready = sum(1 for _, ok in rows if ok)
    text = (
        f"Флаг страны и эмблемы партий ({ready}/{total})\n"
        "Нажми на нужную строку и пришли изображение"
    )
    if note:
        text = note + "\n\n" + text
    await state.set_state(NewPage.image)
    update = {"image_mode": "parliament_assets"}
    if return_to is not None:
        update["parliament_return"] = return_to
    await state.update_data(**update)
    await wizard_screen(msg, state, db, cfg, text, parliament_assets_kb(flag_set, rows))


def make_draft(d: dict, user_id: int) -> Page:
    data = d.get("page_data") or {}
    title = str(data.get("title") or "Без названия").strip()
    return Page(
        owner_id=user_id,
        type=d["type"],
        title=title,
        theme=d.get("theme", "light"),
        data=data,
        preview_path=d.get("preview_path"),
    )


async def show_preview(
    msg: Message,
    state: FSMContext,
    db: Db,
    cfg: Config,
    bot: Bot,
    user,
    *,
    replace: int | None = None,
) -> Page | None:
    d = await state.get_data()
    if not d.get("type"):
        await msg.answer(tr('draft_missing'), reply_markup=main_menu(), parse_mode='HTML')
        await state.clear()
        return None

    user_id = user.id
    p = make_draft(d, user_id)
    settings = await db.get_settings(user_id)
    wait = await msg.answer(progress_text(8))

    try:
        path = await render_progress(
            wait,
            render_page(
                p,
                cfg.work_dir,
                settings.quality,
                watermark=settings.watermark,
                font_key=getattr(settings, "font", "default") or "default",
                user_id=user_id,
            ),
        )
        p.preview_path = path.name
        await state.update_data(preview_path=path.name, page_data=p.data)
        if path.name != d.get("preview_path"):
            safe_unlink(d.get("preview_path"), cfg.work_dir, "preview_")

        # Новая карточка считается один раз при первом успешном рендере.
        # Сохранение не требуется, а повторные предпросмотры этот счётчик не крутят.
        if not d.get("generation_counted"):
            _, _, milestone = await db.count_generation(user_id)
            await state.update_data(generation_counted=True)
            if milestone is not None:
                spawn_milestone_broadcast(bot, db, milestone)

        await state.set_state(NewPage.review)
        sent_preview = await send_png(
            msg,
            path,
            tr("draft_caption", title=p.title, theme=get_theme(p.theme).name),
            draft_kb(p.type, p.theme, horizontal=p.data.get("_horizontal") is True),
            replace=replace or (d.get("wizard_message_id") if d.get("wizard_chat_id") == msg.chat.id else None),
            parse_mode="HTML",
        )
        if old_id := d.get("wizard_message_id"):
            if d.get("wizard_chat_id") == msg.chat.id and old_id != sent_preview.message_id:
                with suppress(TelegramBadRequest):
                    await bot.edit_message_reply_markup(chat_id=msg.chat.id, message_id=old_id)
        safe_unlink(d.get("wizard_png"), cfg.work_dir, "preview_")
        await state.update_data(wizard_png=None, wizard_key=None, wizard_stage=None, wizard_message_id=None, wizard_chat_id=None)

        from drafts import remember_preview
        await remember_preview(state, sent_preview)
        spawn_created_page_log(bot, cfg, p, user, path)
        return p
    except Exception as e:
        log.exception("draft render failed for user %s", user_id)
        err = render_error_text(e)
        spawn_render_error(bot, cfg, user, d.get("type") or "", err)
        await msg.answer(
            tr("render_error", error=err),
            reply_markup=draft_kb(p.type, p.theme, horizontal=p.data.get("_horizontal") is True),
            parse_mode="HTML",
        )
        return None
    finally:
        with suppress(TelegramBadRequest):
            await wait.delete()


def quick_summary(parsed: ParsedPage) -> str:
    tpl = get_template(parsed.type)
    labels = {f.key: f.label for f in tpl.fields}
    lines = []
    for k, v in parsed.data.items():
        if k == "custom_fields":
            continue
        lines.append(f"{labels.get(k, k)}: {str(v)[:260]}")
    for x in parsed.data.get("custom_fields") or []:
        lines.append(f"{x.get('name', 'Поле')}: {str(x.get('value', ''))[:260]}")
    return "\n".join(lines)[:3200]


async def show_quick(msg: Message, state: FSMContext) -> None:
    d = await state.get_data()
    await state.set_state(NewPage.quick)
    await msg.answer(d.get("quick_text", tr("draft_missing")), reply_markup=quick_kb())


async def begin_new_page(msg: Message, state: FSMContext, db: Db, cfg: Config, user_id: int, kind: str, user=None, initial_data=None, *, mode="wizard") -> None:
    try:
        get_template(kind)
    except ValueError:
        return
    s = await db.get_settings(user_id)
    # сохраняем id текущего сообщения мастера, если оно уже есть
    prev = await state.get_data()
    flow_mid = prev.get("flow_message_id") or (msg.message_id if msg else None)
    flow_cid = prev.get("flow_chat_id") or (msg.chat.id if msg else None)
    await clear_flow(state, user_id, db, cfg)
    if kind == "superevent" and (initial_data or {}).get("hoi4_style") == "tno":
        theme = "tno"
    elif kind in ("news", "superevent"):
        theme = "fire_rises"
    elif kind == "mirotorets":
        theme = "mirotorets"
    elif kind == "stamp":
        theme = "stamp"
    elif kind == "parliament":
        theme = "light"
    else:
        theme = s.theme if theme_allowed(s.theme, kind) else "light"
    await state.update_data(
        type=kind,
        creation_mode=mode,
        page_data=dict(initial_data or {}),
        i=0,
        theme=theme,
        preview_path=None,
        max_image_mb=cfg.max_image_mb,
        creation_log_sent=False,
        generation_counted=False,
        flow_message_id=flow_mid,
        flow_chat_id=flow_cid,
    )
    await state.set_state(NewPage.field)
    if user is not None:
        spawn_create_started(msg.bot, cfg, user, kind)
    await ask_field(msg, state, db, cfg)


@router.callback_query(F.data.startswith("new:"))
async def start_new(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    kind = q.data.split(":", 1)[1]
    try:
        label = get_template(kind).label
    except ValueError:
        await q.answer()
        return
    await q.answer(label)
    await begin_new_page(q.message, state, db, cfg, q.from_user.id, kind, user=q.from_user)


@router.message(NewPage.field)
async def take_field(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    if not msg.text:
        await flow_show(msg, state, tr("text_only"), wizard_kb())
        return

    d = await state.get_data()
    tpl = get_template(d["type"], d.get("page_data") or {})
    i = int(d.get("i", 0))
    if i >= len(tpl.wizard):
        await ask_field(msg, state, db, cfg)
        return

    f = tpl.get_field(tpl.wizard[i])
    s = msg.text.strip()
    error = field_error(d["type"], f.key, s)
    if error:
        await flow_show(msg,state,error,wizard_kb(can_skip=f.key != "title"))
        return
    limit = 3800 if f.multiline else 700
    if f.key == "title":
        limit = 250
    if not s:
        text = tr("title_required") if f.key == "title" else tr("empty_value")
        await flow_show(msg, state, text, wizard_kb(can_skip=f.key != "title"))
        return
    if len(s) > limit:
        await flow_show(msg, state, tr("too_long", limit=limit), wizard_kb(can_skip=f.key != "title"))
        return

    data = d.get("page_data") or {}
    data[f.key] = s
    await state.update_data(page_data=data, i=i + 1)
    if d.get("creation_mode") == "editor" and f.key == "title":
        await state.set_state(NewPage.review)
        await flow_show(msg, state, tr("fields_title"), field_sections_kb(tpl, data))
        return
    await ask_field(msg, state, db, cfg)


@router.callback_query(NewPage.field, F.data == "wiz:skip")
async def skip_field(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    tpl = get_template(d["type"], d.get("page_data") or {})
    i = int(d.get("i", 0))
    f = tpl.get_field(tpl.wizard[i])
    if f.key == "title":
        await q.answer(tr("title_required"), show_alert=True)
        return
    await q.answer()
    await state.update_data(i=i + 1)
    await ask_field(q, state, db, cfg)


@router.callback_query(NewPage.field, F.data == "wiz:back")
async def back_field(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    d = await state.get_data()
    i = int(d.get("i", 0))
    if i <= 0:
        from drafts import park_flow
        await park_flow(state, q.from_user.id, db)
        await flow_show(
            q,
            state,
            tr("choose_type"),
            types_kb("wiki"),
            as_new=True,
        )
        return
    await state.update_data(i=i - 1)
    await ask_field(q, state, db, cfg)


async def go_theme_or_preview(msg: Message, state: FSMContext, db: Db, cfg: Config, bot: Bot, user) -> None:
    d = await state.get_data()
    ptype = d.get("type") or ""
    from themes import THEMES, theme_allowed
    allowed = [k for k in THEMES if theme_allowed(k, ptype)]
    if len(allowed) <= 1:
        theme = allowed[0] if allowed else d.get("theme") or "light"
        await state.update_data(theme=theme)
        await show_preview(msg, state, db, cfg, bot, user)
        return
    await state.set_state(NewPage.theme)
    await wizard_screen(
        msg,
        state,
        db,
        cfg,
        tr("choose_theme"),
        themes_kb("dt", d.get("theme", "light"), ptype),
    )


async def ask_map_images(msg, state: FSMContext, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    count = len(map_images(d.get("page_data") or {}))
    max_count = MAX_PAGE_IMAGES
    await state.set_state(NewPage.map_image)
    text = tr(
        "send_map_image",
        max_mb=d.get("max_image_mb", 12),
        count=count,
        max_count=max_count,
    )
    await wizard_screen(msg, state, db, cfg, text, image_kb(count, d.get("type") or "", captions=False))


async def after_image(msg: Message, state: FSMContext, db: Db, cfg: Config, bot: Bot, user) -> None:
    d = await state.get_data()
    if d.get("image_mode") == "draft":
        await show_preview(msg, state, db, cfg, bot, user)
        return
    ptype = d.get("type") or ""
    # для страны/региона - шаг с картой территорий
    if ptype in ("country", "region"):
        await ask_map_images(msg, state, db, cfg)
        return
    await go_theme_or_preview(msg, state, db, cfg, bot, user)


@router.callback_query(NewPage.image, F.data == "pimg:flag")
async def parliament_pick_flag(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    await state.update_data(parliament_target="flag")
    await q.message.answer("Пришли флаг страны")


@router.callback_query(NewPage.image, F.data.startswith("pimg:set:"))
async def parliament_pick_party(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    parties = parliament_party_names(d.get("page_data") or {})
    i = int(q.data.rsplit(":", 1)[1])
    if not 0 <= i < len(parties):
        return
    party = parties[i]
    await state.update_data(parliament_target=f"party:{party}")
    await q.message.answer(f"Пришли логотип партии\n{party}")


@router.callback_query(NewPage.image, F.data.startswith("pimg:rm:"))
async def parliament_remove_asset(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    d = await state.get_data()
    data = d.get("page_data") or {}
    images = page_images(data)
    key = q.data.rsplit(":", 1)[1]
    flag_set, rows, party_map, captions = _parliament_asset_state(data)
    target_path = None
    if key == "flag":
        for path in images:
            role, _clean = split_parliament_image_role(captions.get(path) or "")
            if role == "flag":
                target_path = path
                break
        if target_path is None and flag_set and images:
            target_path = images[0]
    else:
        parties = parliament_party_names(data)
        i = int(key)
        if 0 <= i < len(parties):
            target_path = party_map.get(parties[i].casefold().replace("ё", "е"))
    if not target_path:
        await _show_parliament_assets(q, state, db, cfg)
        return
    new_images = [x for x in images if x != target_path]
    set_page_images(data, new_images)
    await state.update_data(page_data=data)
    if await db.drop_unattached_media(target_path, q.from_user.id):
        safe_unlink(target_path, cfg.work_dir, "media_")
    await _show_parliament_assets(q, state, db, cfg)


@router.callback_query(NewPage.image, F.data == "pimg:done")
async def parliament_assets_done(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    d = await state.get_data()
    if d.get("parliament_return") == "preview":
        await state.update_data(parliament_target=None, parliament_return=None)
        await show_preview(q.message, state, db, cfg, bot, q.from_user)
        return
    await state.update_data(parliament_target=None, parliament_return=None)
    await after_image(q.message, state, db, cfg, bot, q.from_user)


@router.callback_query(NewPage.image, F.data.in_({"img:skip", "img:done"}))
async def skip_image(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    await after_image(q.message, state, db, cfg, bot, q.from_user)


@router.callback_query(NewPage.image, F.data == "img:back")
async def back_image(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    d = await state.get_data()
    if d.get("image_mode") == "draft" or (
        d.get("image_mode") == "parliament_assets" and d.get("parliament_return") == "preview"
    ):
        await state.update_data(parliament_target=None, parliament_return=None)
        await show_preview(q.message, state, db, cfg, bot, q.from_user)
        return
    tpl = get_template(d["type"], d.get("page_data") or {})
    await state.update_data(i=max(0, len(tpl.wizard) - 1), parliament_target=None, parliament_return=None)
    await ask_field(q, state, db, cfg)


@router.callback_query(NewPage.image, F.data.startswith("img:rm:"))
async def remove_draft_image(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    d = await state.get_data()
    data = d.get("page_data") or {}
    images = page_images(data)
    i = int(q.data.rsplit(":", 1)[1])
    if not 0 <= i < len(images):
        return
    old = images.pop(i)
    set_page_images(data, images)
    await state.update_data(page_data=data)
    if await db.drop_unattached_media(old, q.from_user.id):
        safe_unlink(old, cfg.work_dir, "media_")
    await ask_images(q, state, db, cfg, tr("image_removed", number=i + 1, count=len(images)))


@router.callback_query(NewPage.image, F.data.startswith("img:cap:"))
async def edit_draft_image_caption(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    d = await state.get_data()
    data = d.get("page_data") or {}
    images = page_images(data)
    i = int(q.data.rsplit(":", 1)[1])
    if not 0 <= i < len(images):
        return

    path = images[i]
    await state.update_data(caption_path=path, caption_i=i)
    await state.set_state(NewPage.image_caption)
    s = tr("image_caption_prompt", number=i + 1, limit=IMAGE_CAPTION_LIMIT)
    current = image_caption(data, path, i)
    if current:
        s += "\n\n" + tr("current_value", value=current[:500])
    await wizard_screen(q, state, db, cfg, s, image_caption_kb())


@router.message(NewPage.image)
async def take_image(msg: Message, state: FSMContext, bot: Bot, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    data = d.get("page_data") or {}
    images = page_images(data)
    ptype = d.get("type") or ""
    max_count = 1 if ptype in ("news", "superevent", "mirotorets", "stamp") else MAX_PAGE_IMAGES
    if ptype == "parliament" and d.get("image_mode") == "parliament_assets":
        target = str(d.get("parliament_target") or "").strip()
        if not target:
            await _show_parliament_assets(msg, state, db, cfg, "Сначала выбери флаг страны или партию")
            return
    # для news/superevent при новой фотке просто заменяем, не блокируем
    if len(images) >= max_count and ptype not in ("news", "superevent", "mirotorets", "stamp"):
        if ptype == "parliament" and d.get("image_mode") == "parliament_assets":
            await _show_parliament_assets(msg, state, db, cfg, f"Достигнут лимит {max_count}")
        else:
            await msg.answer(tr('image_limit', max_count=max_count), reply_markup=image_kb(len(images), ptype), parse_mode='HTML')
        return

    f = msg.photo[-1] if msg.photo else msg.document
    if not f:
        if ptype == "parliament" and d.get("image_mode") == "parliament_assets":
            await _show_parliament_assets(msg, state, db, cfg, "Нужна картинка")
        else:
            await msg.answer(tr('image_only'), reply_markup=image_kb(len(images), ptype), parse_mode='HTML')
        return

    size = getattr(f, "file_size", 0) or 0
    if size > cfg.max_image_mb * 1024 * 1024:
        if ptype == "parliament" and d.get("image_mode") == "parliament_assets":
            await _show_parliament_assets(msg, state, db, cfg, f"Файл больше {cfg.max_image_mb} МБ")
        else:
            await msg.answer(tr('image_bad', error=f'файл больше {cfg.max_image_mb} МБ'), reply_markup=image_kb(len(images), ptype), parse_mode='HTML')
        return

    buf = BytesIO()
    try:
        await bot.download(f, destination=buf)
        info = await save_image(buf.getvalue(), msg.from_user.id, cfg.work_dir, cfg.max_image_mb)
    except BadImage as e:
        if ptype == "parliament" and d.get("image_mode") == "parliament_assets":
            await _show_parliament_assets(msg, state, db, cfg, str(e))
        else:
            await msg.answer(tr('image_bad', error=str(e)), reply_markup=image_kb(len(images), ptype), parse_mode='HTML')
        return
    except Exception:
        log.exception("telegram image download failed for user %s", msg.from_user.id)
        if ptype == "parliament" and d.get("image_mode") == "parliament_assets":
            await _show_parliament_assets(msg, state, db, cfg, "Не удалось скачать файл")
        else:
            await msg.answer(tr('image_bad', error='не удалось скачать файл'), reply_markup=image_kb(len(images), ptype), parse_mode='HTML')
        return

    await db.add_media(msg.from_user.id, info.path.name, info.width, info.height)
    # news - только одна картинка, старую выкидываем
    if ptype in ("news", "superevent", "mirotorets", "stamp"):
        images = [info.path.name]
    else:
        images.append(info.path.name)
    set_page_images(data, images)
    await state.update_data(page_data=data)

    if ptype == "parliament" and d.get("image_mode") == "parliament_assets":
        target = str(d.get("parliament_target") or "").strip()
        replace_path = None
        flag_set, rows, party_map, captions = _parliament_asset_state(data)
        if target == "flag":
            for path in images:
                if path == info.path.name:
                    continue
                role, _clean = split_parliament_image_role(captions.get(path) or "")
                if role == "flag":
                    replace_path = path
                    break
            if replace_path is None and flag_set and images and images[0] != info.path.name:
                replace_path = images[0]
            set_image_caption(data, info.path.name, "flag")
        elif target.startswith("party:"):
            party_name = target.split(":", 1)[1].strip()
            replace_path = party_map.get(party_name.casefold().replace("ё", "е"))
            set_image_caption(data, info.path.name, f"party: {party_name}")
        if replace_path and replace_path in images:
            new_images = [x for x in images if x != replace_path]
            set_page_images(data, new_images)
            if await db.drop_unattached_media(replace_path, msg.from_user.id):
                safe_unlink(replace_path, cfg.work_dir, "media_")
        await state.update_data(page_data=data, parliament_target=None)
        label = "Флаг страны" if target == "flag" else target.split(":", 1)[1].strip()
        await _show_parliament_assets(msg, state, db, cfg, f"Сохранил\n{label}")
        return

    if ptype in ("news", "superevent", "mirotorets", "stamp"):
        await state.update_data(caption_path=None, caption_i=None)
        await ask_images(msg, state, db, cfg, tr("image_saved", count=len(images), max_count=max_count))
        return

    await state.update_data(
        caption_path=info.path.name,
        caption_i=len(images) - 1,
    )
    await state.set_state(NewPage.image_caption)
    text = tr("image_caption_prompt", number=len(images), limit=IMAGE_CAPTION_LIMIT)
    await wizard_screen(msg, state, db, cfg, text, image_caption_kb())


@router.message(NewPage.image_caption)
async def take_draft_image_caption(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    if not msg.text:
        await msg.answer(tr('text_only'), reply_markup=image_caption_kb(), parse_mode='HTML')
        return
    s = msg.text.strip()
    if not s:
        await msg.answer(tr('empty_value'), reply_markup=image_caption_kb(), parse_mode='HTML')
        return
    if len(s) > IMAGE_CAPTION_LIMIT:
        await msg.answer(tr('too_long', limit=IMAGE_CAPTION_LIMIT), reply_markup=image_caption_kb(), parse_mode='HTML')
        return

    d = await state.get_data()
    data = d.get("page_data") or {}
    images = page_images(data)
    path = str(d.get("caption_path") or "")
    if path not in images:
        await state.set_state(NewPage.image)
        await ask_images(msg, state, db, cfg)
        return

    set_image_caption(data, path, s)
    await state.update_data(page_data=data, caption_path=None, caption_i=None)
    await state.set_state(NewPage.image)
    await ask_images(msg, state, db, cfg)


@router.callback_query(NewPage.image_caption, F.data.startswith("imgcap:"))
async def draft_image_caption_action(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    action = q.data.split(":", 1)[1]
    d = await state.get_data()
    data = d.get("page_data") or {}
    images = page_images(data)
    path = str(d.get("caption_path") or "")

    if action == "skip" and path in images:
        set_image_caption(data, path, "")
        await state.update_data(page_data=data)

    await state.update_data(caption_path=None, caption_i=None)
    await state.set_state(NewPage.image)
    await ask_images(q, state, db, cfg)


@router.callback_query(F.data.startswith("dt:"))
async def draft_theme(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    value = q.data.split(":", 1)[1]
    cur = await state.get_state()
    d = await state.get_data()

    if value == "back":
        if cur == NewPage.field.state or not d.get("type"):
            return
        if cur == NewPage.theme.state:
            tpl = get_template(d["type"], d.get("page_data") or {})
            ptype = d.get("type") or ""
            if ptype in NO_IMAGE_TYPES:
                await state.update_data(i=max(0, len(tpl.wizard) - 1))
                await ask_field(q, state, db, cfg)
                return
            await state.set_state(NewPage.image)
            if ptype == "parliament":
                await _show_parliament_assets(q, state, db, cfg, return_to="theme")
                return
            if ptype in ("country", "region"):
                await ask_map_images(q, state, db, cfg)
                return
            await state.update_data(image_mode="initial")
            await ask_images(q, state, db, cfg)
        elif cur == NewPage.quick.state:
            await show_quick(q.message, state)
        else:
            await show_preview(q.message, state, db, cfg, bot, q.from_user)
        return

    from themes import theme_allowed, THEMES
    if value not in THEMES:
        return
    page_type = d.get("type") or ""
    if not theme_allowed(value, page_type):
        await q.message.answer("Тема Старый документ пока доступна только для стран")
        return
    await state.update_data(theme=value)
    await show_preview(q.message, state, db, cfg, bot, q.from_user)


@router.callback_query(F.data == "draft:theme")
async def choose_draft_theme(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    if d["type"] == "stamp":
        from stamp_controls import settings_kb
        await q.message.answer("Оформление печати", reply_markup=settings_kb("d"))
        return
    await q.message.answer(tr("choose_theme"), reply_markup=themes_kb("dt", d.get("theme", "light"), d.get("type", "")), parse_mode="HTML")


@router.callback_query(F.data == "draft:fields")
async def draft_fields(q: CallbackQuery, state: FSMContext, offset: int = 0) -> None:
    await q.answer()
    await state.set_state(NewPage.review)
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    await q.message.answer(
        tr("fields_title"),
        reply_markup=field_sections_kb(get_template(d["type"], d.get("page_data") or {}), d.get("page_data") or {}),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("fields:d:"))
async def draft_fields_page(q: CallbackQuery, state: FSMContext) -> None:
    await draft_fields(q, state, offset=int(q.data.rsplit(":", 1)[1]))


@router.callback_query(F.data == "draft:back")
async def draft_back(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    await show_preview(q.message, state, db, cfg, bot, q.from_user)


@router.callback_query(F.data.in_({"draft:wide:0", "draft:wide:1"}))
async def draft_layout(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    draft = await state.get_data()
    if not has_wide_layout(draft.get("type"), draft.get("theme", "light")):
        await q.answer("У этого шаблона своя верстка", show_alert=True)
        return
    await q.answer()
    data = draft.get("page_data") or {}
    data["_horizontal"] = q.data.endswith(":1")
    await state.update_data(page_data=data)
    draft["page_data"] = data
    if await resume_wizard(q, state, db, cfg, draft):
        return
    await show_preview(q.message, state, db, cfg, bot, q.from_user, replace=q.message.message_id)


@router.callback_query(F.data.startswith("df:"))
async def edit_draft_standard(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    tpl = get_template(d["type"], d.get("page_data") or {})
    i = int(q.data.split(":")[1])
    if not 0 <= i < len(tpl.fields):
        return
    f = tpl.fields[i]
    await state.update_data(edit_kind="standard", edit_key=f.key, edit_label=f.label)
    await state.set_state(NewPage.edit_value)
    markup = edit_value_kb("draft:fields")
    if d["type"] == "stamp":
        from stamp_controls import option_kb
        markup = option_kb(f.key, "d", markup)
    await flow_show(q, state, tr("edit_value", label=f.label)+field_prompt(d["type"],f.key,(d.get("page_data") or {}).get(f.key)), markup)


@router.callback_query(F.data.startswith("dc:"))
async def edit_draft_custom(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    i = int(q.data.split(":")[1])
    items = (d.get("page_data") or {}).get("custom_fields") or []
    if not 0 <= i < len(items):
        return
    label = items[i].get("name", "Свое поле")
    await state.update_data(edit_kind="custom", edit_i=i, edit_label=label)
    await state.set_state(NewPage.edit_value)
    await flow_show(q, state, tr("edit_value", label=label), edit_value_kb("draft:fields"))


@router.callback_query(F.data.startswith("dx:"))
async def edit_draft_section(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    _, a, b = q.data.split(":")
    i, j = int(a), int(b)
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    sections = (d.get("page_data") or {}).get("sections") or []
    if not 0 <= i < len(sections) or not 0 <= j < len(sections[i].get("fields") or []):
        return
    label = sections[i]["fields"][j].get("name", "Поле")
    await state.update_data(edit_kind="section", edit_i=i, edit_j=j, edit_label=label)
    await state.set_state(NewPage.edit_value)
    await flow_show(q, state, tr("edit_value", label=label), edit_value_kb("draft:fields"))


@router.message(NewPage.edit_value)
async def take_draft_edit(msg: Message, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    if not msg.text:
        await msg.answer(tr('text_only'), parse_mode='HTML')
        return
    s = msg.text.strip()
    d = await state.get_data()
    data = d.get("page_data") or {}
    kind = d.get("edit_kind")
    value = "" if s == "-" else s
    error = field_error(d.get("type"),d.get("edit_key") if kind=="standard" else None,value)
    if error:
        await msg.answer(error,reply_markup=edit_value_kb("draft:fields"))
        return
    if len(s)>3800:
        await msg.answer(tr('too_long',limit=3800),parse_mode='HTML')
        return

    if kind == "standard":
        key = d["edit_key"]
        if key == "title" and not value:
            await msg.answer(tr('title_required'), parse_mode='HTML')
            return
        if key == "image_caption" and page_images(data):
            set_image_caption(data, page_images(data)[0], value)
        else:
            data[key] = value
    elif kind == "custom":
        data["custom_fields"][int(d["edit_i"])]["value"] = value
    elif kind == "section":
        data["sections"][int(d["edit_i"])]["fields"][int(d["edit_j"])]["value"] = value
    else:
        await msg.answer(tr('draft_missing'), parse_mode='HTML')
        return

    await state.update_data(page_data=data)
    safe_unlink(d.get("preview_path"), cfg.work_dir, "preview_")
    await state.update_data(preview_path=None)
    await state.set_state(NewPage.review)
    await flow_show(msg, state, tr("field_saved") + "\n\n" + tr("fields_title"), field_sections_kb(get_template(d["type"], d.get("page_data") or {}), data))


@router.callback_query(F.data == "draft:custom")
async def add_draft_custom(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    if d.get("type") in ("news", "superevent", "mirotorets", "stamp"):
        await q.message.answer("Тут свои поля не нужны")
        return
    if len((d.get("page_data") or {}).get("custom_fields") or []) >= 20:
        await q.message.answer(tr('limit_reached'), parse_mode='HTML')
        return
    await state.set_state(NewPage.custom_name)
    await q.message.answer(tr('custom_name'), reply_markup=edit_value_kb('draft:fields'), parse_mode='HTML')


@router.message(NewPage.custom_name)
async def draft_custom_name(msg: Message, state: FSMContext) -> None:
    if not msg.text or not msg.text.strip():
        await msg.answer(tr('custom_name'), parse_mode='HTML')
        return
    name = msg.text.strip()[:100]
    await state.update_data(custom_name=name)
    await state.set_state(NewPage.custom_value)
    await msg.answer(tr('custom_value', name=name), reply_markup=edit_value_kb('draft:fields'), parse_mode='HTML')


@router.message(NewPage.custom_value)
async def draft_custom_value(msg: Message, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    if not msg.text or not msg.text.strip():
        await msg.answer(tr('empty_value'), parse_mode='HTML')
        return
    d = await state.get_data()
    data = d.get("page_data") or {}
    items = data.setdefault("custom_fields", [])
    items.append({"name": d["custom_name"], "value": msg.text.strip()[:3800]})
    await state.update_data(page_data=data)
    await msg.answer(tr('custom_added'), parse_mode='HTML')
    await show_preview(msg, state, db, cfg, bot, msg.from_user)


@router.callback_query(F.data == "draft:section")
async def add_draft_section(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    if d.get("type") in ("news", "superevent", "mirotorets", "stamp"):
        await q.message.answer("Тут свои разделы не нужны")
        return
    if len((d.get("page_data") or {}).get("sections") or []) >= 6:
        await q.message.answer(tr('limit_reached'), parse_mode='HTML')
        return
    await state.set_state(NewPage.section)
    await q.message.answer(tr('section_prompt'), reply_markup=edit_value_kb('draft:fields'), parse_mode='HTML')


@router.message(NewPage.section)
async def draft_section(msg: Message, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    sec = parse_section(msg.text or "")
    if not sec:
        await msg.answer(tr('section_bad'), parse_mode='HTML')
        return
    d = await state.get_data()
    data = d.get("page_data") or {}
    total = sum(len(x.get("fields") or []) for x in data.get("sections") or [])
    if total + len(sec["fields"]) > 40:
        await msg.answer(tr('limit_reached'), parse_mode='HTML')
        return
    data.setdefault("sections", []).append(sec)
    await state.update_data(page_data=data)
    await msg.answer(tr('section_added'), parse_mode='HTML')
    await show_preview(msg, state, db, cfg, bot, msg.from_user)


@router.callback_query(F.data == "draft:image")
async def replace_draft_image(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    ptype = d.get("type") or ""
    if ptype == "parliament":
        await _show_parliament_assets(q, state, db, cfg, return_to="preview")
        return
    await state.update_data(image_mode="draft")
    await state.set_state(NewPage.image)
    await ask_images(q, state, db, cfg)


@router.callback_query(F.data == "draft:save")
async def save_draft(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    p = make_draft(d, q.from_user.id)
    if not p.data.get("title"):
        await q.message.answer(tr('title_required'), parse_mode='HTML')
        return
    p = await db.save_page(p)
    for path in list(page_images(p.data)) + list(map_images(p.data)):
        await db.attach_media(path, p.id, q.from_user.id)
    spawn_page_saved(q.bot, cfg, q.from_user, p)
    markup = page_actions_kb(p.id, p.type, p.theme, horizontal=p.data.get("_horizontal") is True)
    previews=list(d.get("preview_messages") or [])
    clicked={"chat_id":q.message.chat.id,"message_id":q.message.message_id}
    if clicked not in previews:
        previews.append(clicked)
    for preview in previews:
        if preview.get("chat_id") != q.message.chat.id:
            continue
        try:
            await q.bot.edit_message_reply_markup(chat_id=preview["chat_id"],message_id=preview["message_id"],reply_markup=markup)
        except TelegramBadRequest:
            # Deleted previews cannot be updated; the saved card is still valid.
            pass
    safe_unlink(d.get("wizard_png"), cfg.work_dir, "preview_")
    await db.delete_draft(q.from_user.id)
    await state.clear()
    await q.message.answer(tr("saved", title=p.title), reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data == "draft:text")
async def text_draft(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    p = make_draft(d, q.from_user.id)
    await send_page_text(q.message, p, draft_kb(p.type, p.theme, horizontal=p.data.get("_horizontal") is True))


@router.callback_query(F.data == "draft:export")
async def export_draft(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return

    raw = Path(d.get("preview_path") or "")
    path = raw.resolve() if raw.is_absolute() else (cfg.work_dir / raw).resolve()
    data = d.get("page_data") or {}
    stale_brand = data.get("_render_brand") != BOT_NAME
    stale_parliament = d.get("type") == "parliament" and data.get("_parliament_layout") != PARLIAMENT_LAYOUT_VERSION
    from hoi4_renderer import LAYOUT_VERSION
    from stamp_renderer import STAMP_LAYOUT_VERSION
    stale_stamp = d.get("type") == "stamp" and data.get("_stamp_layout") != STAMP_LAYOUT_VERSION
    stale_hoi4 = d.get("type") == "superevent" and data.get("_hoi4_layout") != LAYOUT_VERSION
    if (
        stale_brand or stale_parliament or stale_hoi4 or stale_stamp
        or path.parent != cfg.work_dir.resolve()
        or not path.name.startswith("preview_") or not path.is_file()
    ):
        p = await show_preview(q.message, state, db, cfg, bot, q.from_user)
        if not p:
            return
        d = await state.get_data()
        path = (cfg.work_dir / d["preview_path"]).resolve()

    p = make_draft(await state.get_data(), q.from_user.id)
    spawn_export(bot, cfg, q.from_user, p)
    await send_png(q.message, path, p.title, document=True)


@router.callback_query(F.data.in_({"draft:cancel", "flow:cancel"}))
async def cancel_flow(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    from drafts import park_flow
    await park_flow(state, q.from_user.id, db, cfg)
    spawn_cancel(q.bot, cfg, q.from_user)
    await q.message.answer(tr('cancelled'), reply_markup=main_menu(), parse_mode='HTML')


@router.callback_query(F.data == "quick:text")
async def quick_text(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    await send_page_text(q.message, make_draft(d, q.from_user.id), quick_kb())


@router.callback_query(F.data == "quick:preview")
async def quick_preview(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    await show_preview(q.message, state, db, cfg, bot, q.from_user)


@router.callback_query(F.data == "quick:fields")
async def quick_fields(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    await q.message.answer(
        tr("fields_title"),
        reply_markup=field_sections_kb(get_template(d["type"], d.get("page_data") or {}), d.get("page_data") or {}),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "quick:theme")
async def quick_theme(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    if d["type"] == "stamp":
        from stamp_controls import settings_kb
        await q.message.answer("Оформление печати", reply_markup=settings_kb("d"))
        return
    await q.message.answer(tr("choose_theme"), reply_markup=themes_kb("dt", d.get("theme", "light"), d.get("type", "")), parse_mode="HTML")


@router.message(StateFilter(None), F.text)
async def quick_input(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    text = msg.text.strip()
    if text in {CREATE, MY_PAGES, THEMES_BTN, SETTINGS, HELP, STATS}:
        return
    if text.startswith("/"):
        await msg.answer(tr('quick_hint'), reply_markup=main_menu(), parse_mode='HTML')
        return

    parsed = parse_text(text)
    error = data_error(parsed.type,parsed.data)
    if error:
        await msg.answer(error)
        return
    if parsed.recognized < 2:
        await msg.answer(tr('quick_hint'), reply_markup=main_menu(), parse_mode='HTML')
        return

    s = await db.get_settings(msg.from_user.id)
    data = parsed.data
    data.setdefault("title", "Без названия")
    extra = ""
    if parsed.unknown:
        extra = tr("quick_unknown", lines="\n".join(parsed.unknown[:8])[:700])
    if parsed.warnings:
        extra += tr("quick_warnings", lines="\n".join(parsed.warnings[:6])[:600])
    summary = quick_summary(parsed)
    quick_text = tr(
        "quick_found",
        count=parsed.recognized,
        type=get_template(parsed.type).label,
        summary=summary,
        extra=extra,
    )[:4000]
    await state.update_data(
        type=parsed.type,
        page_data=data,
        theme="stamp" if parsed.type == "stamp" else s.theme,
        preview_path=None,
        quick_text=quick_text,
        max_image_mb=cfg.max_image_mb,
        creation_log_sent=False,
        generation_counted=False,
    )
    await show_quick(msg, state)




@router.callback_query(F.data == "draft:olddoc")
async def draft_olddoc_menu(q: CallbackQuery, state: FSMContext) -> None:
    await q.answer()
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    data = d.get("page_data") or {}
    from olddoc import ensure_old_meta, paper_count
    ensure_old_meta(data)
    pending = {
        "_old_seed": data.get("_old_seed"),
        "_old_stain_count": int(data.get("_old_stain_count", 0)),
        "_old_paper": int(data.get("_old_paper", 0)),
        "_old_drunk": bool(data.get("_old_drunk", False)),
        "_old_drunk_flags": bool(data.get("_old_drunk_flags", False)),
        "_old_substances": bool(data.get("_old_substances", False)),
        "_old_window": bool(data.get("_old_window", True)),
        "_old_outline": bool(data.get("_old_outline", True)),
        "_old_bw": bool(data.get("_old_bw", False)),
    }
    await state.update_data(page_data=data, old_pending=pending)
    await q.message.answer(tr('olddoc_pick', seed=pending.get('_old_seed', 0), paper=int(pending.get('_old_paper', 0)) + 1, cups=pending.get('_old_stain_count', 0), text='пьяный' if pending.get('_old_drunk') else 'обычный', flags='пьяные' if pending.get('_old_drunk_flags') else 'обычные', sub='вкл' if pending.get('_old_substances') else 'выкл', window='вкл' if pending.get('_old_window', True) else 'выкл', outline='вкл' if pending.get('_old_outline', True) else 'выкл', bw='вкл' if pending.get('_old_bw') else 'выкл'), reply_markup=olddoc_options_kb(None, stain_count=int(pending.get('_old_stain_count', 0)), paper=int(pending.get('_old_paper', 0)), paper_total=paper_count(), drunk=bool(pending.get('_old_drunk', False)), drunk_flags=bool(pending.get('_old_drunk_flags', False)), substances=bool(pending.get('_old_substances', False)), window=bool(pending.get('_old_window', True)), outline=bool(pending.get('_old_outline', True)), bw=bool(pending.get('_old_bw', False))), parse_mode='HTML')


def _pending_opts(d: dict) -> dict:
    from olddoc import ensure_old_meta
    data = dict(d.get("page_data") or {})
    ensure_old_meta(data)
    pending = d.get("old_pending")
    if not isinstance(pending, dict):
        pending = {
            "_old_seed": data.get("_old_seed"),
            "_old_stain_count": int(data.get("_old_stain_count", 0)),
            "_old_paper": int(data.get("_old_paper", 0)),
            "_old_drunk": bool(data.get("_old_drunk", False)),
            "_old_drunk_flags": bool(data.get("_old_drunk_flags", False)),
            "_old_substances": bool(data.get("_old_substances", False)),
            "_old_window": bool(data.get("_old_window", True)),
            "_old_outline": bool(data.get("_old_outline", True)),
            "_old_bw": bool(data.get("_old_bw", False)),
        }
    return pending


def _kb_from_pending(pending: dict):
    from olddoc import paper_count
    return olddoc_options_kb(
        None,
        stain_count=int(pending.get("_old_stain_count", 0)),
        paper=int(pending.get("_old_paper", 0)),
        paper_total=paper_count(),
        drunk=bool(pending.get("_old_drunk", False)),
        drunk_flags=bool(pending.get("_old_drunk_flags", False)),
        substances=bool(pending.get("_old_substances", False)),
        window=bool(pending.get("_old_window", True)),
        outline=bool(pending.get("_old_outline", True)),
        bw=bool(pending.get("_old_bw", False)),
    )


async def _draft_old_apply(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot, action: str) -> None:
    d = await state.get_data()
    if not d.get("type"):
        await q.message.answer(tr('draft_missing'), parse_mode='HTML')
        return
    data = d.get("page_data") or {}
    from olddoc import (
        ensure_old_meta,
        new_seed,
        cycle_stain_count_step,
        cycle_paper,
        toggle_drunk,
        toggle_drunk_flags,
        toggle_substances,
        toggle_window,
        toggle_outline,
        toggle_bw,
    )
    ensure_old_meta(data)
    pending = _pending_opts(d)

    if action == "apply":
        for k, v in pending.items():
            data[k] = v
        data["_old_stains"] = int(data.get("_old_stain_count", 0) or 0) > 0
        await state.update_data(page_data=data, old_pending=pending)
        await q.message.answer(tr('olddoc_applied'), parse_mode='HTML')
        await show_preview(q.message, state, db, cfg, bot, q.from_user)
        return

    # mutate a temp dict that mirrors pending keys for cycle helpers
    tmp = dict(pending)
    ensure_old_meta(tmp)
    if action == "reseed":
        new_seed(tmp)
        pending["_old_seed"] = tmp["_old_seed"]
    elif action in {"cups", "cups_next"}:
        pending["_old_stain_count"] = cycle_stain_count_step(tmp, 1)
    elif action == "cups_prev":
        pending["_old_stain_count"] = cycle_stain_count_step(tmp, -1)
    elif action in {"paper", "paper_next"}:
        pending["_old_paper"] = cycle_paper(tmp, 1)
    elif action == "paper_prev":
        pending["_old_paper"] = cycle_paper(tmp, -1)
    elif action == "text":
        pending["_old_drunk"] = toggle_drunk(tmp)
    elif action == "flags":
        pending["_old_drunk_flags"] = toggle_drunk_flags(tmp)
    elif action == "sub":
        pending["_old_substances"] = toggle_substances(tmp)
    elif action == "window":
        pending["_old_window"] = toggle_window(tmp)
    elif action == "outline":
        pending["_old_outline"] = toggle_outline(tmp)
    elif action == "bw":
        pending["_old_bw"] = toggle_bw(tmp)
    else:
        return

    await state.update_data(old_pending=pending)
    try:
        await q.message.edit_reply_markup(reply_markup=_kb_from_pending(pending))
    except Exception:
        pass
    await q.answer("ок")


@router.callback_query(
    F.data.in_({
        "old:reseed", "old:cups", "old:cups_next", "old:cups_prev",
        "old:paper", "old:paper_next", "old:paper_prev", "old:text", "old:flags",
        "old:sub", "old:window", "old:outline", "old:bw", "old:apply",
    })
)
async def draft_old_actions(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    action = q.data.split(":", 1)[1]
    if action != "apply":
        await q.answer()
    await _draft_old_apply(q, state, db, cfg, bot, action)


@router.callback_query(NewPage.map_image, F.data.in_({"img:skip", "img:done"}))
async def skip_map_image(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config, bot: Bot) -> None:
    await q.answer()
    await go_theme_or_preview(q.message, state, db, cfg, bot, q.from_user)


@router.callback_query(NewPage.map_image, F.data == "img:back")
async def back_map_image(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    await state.set_state(NewPage.image)
    await ask_images(q, state, db, cfg)


@router.message(NewPage.map_image, F.photo | F.document)
async def take_map_image(msg: Message, state: FSMContext, bot: Bot, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    data = d.get("page_data") or {}
    images = map_images(data)
    ptype = d.get("type") or ""
    max_count = MAX_PAGE_IMAGES
    if len(images) >= max_count:
        await flow_show(msg, state, tr("image_limit", max_count=max_count), image_kb(len(images), ptype, captions=False))
        return
    f = msg.photo[-1] if msg.photo else msg.document
    if not f:
        await flow_show(msg, state, tr("image_only"), image_kb(len(images), ptype))
        return
    size = getattr(f, "file_size", 0) or 0
    if size > cfg.max_image_mb * 1024 * 1024:
        await flow_show(
            msg, state,
            tr("image_bad", error=f"файл больше {cfg.max_image_mb} МБ"),
            image_kb(len(images), ptype),
        )
        return
    from io import BytesIO
    buf = BytesIO()
    try:
        await bot.download(f, destination=buf)
        info = await save_image(buf.getvalue(), msg.from_user.id, cfg.work_dir, cfg.max_image_mb)
    except BadImage as e:
        await flow_show(msg, state, tr("image_bad", error=str(e)), image_kb(len(images), ptype))
        return
    except Exception:
        await flow_show(msg, state, tr("image_bad", error="не удалось скачать файл"), image_kb(len(images), ptype))
        return
    await db.add_media(msg.from_user.id, info.path.name, info.width, info.height)
    images = list(images) + [info.path.name]
    set_map_images(data, images)
    await state.update_data(page_data=data)
    await ask_map_images(msg, state, db, cfg)


@router.callback_query(NewPage.map_image, F.data.startswith("img:rm:"))
async def remove_map_image(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    d = await state.get_data()
    data = d.get("page_data") or {}
    images = map_images(data)
    try:
        i = int(q.data.split(":")[-1])
    except ValueError:
        return
    if 0 <= i < len(images):
        old = images.pop(i)
        set_map_images(data, images)
        await state.update_data(page_data=data)
        if await db.drop_unattached_media(old, q.from_user.id):
            safe_unlink(old, cfg.work_dir, "media_")
    await ask_map_images(q, state, db, cfg)
