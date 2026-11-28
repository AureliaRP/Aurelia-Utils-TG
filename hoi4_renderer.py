"""HOI4 cards assembled from the author's PSD artwork. No Photoshop at runtime."""

from __future__ import annotations

import math
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageChops

from media import page_images
from templates import hoi4_mode
from version import BOT_NAME

ASSETS = Path(__file__).resolve().parent / "assets" / "hoi4"
LAYOUT_VERSION = 20
INK = "#dbe4e5"

# Font sizes in rendered pixels. Larger fields get more room; text_box
# still reduces the size for long content instead of drawing over the PSD.
STATE_TEXT_SIZES = {
    "tno": {
        "title": 28, "alliance": 26, "leader": 28,
        "party": 31, "ideology": 31, "elections": 30, "focus": 34,
    },
    "tfr": {
        "title": 27, "alliance": 26, "leader": 27,
        "party": 29, "ideology": 29, "elections": 29, "focus": 34,
    },
}
EVENT_QUOTE_SIZE = {"tno": 44, "tfr": 27}
EVENT_BUTTON_SIZE = {"tno": 38, "tfr": 32}


class Hoi4TextOverflow(ValueError):
    pass


def style_for(page):
    return "tno" if page.theme == "tno" else "tfr"


def image_roles(data):
    roles = dict(data.get("hoi4_media") or {})
    # Existing superevents had a single untagged image.
    images = page_images(data)
    if images and "hoi4_media" not in data:
        roles["event"] = images[0]
    return roles


def media_roles(data):
    mode = hoi4_mode(data)
    roles = {}
    if mode in ("state", "all"):
        roles.update(
            flag="Флаг",
            portrait="Портрет лидера",
            ideology="Значок идеологии",
            alliance="Значок альянса",
            focus="Значок фокуса",
        )
    if mode in ("event", "all"):
        roles["event"] = "Картинка суперевента"
    if mode in ("news", "all"):
        roles["news"] = "Фото газеты" if data.get("hoi4_style") == "tno" else "Фото новости"
    return roles


def font(style, size, role="body"):
    if role == "tfr_news_title":
        here = Path(__file__).resolve().parent
        try:
            return ImageFont.truetype(str(here / "ETORO-VF-V0.8.TTF"), size)
        except OSError:
            return ImageFont.truetype(str(here / "PixeloidSans-Bold.otf"), size)
    elif role == "news":
        name = ASSETS / "OldTyper.ttf"
    elif style == "tno":
        name = ASSETS / ("Aldrich.ttf" if role == "title" else "Bombardier.ttf")
    else:
        name = Path(__file__).resolve().parent / "PixeloidSans.otf"
    return ImageFont.truetype(str(name), size)


def wrap(text, face, width):
    lines = []
    for para in str(text).replace("\r", "\n").split("\n"):
        if not para:
            lines.append("")
            continue
        current = ""
        for word in para.split():
            if current and face.getlength(current + " " + word) > width:
                lines.append(current)
                current = ""
            # Split even a single long token; never let it escape its box.
            for char in (" " if current else "") + word:
                if current and face.getlength(current + char) > width:
                    lines.append(current)
                    current = ""
                current += char
        lines.append(current)
    return lines or [""]


def text_box(
    canvas,
    text,
    box,
    style,
    size,
    label,
    *,
    minimum=12,
    fill=INK,
    align="left",
    role="body",
    valign="center",
    line_height=None,
):
    text = str(text or "").strip()
    if not text:
        return
    x0, y0, x1, y1 = box
    width, height = x1 - x0, y1 - y0
    for px in range(size, minimum - 1, -1):
        face = font(style, px, role)
        lines = wrap(text, face, width)
        ascent, descent = face.getmetrics()
        step = (
            round(line_height * px / size)
            if line_height
            else ascent + descent + max(2, px // 6)
        )
        if len(lines) * step <= height:
            break
    else:
        raise Hoi4TextOverflow(
            f'Поле "{label}" не помещается. Сократи текст или выбери другой формат'
        )
    draw = ImageDraw.Draw(canvas)
    y = y0 if valign == "top" else y0 + (height - len(lines) * step) // 2
    for line in lines:
        w = face.getlength(line)
        x = (
            x0 + (width - w) / 2
            if align == "center"
            else x1 - w if align == "right" else x0
        )
        draw.text((x, y), line, font=face, fill=fill, anchor="lt", stroke_width=0)
        y += step


def asset(name, scale=1):
    with Image.open(ASSETS / (name + ".png")) as source:
        result = source.copy()
    if scale != 1:
        result = result.resize(
            (result.width * scale, result.height * scale), Image.Resampling.LANCZOS
        )
    return result


def scaled(box, scale):
    return tuple(round(x * scale) for x in box)


# Per-style bleed in original PSD pixels, applied above native PSD bezels.
# TFR artwork is exported at 2x, so its margins are scaled by factor.
ICON_BLEED = {
    "tno": {
        "ideology": (12, 12, 12, 12),
        "alliance": (10, 11, 10, 11),
        "focus": (24, 16, 24, 16),
    },
    "tfr": {
        "ideology": (9, 9, 9, 9),
        "alliance": (7, 8, 7, 8),
        "focus": (16, 12, 16, 12),
    },
}


def icon_display_box(box, role, style, factor, canvas_size):
    """Project ideology, alliance and focus emblems beyond both HOI4 frames."""
    offsets = ICON_BLEED.get(style, {}).get(role)
    if offsets is None:
        return box
    left, top, right, bottom = (value * factor for value in offsets)
    width, height = canvas_size
    return (
        max(0, box[0] - left),
        max(0, box[1] - top),
        min(width, box[2] + right),
        min(height, box[3] + bottom),
    )


# Keep ideology/alliance at 130%; make focus slightly smaller at 120%.
# Image size is scaled, not just the overflow padding. Off-canvas rectangles
# are cropped only when compositing onto the full card.
ICON_RENDER_SCALE = 1.3
FOCUS_RENDER_SCALE = 1.2


def scaled_icon_box(box, role, style, factor, canvas_size):
    cell = icon_display_box(box, role, style, factor, canvas_size)
    if role not in ("ideology", "alliance", "focus"):
        return cell
    x0, y0, x1, y1 = cell
    scale = FOCUS_RENDER_SCALE if role == "focus" else ICON_RENDER_SCALE
    width = round((x1 - x0) * scale)
    height = round((y1 - y0) * scale)
    left = round((x0 + x1 - width) / 2)
    top = round((y0 + y1 - height) / 2)
    return (left, top, left + width, top + height)


def crop_settings(data, role):
    saved = (data.get("hoi4_crop") or {}).get(role) or {}
    # Fill flag/portrait windows by default. User-selected contain still wins.
    fit = saved.get(
        "fit",
        "contain" if role in ("ideology", "alliance", "focus") else "cover",
    )
    return dict(
        fit=fit if fit in ("contain", "cover") else "cover",
        x=max(0, min(100, int(saved.get("x", 50)))),
        y=max(0, min(100, int(saved.get("y", 50)))),
        zoom=max(100, min(300, int(saved.get("zoom", 100)))),
    )


def picture(
    canvas, root, path, box, *, grayscale=False, contain=False,
    settings=None, mask=None, source_image=None, trim_alpha=False,
):
    if source_image is None:
        if not path:
            return False
        base = Path(root).resolve()
        src = (base / str(path)).resolve()
        if src.parent != base or not src.is_file():
            return False
        with Image.open(src) as source:
            image = ImageOps.exif_transpose(source).convert("RGBA")
    else:
        image = source_image.convert("RGBA")
    if trim_alpha:
        # Uploaded transparent icons often have invisible margins that make
        # enlarging the target cell visually ineffective.
        alpha = image.getchannel("A")
        visible = alpha.point(lambda value: 255 if value > 8 else 0).getbbox()
        if visible:
            image = image.crop(visible)
    settings = settings or dict(
        fit="contain" if contain else "cover", x=50, y=50, zoom=100
    )
    if grayscale:
        alpha = image.getchannel("A")
        image = ImageOps.grayscale(image).convert("RGBA")
        image.putalpha(alpha)
    w, h = box[2] - box[0], box[3] - box[1]
    ratios = (w / image.width, h / image.height)
    ratio = (
        (min(ratios) if settings["fit"] == "contain" else max(ratios))
        * settings["zoom"]
        / 100
    )
    image = image.resize(
        (max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
        Image.Resampling.LANCZOS,
    )
    viewport = Image.new(
        "RGBA", (w, h),
        (0, 0, 0, 0 if source_image is not None or trim_alpha else 255),
    )
    viewport.alpha_composite(
        image,
        (
            round((w - image.width) * settings["x"] / 100),
            round((h - image.height) * settings["y"] / 100),
        ),
    )
    layer = Image.new("RGBA", canvas.size)
    layer.paste(viewport, (box[0], box[1]))
    if mask is not None:
        layer.putalpha(ImageChops.multiply(layer.getchannel("A"), mask))
    canvas.alpha_composite(layer)
    return True


def photo(canvas, data, root, role, box, *, mask=None, grayscale=False, trim_alpha=False):
    source_image = None
    path = image_roles(data).get(role)
    if not path and role in ("ideology", "focus"):
        from hoi4_icons import entry_for, icon_image
        entry = entry_for(data, role)
        if entry:
            source_image = icon_image(entry["id"])
    return picture(
        canvas,
        root,
        path,
        box,
        settings=crop_settings(data, role),
        mask=mask,
        grayscale=grayscale,
        source_image=source_image,
        trim_alpha=trim_alpha,
    )


def party_data(raw):
    from PIL import ImageColor
    from pillow_renderer import PARLIAMENT_PALETTE

    parties = []
    for line in str(raw or "").splitlines():
        if not line.strip():
            continue
        if "|" in line or ";" in line:
            parts = [x.strip() for x in re.split(r"[|;]", line, maxsplit=2)]
        else:
            match = re.fullmatch(r"\s*(.+?)\s*,\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)%?)\s*(?:,\s*(.+))?\s*", line)
            if not match:
                match = re.fullmatch(r"\s*(.+?)\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)%?)\s*(#[\da-fA-F]+|[A-Za-z]+|rgba?\(.*\))?\s*", line)
            parts = list(match.groups()) if match else []
        if len(parts) not in (2, 3) or not parts[0]:
            raise ValueError('Партии: каждая строка как "ЛПК, 43, rgb(243, 190, 32)"')
        name, value = parts[:2]
        color = (parts[2] if len(parts) == 3 else None) or PARLIAMENT_PALETTE[len(parties) % len(PARLIAMENT_PALETTE)]
        try:
            value = float(value.replace("%", "").replace(",", "."))
            rgba = re.fullmatch(r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*\d+(?:\.\d+)?\s*\)", color, re.I)
            channels = tuple(int(rgba.group(i)) for i in (1, 2, 3)) if rgba else ImageColor.getrgb(color)
            if any(c < 0 or c > 255 for c in channels[:3]):
                raise ValueError
            color = "#%02X%02X%02X" % channels[:3]
            if not math.isfinite(value) or value <= 0:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError(
                "В долях партий нужны положительное число и цвет: #ffcc00, rgb(255, 204, 0) или yellow"
            ) from None
        parties.append((name, value, color))
    if len(parties) > 12:
        raise ValueError("На диаграмме помещается до 12 партий")
    return parties


def chart(canvas, raw, box, style):
    parties = party_data(raw)
    if not parties:
        return
    # Relative shares stay finite even for very large numeric values.
    largest = max(p[1] for p in parties)
    total = sum(p[1] / largest for p in parties)
    # Draw separately: Pillow's inclusive pieslice box used to paint one pixel
    # beyond the PSD aperture and over the surrounding bezel.
    scale = 4
    layer = Image.new("RGBA", (canvas.width * scale, canvas.height * scale))
    draw = ImageDraw.Draw(layer)
    bounds = (box[0]*scale, box[1]*scale, box[2]*scale-1, box[3]*scale-1)
    start = -90
    for _, value, color in parties:
        end = start + 360 * (value / largest) / total
        draw.pieslice(bounds, start, end, fill=color)
        start = end
    layer = layer.resize(canvas.size, Image.Resampling.LANCZOS)
    mask = asset(style + "_chart_mask", 2 if style == "tfr" else 1).convert("L")
    layer.putalpha(ImageChops.multiply(layer.getchannel("A"), mask))
    canvas.alpha_composite(layer)


def party_display_name(value, style, box, size):
    """Keep the full party name in data; use initials only if it won't fit."""
    value = str(value or "").strip()
    if not value:
        return value
    role = "title" if style == "tno" else "body"
    face = font(style, size, role)
    if face.getlength(value) <= box[2] - box[0]:
        return value
    # An explicit acronym at the end of the name beats generated initials.
    explicit = re.search(r"\(([A-Za-zА-Яа-яЁё]{2,8})\)$", value)
    if explicit and face.getlength(explicit.group(1)) <= box[2] - box[0]:
        return explicit.group(1)
    words = re.findall(r"[^\W\d_][^\W_]*", value, re.UNICODE)
    if len(words) >= 3:
        initials = "".join(word[0].upper() for word in words)
        if len(initials) <= 8 and face.getlength(initials) <= box[2] - box[0]:
            return initials
    return value


def state_card(data, root, style):
    factor = 2 if style == "tfr" else 1
    foreground = asset(style + "_state_front", factor).convert("RGBA")
    canvas = Image.new("RGBA", foreground.size, "black")
    if style == "tno":
        boxes = dict(
            flag=(36, 12, 184, 104),
            portrait=(12, 120, 205, 380),
            title=(356, 15, 739, 47),
            alliance=(356, 48, 739, 75),
            leader=(356, 77, 739, 109),
            party=(389, 142, 837, 187),
            ideology=(389, 184, 837, 226),
            elections=(389, 226, 837, 263),
            focus=(399, 280, 827, 344),
            chart=(242, 139, 346, 243),
            icon=(225, 15, 331, 106),
            alliance_icon=(746, 15, 837, 105),
            focus_icon=(228, 270, 359, 374),
        )
    else:
        boxes = dict(
            flag=(28, 10, 101, 59),
            portrait=(12, 104, 119, 247),
            title=(212, 4, 405, 22),
            alliance=(212, 23, 405, 40),
            leader=(212, 42, 405, 61),
            party=(228, 115, 458, 133),
            ideology=(228, 133, 458, 151),
            elections=(228, 151, 458, 172),
            focus=(241, 196, 439, 229),
            chart=(140, 114, 192, 166),
            icon=(137, 5, 192, 61),
            alliance_icon=(411, 8, 461, 58),
            focus_icon=(128, 185, 200, 240),
        )
    boxes = {k: scaled(v, factor) for k, v in boxes.items()}
    # Image windows are behind the original bezels; the flag uses its PSD alpha.
    flag_mask = asset("tno_flag_mask") if style == "tno" else None
    photo(canvas, data, root, "flag", boxes["flag"], mask=flag_mask)
    portrait_mask = asset("tno_portrait_mask") if style == "tno" else None
    photo(canvas, data, root, "portrait", boxes["portrait"], mask=portrait_mask)
    canvas.alpha_composite(foreground)
    if style == "tno":
        canvas.alpha_composite(asset("tno_flag_glass"))
    # Icons belong to their original PSD cells, not to each other's slots.
    for role, key in (
        ("ideology", "icon"),
        ("alliance", "alliance_icon"),
        ("focus", "focus_icon"),
    ):
        display_box = scaled_icon_box(boxes[key], role, style, factor, canvas.size)
        photo(canvas, data, root, role, display_box, trim_alpha=True)
    if style == "tno":
        # Native base below the sectors, clipped PSD shadows above them.
        canvas.alpha_composite(asset("tno_chart_front"))
        chart(canvas, data.get("parties"), boxes["chart"], style)
        canvas.alpha_composite(asset("tno_chart_effects"))
    else:
        chart(canvas, data.get("parties"), boxes["chart"], style)
        canvas.alpha_composite(asset("tfr_chart_front", factor))
    for key, field, default in (
        ("title", "country_name", data.get("title", "")),
        ("alliance", "alliance", ""),
        ("leader", "leader", ""),
        ("party", "ruling_party", ""),
        ("ideology", "ideology", ""),
        ("elections", "elections", ""),
        ("focus", "focus", "Фокус не выбран"),
    ):
        value = data.get(field) or default
        if key == "party":
            value = party_display_name(
                value, style, boxes[key], STATE_TEXT_SIZES[style][key]
            )
        text_box(
            canvas,
            value,
            boxes[key],
            style,
            STATE_TEXT_SIZES[style][key],
            field,
            minimum=14,
            align="center" if key == "focus" else "left",
            role="title" if style == "tno" and key in ("party", "ideology", "elections", "focus") else "body",
        )
    return canvas


def event_card(data, root, style):
    factor = 2 if style == "tfr" else 1
    foreground = asset(style + "_event_front", factor).convert("RGBA")
    canvas = Image.new("RGBA", foreground.size, "black")
    mask = asset(style + "_event_mask", factor).convert("L")
    # Bounding boxes are measured from the actual image placeholders in the PSD.
    box = (8, 91, 1040, 795) if style == "tno" else scaled((4, 18, 521, 368), factor)
    photo(canvas, data, root, "event", box, mask=mask, grayscale=style == "tno")
    if style == "tno":
        canvas.alpha_composite(asset("tno_event_effects"))
    # TFR's real gradient, quote panel and button are ONE partially transparent
    # foreground. Compositing this last preserves their original alpha and shape.
    canvas.alpha_composite(foreground)
    if style == "tno":
        title = (33, 16, 1017, 72)
        body = (85, 553, 1024, 781)
        buttons = [
            ("normal", (328, 821, 723, 878)),
            ("large", (288, 821, 763, 878)),
            ("wide", (248, 821, 803, 878)),
            ("full", (38, 821, 1014, 878)),
        ]
        button_text = str(data.get("button_text") or "")
        chosen = buttons[-1]
        for name, bounds in buttons:
            if font(style, EVENT_BUTTON_SIZE[style]).getlength(button_text) <= bounds[2] - bounds[0] - 36:
                chosen = (name, bounds)
                break
        canvas.alpha_composite(asset("tno_button_" + chosen[0]))
        b = chosen[1]
        button = (b[0] + 18, b[1] + 5, b[2] - 18, b[3] - 5)
    else:
        title = scaled((65, 10, 462, 33), factor)
        body = scaled((112, 255, 413, 325), factor)
        button = scaled((200, 344, 336, 362), factor)
    text_box(
        canvas,
        data.get("event_title") or data.get("title"),
        title,
        style,
        20 if style == "tfr" else 34,
        "Заголовок суперевента",
        role="title",
        align="center",
        minimum=16 if style == "tfr" else 18,
    )
    body_value = str(data.get("body") or "")
    if data.get("quote_author"):
        body_value += "\n- " + str(data["quote_author"])
    text_box(
        canvas,
        body_value,
        body,
        style,
        EVENT_QUOTE_SIZE[style],
        "Текст или цитата",
        align="right" if style == "tno" else "center",
        minimum=16,
        valign="top" if style == "tfr" else "center",
        line_height=31 if style == "tfr" else None,
    )
    text_box(
        canvas,
        data.get("button_text"),
        button,
        style,
        EVENT_BUTTON_SIZE[style],
        "Надпись на кнопке",
        align="center",
        minimum=14,
        line_height=33 if style == "tfr" else None,
    )
    return canvas


def news_card(data, root):
    from hoi4_limits import NEWS_FIELDS, NEWS_BODY_LINE_HEIGHT, news_data_error

    error = news_data_error("superevent", data)
    if error:
        raise Hoi4TextOverflow(error)
    foreground = asset("tno_news_front").convert("RGBA")
    canvas = Image.new("RGBA", foreground.size, "black")
    photo(
        canvas,
        data,
        root,
        "news",
        (22, 143, 223, 652),
        mask=asset("tno_news_mask"),
        grayscale=True,
    )
    canvas.alpha_composite(asset("tno_news_effects"))
    canvas.alpha_composite(foreground)
    if not data.get("newspaper_name"):
        canvas.alpha_composite(asset("tno_news_masthead"))
    for key, (label, limit, box, size, minimum) in NEWS_FIELDS.items():
        # Title is a private card name. Never silently use a long card name
        # as a newspaper headline and bypass the headline input limit.
        value = data.get(key)
        text_box(
            canvas,
            value,
            box,
            "tno",
            size,
            label,
            role="news",
            align="left" if key in ("news_body", "news_date") else "center",
            minimum=minimum,
            fill="#25251f",
            valign="top" if key == "news_body" else "center",
            line_height=NEWS_BODY_LINE_HEIGHT if key == "news_body" else None,
        )
    return canvas


def tfr_news_card(data, root):
    """The former standalone TFR news frame, with HOI4 fields and media roles."""
    from hoi4_limits import news_data_error

    error = news_data_error("superevent", data)
    if error:
        raise Hoi4TextOverflow(error)
    with Image.open(Path(__file__).resolve().parent / "tfr_frame.png") as source:
        foreground = source.convert("RGBA")
    canvas = Image.new("RGBA", foreground.size, "black")
    photo(canvas, data, root, "news", (362, 599, 1159, 898))
    canvas.alpha_composite(foreground)
    for key, box, size, fill, align in (
        ("news_title", (280, 480, 1256, 585), 78, "#141414", "center"),
        ("news_body", (280, 930, 1256, 1560), 32, "#191919", "left"),
        ("news_button", (443, 1610, 1100, 1677), 32, "#d2e6c8", "center"),
    ):
        text_box(canvas, data.get(key), box, "tfr", size, key,
                 minimum=22, fill=fill, align=align,
                 role="tfr_news_title" if key == "news_title" else "body",
                 valign="top" if key == "news_body" else "center")
    # Remove the transparent margins around the original browser frame.
    return canvas.crop(foreground.getchannel("A").getbbox())


def focus_overhang_above_news(canvas, data, root, style, state_origin, state_size):
    """Preserve the focus emblem outside the state card when it overlaps news.

    The state card itself clips its icon to its original PSD canvas. Draw the
    same focus icon once more on a full-sized transparent layer, then keep
    ONLY pixels beyond the state canvas so its frame/text remain untouched.
    """
    factor = 2 if style == "tfr" else 1
    native_focus = (
        (228, 270, 359, 374) if style == "tno"
        else (128, 185, 200, 240)
    )
    box = scaled_icon_box(
        scaled(native_focus, factor), "focus", style, factor, state_size
    )
    box = (
        box[0] + state_origin[0], box[1] + state_origin[1],
        box[2] + state_origin[0], box[3] + state_origin[1],
    )
    overhang = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    if not photo(overhang, data, root, "focus", box, trim_alpha=True):
        return
    x, y = state_origin
    ImageDraw.Draw(overhang).rectangle(
        (x, y, x + state_size[0] - 1, y + state_size[1] - 1),
        fill=(0, 0, 0, 0),
    )
    canvas.alpha_composite(overhang)


def render_hoi4(page, root, output, quality="high"):
    style = style_for(page)
    data = dict(page.data or {})
    data.setdefault("title", page.title)
    data["hoi4_style"] = style
    mode = hoi4_mode(data)
    if mode == "state":
        result = state_card(data, root, style)
    elif mode == "event":
        result = event_card(data, root, style)
    elif mode == "news":
        result = news_card(data, root) if style == "tno" else tfr_news_card(data, root)
    else:
        state = state_card(data, root, style)
        event = event_card(data, root, style)
        if style == "tno":
            result = Image.new("RGBA", (1920, 1080), "black")
            # News belongs behind the state card and its protruding focus.
            result.alpha_composite(news_card(data, root), (244, 397))
            result.alpha_composite(state, (0, 1))
            result.alpha_composite(event, (868, 99))
            focus_overhang_above_news(result, data, root, style, (0, 1), state.size)
        else:
            result = Image.new("RGBA", (2006, 1640), "black")
            news = tfr_news_card(data, root)
            news.thumbnail((900, 1104), Image.Resampling.LANCZOS)
            result.alpha_composite(news, (20, 518))
            result.alpha_composite(state, (0, 0))
            result.alpha_composite(event, (954, 374))
            focus_overhang_above_news(result, data, root, style, (0, 0), state.size)
        # Both combined layouts leave this corner black and clear of cards.
        ImageDraw.Draw(result).text(
            (32 if style == "tno" else 1000, result.height - 48), BOT_NAME,
            font=font(style, 24), fill="#737b80",
        )
    if quality == "standard" and result.width > 1280:
        result.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    elif quality == "ultra":
        result = result.resize(
            (result.width * 2, result.height * 2), Image.Resampling.LANCZOS
        )
    # Publish only a complete file; previews may be opened as soon as returned.
    import os
    from uuid import uuid4

    destination = Path(output)
    temporary = destination.with_name(destination.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("wb") as stream:
            result.convert("RGB").save(stream, "PNG", compress_level=6)
            stream.flush()
            os.fsync(stream.fileno())
        with Image.open(temporary) as check:
            check.verify()
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination
