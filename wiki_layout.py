from dataclasses import dataclass

from templates import Field, Template

ROWS_IN_COLUMN = 6
COLUMN_WIDTH = 360
COLUMN_GAP = 12
WIDE_LAYOUT_VERSION = 3
WIKI_RULE_COLOR = "#c8ccd1"
WIDE_TYPES = frozenset({"country", "region", "person", "battle"})


def has_wide_layout(kind: str | None, theme: str) -> bool:
    return kind in WIDE_TYPES and theme != "olddoc"


def wide_width(columns: int) -> int:
    return max(540, columns * COLUMN_WIDTH + (columns - 1) * COLUMN_GAP)


@dataclass(frozen=True)
class WikiRow:
    label: str
    value: object
    right: object = None
    comparison: str = ""


WikiGroup = tuple[str, list[WikiRow]]


def battle_rows(data: dict) -> list[WikiRow]:
    rows = []
    for label, key in (("Дата", "date"), ("Место", "place"), ("Итог", "result"), ("Территориальные изменения", "territorial_changes")):
        if data.get(key) not in (None, "", []):
            rows.append(WikiRow(label, data[key]))
    for label, key, kind in (
        ("Противники", "side", "sides"), ("Командующие", "commander", "pair"),
        ("Силы сторон", "strength", "pair"), ("Потери", "losses", "pair"),
    ):
        left, right = data.get(f"{key}_1"), data.get(f"{key}_2")
        if left not in (None, "", []) or right not in (None, "", []):
            rows.append(WikiRow(label, left, right, kind))
    if data.get("casualties_civilian") not in (None, "", []):
        rows.append(WikiRow("Жертвы среди гражданских", data["casualties_civilian"]))
    return rows


def country_groups(tpl: Template, data: dict) -> list[tuple[str, list[Field]]]:
    groups = [
        ("", ("official_language", "capital", "largest_city", "government", "head_of_state", "head_of_government", "parliament", "legislature_seats", "ruling_party", "ideology")),
        ("Территория", ("area", "water_percent", "highest_point", "lowest_point", "climate", "borders")),
        ("Население", ("population", "population_year", "density", "ethnic_groups", "religion", "other_languages", "life_expectancy")),
        ("История", ("founded", "independence", "constitution")),
        ("Экономика", ("gdp_nominal", "gdp_ppp", "gdp_per_capita", "gdp_growth", "inflation", "unemployment", "currency", "hdi", "gini", "exports", "imports")),
        ("Другие сведения", ("timezone", "phone_code", "internet_domain", "iso_code", "ioc_code", "driving_side", "power_voltage", "military")),
    ]
    used = {"card_type_label", "title", "official_name", "description", "image_caption", "anthem", "anthem_duration", "alt_name", "motto"}
    result = []
    for title, keys in groups:
        used.update(keys)
        fields = [f for key in keys if (f := tpl.get_field(key)) and data.get(key) not in (None, "", [])]
        if fields:
            result.append((title, fields))
    # New template fields remain visible without changing the layout module.
    remaining = [f for f in tpl.fields if f.key not in used and data.get(f.key) not in (None, "", [])]
    if remaining:
        result.append(("Дополнительные сведения", remaining))
    return result


def column_groups(tpl: Template, data: dict, theme: str) -> list[list[WikiGroup]]:
    groups: list[WikiGroup] = []
    if tpl.key == "battle":
        groups.append(("", battle_rows(data)))
    else:
        if tpl.key == "country" and theme == "light":
            fields = country_groups(tpl, data)
        else:
            skip = {"title", "card_type_label", "description", "image_caption", "anthem", "anthem_duration", tpl.subtitle_key}
            by_section: dict[str, list[Field]] = {}
            for f in tpl.fields:
                if f.key not in skip:
                    by_section.setdefault(f.section, []).append(f)
            fields = list(by_section.items())
        groups.extend((name, [WikiRow(f.label, data[f.key]) for f in fs if data.get(f.key) not in (None, "", [])]) for name, fs in fields)
        if tpl.key == "country" and theme == "light":
            groups.append(("", [WikiRow(label, data[key]) for key, label in (
                ("alt_name", "Другие названия"), ("motto", "Девиз"),
            ) if data.get(key)]))

    def own_rows(items):
        return [WikiRow(x.get("name", "Поле"), x["value"]) for x in (items or [])
                if isinstance(x, dict) and x.get("value") not in (None, "")]

    groups.append(("Дополнительные сведения", own_rows(data.get("custom_fields"))))
    for sec in data.get("sections") or []:
        if isinstance(sec, dict):
            groups.append((sec.get("title") or "Раздел", own_rows(sec.get("fields"))))

    cols: list[list[WikiGroup]] = []
    free = 0
    for name, rows in groups:
        spill = len(rows) - free
        if name and free and len(rows) <= ROWS_IN_COLUMN and spill > free:
            free = 0
        start = 0
        while start < len(rows):
            if not free:
                cols.append([])
                free = ROWS_IN_COLUMN
            count = min(free, len(rows) - start)
            cols[-1].append((name, rows[start:start + count]))
            start += count
            free -= count
    return cols
