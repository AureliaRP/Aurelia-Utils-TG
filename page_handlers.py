from __future__ import annotations

import logging
from contextlib import suppress
from io import BytesIO
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config import Config
from db import Db
from locales import tr
from field_validation import field_error, field_prompt
from log_sink import spawn_created_page_log, spawn_export, spawn_page_deleted
from media import (
    MAX_PAGE_IMAGES,
    BadImage,
    image_caption,
    page_images,
    parliament_party_names,
    safe_unlink,
    save_image,
    set_image_caption,
    set_page_images,
    split_parliament_image_role,
)
from models import Page
from parser import parse_section
from renderer import render_error_text, render_page
from parliament_layout import PARLIAMENT_LAYOUT_VERSION
from states import EditPage, clear_flow
from drafts import park_flow
from templates import get_template
from text_export import send_page_text
from themes import THEMES, get_theme
from version import BOT_NAME
from wiki_layout import WIDE_LAYOUT_VERSION, has_wide_layout
from ui import (
    MY_PAGES,
    delete_kb,
    edit_value_kb,
    fields_kb,
    field_sections_kb,
    flow_show,
    image_caption_kb,
    main_menu,
    page_actions_kb,
    olddoc_options_kb,
    page_image_kb,
    page_parliament_assets_kb,
    pages_kb,
    progress_text,
    render_progress,
    send_png,
    themes_kb,
)

router = Router(name="pages")
log = logging.getLogger(__name__)
IMAGE_CAPTION_LIMIT = 500


def valid_preview(path: str | None, cfg: Config) -> Path | None:
    if not path:
        return None
    root = cfg.work_dir.resolve()
    raw = Path(path)
    p = raw.resolve() if raw.is_absolute() else (root / raw).resolve()
    if p.parent != root or not p.name.startswith("preview_"):
        return None
    return p if p.is_file() else None


def _parliament_assets(data: dict) -> tuple[str | None, list[tuple[str, bool]], dict[str, str], dict[str, str]]:
    images = page_images(data or {})
    captions = {path: image_caption(data or {}, path, i) for i, path in enumerate(images)}
    flag_path: str | None = None
    party_map: dict[str, str] = {}
    fallback: list[str] = []
    for path in images:
        role, clean = split_parliament_image_role(captions.get(path) or "")
        if role == "flag" and flag_path is None:
            flag_path = path
        elif role == "party_logo" and clean:
            party_map[clean.casefold().replace("ё", "е")] = path
        else:
            fallback.append(path)
    if flag_path is None and fallback:
        flag_path = fallback[0]
    names = parliament_party_names(data or {})
    rows = [(name, name.casefold().replace("ё", "е") in party_map) for name in names]
    return flag_path, rows, party_map, captions


async def _show_page_parliament_assets(msg: Message, p: Page, state: FSMContext, note: str | None = None) -> None:
    flag_path, rows, _party_map, _captions = _parliament_assets(p.data)
    ready = sum(1 for _, ok in rows if ok)
    text = (
        "Флаг и логотипы парламента\n\n"
        "Нажми на флаг или нужную партию\n"
        "Потом пришли новую картинку\n\n"
        f"Флаг страны {'готов' if flag_path else 'не задан'}\n"
        f"Логотипы партий {ready}/{len(rows)}"
    )
    if note:
        text = note + "\n\n" + text
    await state.set_state(EditPage.image)
    await state.update_data(page_id=p.id, image_mode="parliament_assets", parliament_target=None)
    await msg.answer(text, reply_markup=page_parliament_assets_kb(p.id, bool(flag_path), rows))


async def render_saved(
    msg: Message,
    p: Page,
    db: Db,
    cfg: Config,
    document: bool = False,
    *,
    replace: int | None = None,
) -> Path | None:
    path = valid_preview(p.preview_path, cfg)
    old_brand = p.data.get("_render_brand") != BOT_NAME
    old_wide = (
        has_wide_layout(p.type, p.theme)
        and p.data.get("_horizontal") is True
        and p.data.get("_wide_layout") != WIDE_LAYOUT_VERSION
    )
    if old_brand or old_wide:
        path = None
    if p.type == "parliament" and p.data.get("_parliament_layout") != PARLIAMENT_LAYOUT_VERSION:
        path = None
    if p.type == "superevent":
        from hoi4_renderer import LAYOUT_VERSION
        if p.data.get("_hoi4_layout") != LAYOUT_VERSION:
            path = None
    if p.type == "stamp":
        from stamp_renderer import STAMP_LAYOUT_VERSION
        if p.data.get("_stamp_layout") != STAMP_LAYOUT_VERSION:
            path = None
    wait = None
    if not path:
        wait = await msg.answer(progress_text(8))
        try:
            s = await db.get_settings(p.owner_id)
            path = await render_progress(
                wait,
                render_page(
                    p,
                    cfg.work_dir,
                    s.quality,
                    watermark=s.watermark,
                    font_key=getattr(s, "font", "default") or "default",
                    user_id=p.owner_id,
                ),
            )
            old = p.preview_path
            p.preview_path = path.name
            if await db.update_page(p) and (old_brand or old_wide) and old != p.preview_path:
                safe_unlink(old, cfg.work_dir, "preview_")
            if msg.from_user:
                spawn_created_page_log(msg.bot, cfg, p, msg.from_user, path)
        except Exception as e:
            log.exception("saved page render failed: page=%s user=%s", p.id, p.owner_id)
            await msg.answer(tr('render_error', error=render_error_text(e)), parse_mode='HTML')
            return None
        finally:
            if wait:
                with suppress(TelegramBadRequest):
                    await wait.delete()

    caption = tr("page_caption", title=p.title, theme=get_theme(p.theme).name)
    markup = None if document else page_actions_kb(p.id, p.type, p.theme, horizontal=p.data.get("_horizontal") is True)
    await send_png(msg, path, caption, markup, document, replace=replace)
    return path


async def get_owned(q: CallbackQuery, db: Db, page_id: int) -> Page | None:
    p = await db.get_page(page_id, q.from_user.id)
    if not p:
        await q.message.answer(tr('page_not_found'), parse_mode='HTML')
    return p


async def show_pages(msg: Message, db: Db, user_id: int) -> None:
    pages = await db.search_pages(user_id, limit=9)
    await msg.answer(tr("pages_title") if pages else tr("pages_empty"), reply_markup=pages_kb(pages[:8], has_more=len(pages) > 8), parse_mode="HTML")


@router.message(Command("my_pages"))
@router.message(F.text.in_({MY_PAGES, "📚 Мои страницы"}))
async def my_pages(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    await park_flow(state, msg.from_user.id, db, cfg)
    await show_pages(msg, db, msg.from_user.id)


@router.callback_query(F.data == "pages:list")
async def page_list_callback(
    q: CallbackQuery, state: FSMContext, db: Db, cfg: Config
) -> None:
    await q.answer()
    await park_flow(state, q.from_user.id, db, cfg)
    await show_pages(q.message, db, q.from_user.id)


@router.callback_query(F.data.startswith("p:o:"))
async def open_page(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    await park_flow(state, q.from_user.id, db, cfg)
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await get_owned(q, db, page_id)
    if p:
        await render_saved(q.message, p, db, cfg)


@router.callback_query(F.data.startswith("p:e:"))
async def edit_page(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    await park_flow(state, q.from_user.id, db, cfg)
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await get_owned(q, db, page_id)
    if not p:
        return
    await q.message.answer(
        tr("fields_title"),
        reply_markup=field_sections_kb(get_template(p.type, p.data), p.data, p.id),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("fields:p:"))
async def saved_fields_page(q: CallbackQuery, db: Db) -> None:
    await q.answer()
    _, _, page_id, offset = q.data.split(":")
    p = await get_owned(q, db, int(page_id))
    if p:
        await q.message.answer(tr("fields_title"), reply_markup=fields_kb(get_template(p.type, p.data), p.data, p.id, int(offset)), parse_mode="HTML")


@router.callback_query(F.data.startswith("pe:"))
async def choose_page_field(q: CallbackQuery, state: FSMContext, db: Db) -> None:
    await q.answer()
    parts = q.data.split(":")
    if len(parts) < 4:
        return
    page_id = int(parts[1])
    kind = parts[2]
    p = await get_owned(q, db, page_id)
    if not p:
        return

    label = "Поле"
    edit: dict = {"page_id": page_id, "edit_kind": kind}
    if kind == "s":
        i = int(parts[3])
        tpl = get_template(p.type, p.data)
        if not 0 <= i < len(tpl.fields):
            return
        f = tpl.fields[i]
        edit.update(edit_key=f.key)
        label = f.label
    elif kind == "c":
        i = int(parts[3])
        items = p.data.get("custom_fields") or []
        if not 0 <= i < len(items):
            return
        edit.update(edit_i=i)
        label = items[i].get("name", "Свое поле")
    elif kind == "h":
        i = int(parts[3])
        sections = p.data.get("sections") or []
        if not 0 <= i < len(sections):
            return
        edit.update(edit_i=i)
        label = "Название раздела"
    elif kind == "x" and len(parts) == 5:
        i, j = int(parts[3]), int(parts[4])
        sections = p.data.get("sections") or []
        if not 0 <= i < len(sections) or not 0 <= j < len(sections[i].get("fields") or []):
            return
        edit.update(edit_i=i, edit_j=j)
        label = sections[i]["fields"][j].get("name", "Поле")
    else:
        return

    await state.update_data(**edit)
    await state.set_state(EditPage.value)
    prompt=tr("edit_value",label=label)+field_prompt(p.type,edit.get("edit_key"),(p.data or {}).get(edit.get("edit_key")))
    markup = edit_value_kb(f"p:e:{page_id}",f"p:o:{page_id}")
    if p.type == "stamp":
        from stamp_controls import option_kb
        markup = option_kb(edit.get("edit_key"), f"p{page_id}", markup)
    await q.message.answer(prompt,reply_markup=markup,parse_mode="HTML")


async def save_and_render(msg: Message, p: Page, db: Db, cfg: Config) -> None:
    safe_unlink(p.preview_path, cfg.work_dir, "preview_")
    p.preview_path = None
    await db.update_page(p)
    await msg.answer(tr('field_saved'), parse_mode='HTML')
    await render_saved(msg, p, db, cfg)


@router.message(EditPage.value)
async def take_page_value(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    if not msg.text:
        await msg.answer(tr('text_only'), parse_mode='HTML')
        return
    s = msg.text.strip()
    d = await state.get_data()
    p = await db.get_page(int(d["page_id"]), msg.from_user.id)
    if not p:
        await state.clear()
        await msg.answer(tr('page_not_found'), parse_mode='HTML')
        return

    kind = d["edit_kind"]
    value = "" if s == "-" else s
    error=field_error(p.type,d.get("edit_key") if kind=="s" else None,value)
    if error:
        await msg.answer(error,reply_markup=edit_value_kb(f"p:e:{p.id}"))
        return
    if len(s)>3800:
        await msg.answer(tr('too_long',limit=3800),parse_mode='HTML')
        return
    if kind == "s":
        key = d["edit_key"]
        if key == "title" and not value:
            await msg.answer(tr('title_required'), parse_mode='HTML')
            return
        if key == "image_caption" and page_images(p.data):
            set_image_caption(p.data, page_images(p.data)[0], value)
        elif value:
            p.data[key] = value
        else:
            p.data.pop(key, None)
        if key == "title":
            p.title = value
    elif kind == "c":
        i = int(d["edit_i"])
        if value:
            p.data["custom_fields"][i]["value"] = value
        else:
            p.data["custom_fields"].pop(i)
    elif kind == "h":
        if not value:
            await msg.answer(tr('section_title_empty'), parse_mode='HTML')
            return
        p.data["sections"][int(d["edit_i"])]["title"] = value[:120]
    elif kind == "x":
        i, j = int(d["edit_i"]), int(d["edit_j"])
        if value:
            p.data["sections"][i]["fields"][j]["value"] = value
        else:
            p.data["sections"][i]["fields"].pop(j)

    await state.clear()
    safe_unlink(p.preview_path, cfg.work_dir, "preview_")
    p.preview_path = None
    await db.update_page(p)
    await msg.answer(tr("field_saved") + "\n\n" + tr("fields_title"), reply_markup=field_sections_kb(get_template(p.type, p.data), p.data, p.id), parse_mode="HTML")


@router.callback_query(F.data.startswith("pa:"))
async def page_add(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    _, raw_id, action = q.data.split(":")
    page_id = int(raw_id)
    p = await get_owned(q, db, page_id)
    if not p:
        return
    await state.update_data(page_id=page_id)

    if action == "custom":
        if len(p.data.get("custom_fields") or []) >= 20:
            await q.message.answer(tr('limit_reached'), parse_mode='HTML')
            return
        await state.set_state(EditPage.custom_name)
        await q.message.answer(tr('custom_name'), reply_markup=edit_value_kb(f'p:e:{page_id}', f'p:o:{page_id}'), parse_mode='HTML')
    elif action == "section":
        if len(p.data.get("sections") or []) >= 6:
            await q.message.answer(tr('limit_reached'), parse_mode='HTML')
            return
        await state.set_state(EditPage.section)
        await q.message.answer(tr('section_prompt'), reply_markup=edit_value_kb(f'p:e:{page_id}', f'p:o:{page_id}'), parse_mode='HTML')
    elif action == "image":
        if p.type == "parliament":
            await _show_page_parliament_assets(q.message, p, state)
            return
        await state.set_state(EditPage.image)
        tpl = get_template(p.type, p.data)
        count = len(page_images(p.data))
        max_c = 1 if p.type in ("news", "superevent", "mirotorets", "stamp") else MAX_PAGE_IMAGES
        if p.type in ("news", "superevent", "mirotorets", "stamp"):
            text = (
                f"Кинь одну картинку к новости\n"
                f"PNG JPEG или WEBP до {cfg.max_image_mb} МБ\n\n"
                f"Сейчас: {count}/{max_c}"
            )
        else:
            text = tr(
                "send_image",
                label=tpl.image_label.lower(),
                max_mb=cfg.max_image_mb,
                count=count,
                max_count=max_c,
            )
        await q.message.answer(text, reply_markup=page_image_kb(page_id, count, p.type))


@router.message(EditPage.custom_name)
async def page_custom_name(msg: Message, state: FSMContext) -> None:
    if not msg.text or not msg.text.strip():
        await msg.answer(tr('custom_name'), parse_mode='HTML')
        return
    name = msg.text.strip()[:100]
    d = await state.get_data()
    await state.update_data(custom_name=name)
    await state.set_state(EditPage.custom_value)
    await msg.answer(tr('custom_value', name=name), reply_markup=edit_value_kb(f"p:e:{d['page_id']}", f"p:o:{d['page_id']}"), parse_mode='HTML')


@router.message(EditPage.custom_value)
async def page_custom_value(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    if not msg.text or not msg.text.strip():
        await msg.answer(tr('empty_value'), parse_mode='HTML')
        return
    d = await state.get_data()
    p = await db.get_page(int(d["page_id"]), msg.from_user.id)
    if not p:
        await state.clear()
        await msg.answer(tr('page_not_found'), parse_mode='HTML')
        return
    p.data.setdefault("custom_fields", []).append(
        {"name": d["custom_name"], "value": msg.text.strip()[:3800]}
    )
    await state.clear()
    await save_and_render(msg, p, db, cfg)


@router.message(EditPage.section)
async def page_section(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    sec = parse_section(msg.text or "")
    if not sec:
        await msg.answer(tr('section_bad'), parse_mode='HTML')
        return
    d = await state.get_data()
    p = await db.get_page(int(d["page_id"]), msg.from_user.id)
    if not p:
        await state.clear()
        await msg.answer(tr('page_not_found'), parse_mode='HTML')
        return
    total = sum(len(x.get("fields") or []) for x in p.data.get("sections") or [])
    if total + len(sec["fields"]) > 40:
        await msg.answer(tr('limit_reached'), parse_mode='HTML')
        return
    p.data.setdefault("sections", []).append(sec)
    await state.clear()
    await save_and_render(msg, p, db, cfg)


@router.callback_query(F.data.startswith("ppimg:"))
async def page_parliament_asset_action(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    parts = q.data.split(":")
    if len(parts) < 3:
        return
    page_id = int(parts[1])
    p = await get_owned(q, db, page_id)
    if not p or p.type != "parliament":
        return
    action = parts[2]

    if action == "done":
        await state.clear()
        await render_saved(q.message, p, db, cfg)
        return

    if action == "flag":
        await state.set_state(EditPage.image)
        await state.update_data(page_id=page_id, image_mode="parliament_assets", parliament_target="flag")
        await q.message.answer("Пришли новый флаг страны")
        return

    if action == "set" and len(parts) == 4:
        names = _parliament_party_names(p.data)
        i = int(parts[3])
        if not 0 <= i < len(names):
            return
        name = names[i]
        await state.set_state(EditPage.image)
        await state.update_data(page_id=page_id, image_mode="parliament_assets", parliament_target=f"party:{name}")
        await q.message.answer(f"Пришли новый логотип партии\n{name}")
        return

    if action == "rm" and len(parts) == 4:
        flag_path, rows, party_map, captions = _parliament_assets(p.data)
        key = parts[3]
        target_path = None
        if key == "flag":
            target_path = flag_path
        else:
            names = _parliament_party_names(p.data)
            i = int(key)
            if 0 <= i < len(names):
                target_path = party_map.get(names[i].casefold().replace("ё", "е"))
        if target_path:
            images = [x for x in page_images(p.data) if x != target_path]
            set_page_images(p.data, images)
            safe_unlink(p.preview_path, cfg.work_dir, "preview_")
            p.preview_path = None
            await db.update_page(p)
            if await db.drop_media_if_unused(target_path, q.from_user.id):
                safe_unlink(target_path, cfg.work_dir, "media_")
            await _show_page_parliament_assets(q.message, p, state, "Удалил")
        else:
            await _show_page_parliament_assets(q.message, p, state)
        return


@router.message(EditPage.image)
async def page_image(msg: Message, state: FSMContext, bot: Bot, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    p = await db.get_page(int(d["page_id"]), msg.from_user.id)
    if not p:
        await state.clear()
        await msg.answer(tr('page_not_found'), parse_mode='HTML')
        return
    images = page_images(p.data)
    if p.type == "parliament" and d.get("image_mode") == "parliament_assets":
        target = str(d.get("parliament_target") or "").strip()
        if not target:
            await _show_page_parliament_assets(msg, p, state, "Сначала выбери флаг страны или партию")
            return

        f = msg.photo[-1] if msg.photo else msg.document
        if not f:
            await _show_page_parliament_assets(msg, p, state, "Нужна картинка")
            return
        size = getattr(f, "file_size", 0) or 0
        if size > cfg.max_image_mb * 1024 * 1024:
            await _show_page_parliament_assets(msg, p, state, f"Файл больше {cfg.max_image_mb} МБ")
            return

        buf = BytesIO()
        try:
            await bot.download(f, destination=buf)
            info = await save_image(buf.getvalue(), msg.from_user.id, cfg.work_dir, cfg.max_image_mb)
        except BadImage as e:
            await _show_page_parliament_assets(msg, p, state, str(e))
            return
        except Exception:
            log.exception("parliament asset download failed for user %s", msg.from_user.id)
            await _show_page_parliament_assets(msg, p, state, "Не удалось скачать файл")
            return

        old_flag, _rows, party_map, _captions = _parliament_assets(p.data)
        replace_path = None
        if target == "flag":
            replace_path = old_flag
            caption = "flag"
            label = "Флаг страны"
        else:
            party_name = target.split(":", 1)[1].strip()
            replace_path = party_map.get(party_name.casefold().replace("ё", "е"))
            caption = f"party: {party_name}"
            label = party_name

        new_images = [x for x in images if x != replace_path]
        new_images.append(info.path.name)
        set_page_images(p.data, new_images)
        set_image_caption(p.data, info.path.name, caption)
        safe_unlink(p.preview_path, cfg.work_dir, "preview_")
        p.preview_path = None
        await db.add_media(msg.from_user.id, info.path.name, info.width, info.height, p.id)
        await db.update_page(p)
        if replace_path and replace_path != info.path.name:
            if await db.drop_media_if_unused(replace_path, msg.from_user.id):
                safe_unlink(replace_path, cfg.work_dir, "media_")
        await state.update_data(parliament_target=None)
        await _show_page_parliament_assets(msg, p, state, f"Сохранил\n{label}")
        return

    max_c = 1 if p.type in ("news", "superevent", "mirotorets", "stamp") else MAX_PAGE_IMAGES
    if len(images) >= max_c and p.type not in ("news", "superevent", "mirotorets", "stamp"):
        await msg.answer(tr('image_limit', max_count=max_c), reply_markup=page_image_kb(p.id, len(images), p.type), parse_mode='HTML')
        return

    f = msg.photo[-1] if msg.photo else msg.document
    if not f:
        await msg.answer(tr('image_only'), reply_markup=page_image_kb(p.id, len(images), p.type), parse_mode='HTML')
        return
    size = getattr(f, "file_size", 0) or 0
    if size > cfg.max_image_mb * 1024 * 1024:
        await msg.answer(tr('image_bad', error=f'файл больше {cfg.max_image_mb} МБ'), reply_markup=page_image_kb(p.id, len(images), p.type), parse_mode='HTML')
        return

    buf = BytesIO()
    try:
        await bot.download(f, destination=buf)
        info = await save_image(buf.getvalue(), msg.from_user.id, cfg.work_dir, cfg.max_image_mb)
    except BadImage as e:
        await msg.answer(tr('image_bad', error=str(e)), reply_markup=page_image_kb(p.id, len(images), p.type), parse_mode='HTML')
        return
    except Exception:
        log.exception("page image download failed for user %s", msg.from_user.id)
        await msg.answer(tr('image_bad', error='не удалось скачать файл'), reply_markup=page_image_kb(p.id, len(images), p.type), parse_mode='HTML')
        return

    if p.type in ("news", "superevent", "mirotorets", "stamp"):
        images = [info.path.name]
    else:
        images.append(info.path.name)
    set_page_images(p.data, images)
    safe_unlink(p.preview_path, cfg.work_dir, "preview_")
    p.preview_path = None
    await db.add_media(msg.from_user.id, info.path.name, info.width, info.height, p.id)
    await db.update_page(p)
    if p.type in ("news", "superevent", "mirotorets", "stamp"):
        await msg.answer(
            f"Картинку поставил {len(images)}/1\nМожешь нажать Готово",
            reply_markup=page_image_kb(p.id, len(images), p.type),
        )
        return
    await state.update_data(
        page_id=p.id,
        caption_path=info.path.name,
        caption_i=len(images) - 1,
    )
    await state.set_state(EditPage.image_caption)
    await msg.answer(
        tr("image_saved", count=len(images), max_count=MAX_PAGE_IMAGES)
        + "\n\n"
        + tr("image_caption_prompt", number=len(images), limit=IMAGE_CAPTION_LIMIT),
        reply_markup=image_caption_kb(p.id),
    )


@router.callback_query(F.data.startswith("pi:"))
async def page_image_action(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    parts = q.data.split(":")
    if len(parts) < 3:
        return
    page_id = int(parts[1])
    p = await get_owned(q, db, page_id)
    if not p:
        await state.clear()
        return
    images = page_images(p.data)
    action = parts[2]

    if action == "done":
        await state.clear()
        await render_saved(q.message, p, db, cfg)
        return
    if action == "cap" and len(parts) == 4:
        if p.type in ("news", "superevent", "mirotorets", "stamp"):
            return
        i = int(parts[3])
        if not 0 <= i < len(images):
            return
        path = images[i]
        await state.update_data(page_id=page_id, caption_path=path, caption_i=i)
        await state.set_state(EditPage.image_caption)
        s = tr("image_caption_prompt", number=i + 1, limit=IMAGE_CAPTION_LIMIT)
        current = image_caption(p.data, path, i)
        if current:
            s += "\n\n" + tr("current_value", value=current[:500])
        await q.message.answer(s, reply_markup=image_caption_kb(page_id))
        return
    if action != "rm" or len(parts) != 4:
        return

    i = int(parts[3])
    if not 0 <= i < len(images):
        return
    old = images.pop(i)
    set_page_images(p.data, images)
    safe_unlink(p.preview_path, cfg.work_dir, "preview_")
    p.preview_path = None
    await db.update_page(p)
    if await db.drop_media_if_unused(old, q.from_user.id):
        safe_unlink(old, cfg.work_dir, "media_")
    await q.message.answer(tr('image_removed', number=i + 1, count=len(images)), reply_markup=page_image_kb(page_id, len(images), p.type), parse_mode='HTML')


@router.message(EditPage.image_caption)
async def take_page_image_caption(msg: Message, state: FSMContext, db: Db, cfg: Config) -> None:
    d = await state.get_data()
    page_id = int(d["page_id"])
    if not msg.text:
        await msg.answer(tr('text_only'), reply_markup=image_caption_kb(page_id), parse_mode='HTML')
        return
    s = msg.text.strip()
    if not s:
        await msg.answer(tr('empty_value'), reply_markup=image_caption_kb(page_id), parse_mode='HTML')
        return
    if len(s) > IMAGE_CAPTION_LIMIT:
        await msg.answer(tr('too_long', limit=IMAGE_CAPTION_LIMIT), reply_markup=image_caption_kb(page_id), parse_mode='HTML')
        return

    p = await db.get_page(page_id, msg.from_user.id)
    if not p:
        await state.clear()
        await msg.answer(tr('page_not_found'), parse_mode='HTML')
        return
    images = page_images(p.data)
    path = str(d.get("caption_path") or "")
    if path not in images:
        await state.set_state(EditPage.image)
        await msg.answer(tr('images_continue'), reply_markup=page_image_kb(page_id, len(images), p.type), parse_mode='HTML')
        return

    set_image_caption(p.data, path, s)
    safe_unlink(p.preview_path, cfg.work_dir, "preview_")
    p.preview_path = None
    await db.update_page(p)
    await state.update_data(page_id=page_id, caption_path=None, caption_i=None)
    await state.set_state(EditPage.image)
    await msg.answer(tr('image_caption_saved'), reply_markup=page_image_kb(page_id, len(images), p.type), parse_mode='HTML')


@router.callback_query(EditPage.image_caption, F.data.startswith("pc:"))
async def page_image_caption_action(
    q: CallbackQuery,
    state: FSMContext,
    db: Db,
    cfg: Config,
) -> None:
    await q.answer()
    _, raw_id, action = q.data.split(":")
    page_id = int(raw_id)
    p = await get_owned(q, db, page_id)
    if not p:
        await state.clear()
        return

    d = await state.get_data()
    images = page_images(p.data)
    path = str(d.get("caption_path") or "")
    text = tr("images_continue")
    if action == "skip" and path in images:
        set_image_caption(p.data, path, "")
        safe_unlink(p.preview_path, cfg.work_dir, "preview_")
        p.preview_path = None
        await db.update_page(p)
        text = tr("image_caption_skipped")

    await state.update_data(page_id=page_id, caption_path=None, caption_i=None)
    await state.set_state(EditPage.image)
    await q.message.answer(text, reply_markup=page_image_kb(page_id, len(images), p.type))


@router.callback_query(F.data.startswith("p:t:"))
async def page_theme(q: CallbackQuery, db: Db) -> None:
    await q.answer()
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await get_owned(q, db, page_id)
    if p:
        if p.type == "stamp":
            from stamp_controls import settings_kb
            await q.message.answer("Оформление печати", reply_markup=settings_kb(f"p{page_id}"))
            return
        await q.message.answer(tr("choose_theme"), reply_markup=themes_kb(f"pt:{page_id}", p.theme, p.type), parse_mode="HTML")


@router.callback_query(F.data.startswith("pt:"))
async def set_page_theme(q: CallbackQuery, db: Db, cfg: Config) -> None:
    await q.answer()
    _, raw_id, theme = q.data.split(":")
    page_id = int(raw_id)
    p = await get_owned(q, db, page_id)
    if not p:
        return
    if theme == "back":
        await render_saved(q.message, p, db, cfg)
        return
    if theme not in THEMES:
        return
    from themes import theme_allowed
    if not theme_allowed(theme, p.type):
        await q.message.answer("Тема Старый документ пока доступна только для стран")
        return
    safe_unlink(p.preview_path, cfg.work_dir, "preview_")
    p.theme = theme
    p.preview_path = None
    await db.update_page(p)
    await render_saved(q.message, p, db, cfg)


@router.callback_query(F.data.startswith("p:txt:"))
async def text_page(q: CallbackQuery, db: Db) -> None:
    await q.answer()
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await get_owned(q, db, page_id)
    if p:
        await send_page_text(q.message, p, page_actions_kb(p.id, p.type, p.theme, horizontal=p.data.get("_horizontal") is True))


@router.callback_query(F.data.regexp(r"^p:wide:\d+:[01]$"))
async def page_layout(q: CallbackQuery, db: Db, cfg: Config) -> None:
    _, _, raw_id, value = q.data.split(":")
    p = await db.get_page(int(raw_id), q.from_user.id)
    if not p:
        await q.answer(tr("page_not_found"), show_alert=True)
        return
    if not has_wide_layout(p.type, p.theme):
        await q.answer("У этого шаблона своя верстка", show_alert=True)
        return
    await q.answer()
    horizontal = value == "1"
    if horizontal != (p.data.get("_horizontal") is True):
        old = p.preview_path
        p.data["_horizontal"] = horizontal
        p.preview_path = None
        if not await db.update_page(p):
            return
        safe_unlink(old, cfg.work_dir, "preview_")
    await render_saved(q.message, p, db, cfg, replace=q.message.message_id)


@router.callback_query(F.data.startswith("p:c:"))
async def copy_page(q: CallbackQuery, db: Db) -> None:
    await q.answer()
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await db.copy_page(page_id, q.from_user.id)
    if not p:
        await q.message.answer(tr('page_not_found'), parse_mode='HTML')
        return
    for path in page_images(p.data):
        await db.attach_media(path, p.id, q.from_user.id)
    markup = page_actions_kb(p.id, p.type, p.theme, horizontal=p.data.get("_horizontal") is True)
    await q.message.answer(tr("copied", title=p.title), reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data.startswith("p:x:"))
async def export_page(q: CallbackQuery, db: Db, cfg: Config) -> None:
    await q.answer()
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await get_owned(q, db, page_id)
    if p:
        spawn_export(q.bot, cfg, q.from_user, p)
        await render_saved(q.message, p, db, cfg, document=True)


@router.callback_query(F.data.startswith("p:d:"))
async def ask_delete(q: CallbackQuery, db: Db) -> None:
    await q.answer()
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await get_owned(q, db, page_id)
    if p:
        await q.message.answer(tr('delete_confirm', title=p.title), reply_markup=delete_kb(page_id), parse_mode='HTML')


@router.callback_query(F.data.startswith("pd:") & F.data.endswith(":yes"))
async def delete_page(q: CallbackQuery, state: FSMContext, db: Db, cfg: Config) -> None:
    await q.answer()
    page_id = int(q.data.split(":")[1])
    p = await get_owned(q, db, page_id)
    if not p:
        return
    ok = await db.delete_page(page_id, q.from_user.id)
    if ok:
        spawn_page_deleted(q.bot, cfg, q.from_user, p)
        safe_unlink(p.preview_path, cfg.work_dir, "preview_")
        for path in page_images(p.data):
            if await db.drop_media_if_unused(path, q.from_user.id):
                safe_unlink(path, cfg.work_dir, "media_")
        await state.clear()
        await q.message.answer(tr('deleted'), reply_markup=main_menu(), parse_mode='HTML')




@router.callback_query(F.data.startswith("p:old:"))
async def page_olddoc_menu(q: CallbackQuery, db: Db) -> None:
    await q.answer()
    page_id = int(q.data.rsplit(":", 1)[1])
    p = await get_owned(q, db, page_id)
    if not p:
        return
    from olddoc import ensure_old_meta, paper_count
    ensure_old_meta(p.data)
    await q.message.answer(tr('olddoc_pick', seed=p.data.get('_old_seed', 0), paper=int(p.data.get('_old_paper', 0)) + 1, cups=p.data.get('_old_stain_count', 0), text='пьяный' if p.data.get('_old_drunk') else 'обычный', flags='пьяные' if p.data.get('_old_drunk_flags') else 'обычные', sub='вкл' if p.data.get('_old_substances') else 'выкл', window='вкл' if p.data.get('_old_window', True) else 'выкл', outline='вкл' if p.data.get('_old_outline', True) else 'выкл', bw='вкл' if p.data.get('_old_bw') else 'выкл'), reply_markup=olddoc_options_kb(page_id, stain_count=int(p.data.get('_old_stain_count', 0)), paper=int(p.data.get('_old_paper', 0)), paper_total=paper_count(), drunk=bool(p.data.get('_old_drunk', False)), drunk_flags=bool(p.data.get('_old_drunk_flags', False)), substances=bool(p.data.get('_old_substances', False)), window=bool(p.data.get('_old_window', True)), outline=bool(p.data.get('_old_outline', True)), bw=bool(p.data.get('_old_bw', False))), parse_mode='HTML')


@router.callback_query(
    F.data.func(
        lambda d: isinstance(d, str)
        and d.startswith("old:")
        and d.count(":") == 2
        and d.split(":")[1].isdigit()
        and d.split(":")[2] in {
            "reseed", "cups", "cups_next", "cups_prev",
            "paper", "paper_next", "paper_prev", "text", "flags",
            "sub", "window", "outline", "bw", "apply",
        }
    )
)
async def page_old_actions(q: CallbackQuery, db: Db, cfg: Config) -> None:
    parts = (q.data or "").split(":")
    await q.answer()
    page_id = int(parts[1])
    action = parts[2]
    p = await get_owned(q, db, page_id)
    if not p:
        return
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
        paper_count,
    )
    ensure_old_meta(p.data)

    # pending stored on page data under _old_pending
    pending = p.data.get("_old_pending")
    if not isinstance(pending, dict) or action == "apply" and not pending:
        pending = {
            "_old_seed": p.data.get("_old_seed"),
            "_old_stain_count": int(p.data.get("_old_stain_count", 0)),
            "_old_paper": int(p.data.get("_old_paper", 0)),
            "_old_drunk": bool(p.data.get("_old_drunk", False)),
            "_old_drunk_flags": bool(p.data.get("_old_drunk_flags", False)),
            "_old_substances": bool(p.data.get("_old_substances", False)),
            "_old_window": bool(p.data.get("_old_window", True)),
            "_old_outline": bool(p.data.get("_old_outline", True)),
            "_old_bw": bool(p.data.get("_old_bw", False)),
        }

    if action == "apply":
        for k, v in pending.items():
            p.data[k] = v
        p.data["_old_stains"] = int(p.data.get("_old_stain_count", 0) or 0) > 0
        p.data.pop("_old_pending", None)
        safe_unlink(p.preview_path, cfg.work_dir, "preview_")
        p.preview_path = None
        await db.update_page(p)
        await q.message.answer(tr('olddoc_applied'), parse_mode='HTML')
        await render_saved(q.message, p, db, cfg)
        return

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

    p.data["_old_pending"] = pending
    await db.update_page(p)
    kb = olddoc_options_kb(
        page_id,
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
    try:
        await q.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
