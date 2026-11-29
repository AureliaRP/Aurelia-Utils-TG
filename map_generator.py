from __future__ import annotations

from dataclasses import dataclass
from hashlib import blake2b
from io import BytesIO

import numpy as np
from PIL import Image

from map_coasts import kontury, land_img, land_mask, ploshad
from map_details import POROG_OZER, add_details, details, draw_details
from map_relief import atlas, doshd, vysoty
from map_rivers import draw_rivers, reki

SIZES = (2048, 4096, 8192)
WATER = (36, 83, 143)
LAND = (255, 255, 255)
PREVIEW_WIDTH = 1280
MAX_CONTINENTS = 8
MAX_ISLANDS = 1440
MAX_LAKES = 630
MAX_RIVERS = 100


@dataclass(frozen=True, slots=True)
class MapCounts:
    continents: int | None = None
    islands: int | None = None
    lakes: int | None = None
    rivers: int | None = None

    def __post_init__(self):
        for count, lo, hi in ((self.continents, 1, MAX_CONTINENTS),
                              (self.islands, 0, MAX_ISLANDS), (self.lakes, 0, MAX_LAKES),
                              (self.rivers, 0, MAX_RIVERS)):
            if count is not None and (not isinstance(count, int) or not lo <= count <= hi):
                raise ValueError("Количество вне диапазона")


def _karta(sid, width, north, south, counts, *, overview=False, rivers=False, relief=False):
    digest = blake2b(sid.encode("utf-8"), digest_size=16).digest()
    seed = int.from_bytes(digest, "little")
    # Ставим стык на океанском меридиане и держим его при смене размера или полюсов.
    geography = kontury(seed, counts.continents)
    chart = land_mask(geography, 640)
    columns = chart.sum(axis=0)
    cut = (12 * columns + sum(np.roll(columns, k) for k in range(-15, 16))).argmin()
    meridian = (int(cut) + 0.5) * 2 / len(columns)
    z = vysoty(np.random.default_rng(seed ^ 0x21A5), chart.astype(bool))
    islands, lakes = details(seed, chart, z, islands=counts.islands, lakes=counts.lakes)
    mapa = land_img(geography, width, north, south, meridian)
    draw_details(mapa, islands, (), meridian, north, south)
    if relief:
        bereg = mapa.copy()
    draw_details(mapa, (), lakes, meridian, north, south)
    draw_flow = rivers and counts.rivers != 0
    if draw_flow or relief:
        land = add_details(land_mask(geography, 640, meridian=meridian),
                           islands, (), meridian, False, False).astype(bool)
        z = np.roll(z, -int(cut), axis=1)
        rain = doshd(z, land)
    if draw_flow:
        # При густой сетке мелкие озера не перетягивают каждое ближайшее русло.
        ruslovye = lakes
        if counts.lakes is not None and counts.lakes > POROG_OZER:
            ruslovye = [p for p in lakes if ploshad(p) > .00005]
        dry = add_details(land.astype(np.uint8), (), ruslovye, meridian, False, False)
        paths = reki(seed, land, land & (dry == 0), z, rain, counts.rivers)
        draw_rivers(mapa, paths, north, south, overview)
    if relief:
        shelf = land_mask(geography, 1280, north, south, meridian)
        krupnye = [p for p in islands if ploshad(p) > .00021]
        shelf = add_details(shelf, krupnye, (), meridian, north, south).astype(bool)
        return atlas(mapa, bereg, shelf, z, rain, north, south)

    mapa.putpalette(bytes((*WATER, *LAND)))
    return mapa


def maska(sid: str, width: int, *, north=False, south=False, counts=MapCounts(), rivers=False) -> np.ndarray:
    if width not in SIZES:
        raise ValueError("Недоступный размер карты")
    return np.asarray(_karta(sid, width, north, south, counts, rivers=rivers))


def render_map_preview(sid: str, *, north=False, south=False, counts=MapCounts(), rivers=True,
                       relief=False) -> bytes:
    img = _karta(sid, PREVIEW_WIDTH * 2, north, south, counts, overview=True, rivers=rivers, relief=relief)
    preview = img.convert("RGB").resize((PREVIEW_WIDTH, PREVIEW_WIDTH // 2), Image.Resampling.LANCZOS)
    small = BytesIO()
    preview.save(small, "JPEG", quality=92, subsampling=0)
    return small.getvalue()


def render_map_png(sid: str, width: int, *, north=False, south=False, counts=MapCounts(), rivers=True,
                   relief=False) -> bytes:
    if width not in SIZES:
        raise ValueError("Недоступный размер карты")
    img = _karta(sid, width, north, south, counts, rivers=rivers, relief=relief)
    full = BytesIO()
    img.save(full, "PNG", bits=1, compress_level=4)
    return full.getvalue()


def render_map(sid: str, width: int, *, north=False, south=False, counts=MapCounts(),
               rivers=True, relief=False) -> tuple[bytes, bytes]:
    return (
        render_map_preview(sid, north=north, south=south, counts=counts, rivers=rivers, relief=relief),
        render_map_png(sid, width, north=north, south=south, counts=counts, rivers=rivers, relief=relief),
    )
