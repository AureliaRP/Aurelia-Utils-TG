from __future__ import annotations

from dataclasses import dataclass
from hashlib import blake2b
from io import BytesIO

import numpy as np
from PIL import Image

from map_details import add_details, details

SIZES = (2048, 4096, 8192)
WATER = (36, 83, 143)
LAND = (255, 255, 255)
POLAR_LIMIT = 0.220
OCEAN_EDGE = 0.060
POLAR_FIT = (0.5 - POLAR_LIMIT) / (0.5 - OCEAN_EDGE)
PREVIEW_WIDTH = 1280
MAX_CONTINENTS = 8
MAX_ISLANDS = 1440
MAX_LAKES = 630


@dataclass(frozen=True, slots=True)
class MapCounts:
    continents: int | None = None
    islands: int | None = None
    lakes: int | None = None

    def __post_init__(self):
        for count, lo, hi in ((self.continents, 1, MAX_CONTINENTS),
                              (self.islands, 0, MAX_ISLANDS), (self.lakes, 0, MAX_LAKES)):
            if count is not None and (not isinstance(count, int) or not lo <= count <= hi):
                raise ValueError("Количество вне диапазона")


class Shum:
    def __init__(self, rng, nx, ny, x):
        self.ny = ny
        self.grid = rng.uniform(-1, 1, (ny + 2, nx)).astype(np.float32)
        xx = x * (nx / 2)
        ix = xx.astype(np.intp)
        self.left = ix % nx
        self.right = (ix + 1) % nx
        self.tx = self.step(xx - ix.astype(np.float32))

    @staticmethod
    def step(t):
        return t * t * (3 - 2 * t)

    def __call__(self, y):
        yy = y * self.ny
        iy = yy.astype(np.intp)
        ty = self.step(yy - iy.astype(np.float32))[:, None]
        a = self.grid[iy[:, None], self.left]
        b = self.grid[iy[:, None], self.right]
        c = self.grid[(iy + 1)[:, None], self.left]
        d = self.grid[(iy + 1)[:, None], self.right]
        a += (b - a) * self.tx
        c += (d - c) * self.tx
        return a + (c - a) * ty


def _massivy(rng, continents=None):
    n = int(rng.integers(4, 7))
    if continents is not None:
        n = continents
    promezh = rng.uniform(0.58, 1.58, n)
    promezh *= 2 / promezh.sum()
    dolgoty = rng.uniform(0, 2) + np.cumsum(promezh)
    shiroty = rng.permutation(np.linspace(0.28, 0.71, n)) if n > 1 else (.5,)
    scales = rng.permutation(np.linspace(0.60, 1.31, n)) if n > 1 else (1.3,)
    massivy = []
    zalivy = []

    def oval(group, cx, cy, rx, ry, angle):
        group.append(tuple(float(v) for v in (cx, cy, rx, ry, np.cos(angle), np.sin(angle))))

    for cx, cy, gap, scale in zip(dolgoty, shiroty, promezh, scales):
        cy += rng.uniform(-0.069, 0.069)
        angle = rng.uniform(-np.pi, np.pi)
        rx = (rng.uniform(0.144, 0.215) + gap * 0.12) * scale
        ry = rng.uniform(0.094, 0.168) * scale ** 0.75
        oval(massivy, cx, cy, rx, ry, angle)
        for sign in (-1, 1):
            a = angle + rng.uniform(-0.72, 0.72)
            d = sign * rx * rng.uniform(0.52, 0.91)
            hx, hy = cx + np.cos(a) * d, cy + np.sin(a) * d * 0.86
            oval(massivy, hx, hy, rx * rng.uniform(0.54, 0.82), ry * rng.uniform(0.49, 0.92), a)
            # Полуостров у одной из ветвей, с узким основанием и изгибом.
            if rng.random() < 0.83:
                a += sign * rng.uniform(0.54, 2.06)
                d = ry * rng.uniform(0.61, 1.17)
                hx += np.cos(a) * d
                hy += np.sin(a) * d
                oval(massivy, hx, hy, ry * rng.uniform(0.64, 1.24), ry * rng.uniform(0.22, 0.49), a)
                a += rng.uniform(-0.7, 0.7)
                oval(massivy, hx + np.cos(a) * d * 0.55, hy + np.sin(a) * d * 0.55,
                     ry * rng.uniform(0.36, 0.73), ry * rng.uniform(0.15, 0.31), a)

        for _ in range(int(rng.integers(1, 4))):
            a = angle + rng.uniform(0, 2 * np.pi)
            d = ry * rng.uniform(0.78, 1.52)
            oval(zalivy, cx + np.cos(a) * d, cy + np.sin(a) * d,
                 rng.uniform(0.059, 0.153), rng.uniform(0.020, 0.058), a + rng.uniform(-0.49, 0.49))
    return massivy, zalivy


def _polar_coast(rng, x):
    a = x * np.pi
    bereg = np.zeros_like(x)
    for n, amp in ((1, .47), (2, .42), (3, .29), (5, .17), (8, .13),
                   (13, .085), (23, .055), (43, .034), (83, .017), (167, .007)):
        bereg += amp * np.sin(n * a + rng.uniform(0, 2 * np.pi))

    for amp, span in ((1.02, .068), (.55, .17), (-.74, .21), (-.47, .11)):
        dx = (x - rng.uniform(0, 2) + 1) % 2 - 1
        bereg += amp * np.exp(-(dx / span) ** 2)

    # На крайней широте все меридианы сходятся в одной точке.
    return .113 + .088 * np.tanh(bereg)


def _na_polosu(ovaly, x):
    return [
        ((x - cx + 1) % 2 - 1, cy, rx, ry, c, s, np.hypot(rx * s, ry * c) * 1.40 + .20)
        for cx, cy, rx, ry, c, s in ovaly
    ]


def _obrysy(x_warp, y_warp, y, ovaly):
    pole = np.full(x_warp.shape, -8.0, dtype=np.float32)
    for dist_x, cy, rx, ry, c, s, reach in ovaly:
        if y[-1] < cy - reach or y[0] > cy + reach:
            continue
        dx = x_warp + dist_x
        dy = y_warp - cy
        u = (c * dx + s * dy) / rx
        v = (c * dy - s * dx) / ry
        np.maximum(pole, 1 - u * u - v * v, out=pole)
    return pole


def _raster(seed, width, north=False, south=False, meridian=0.0, continents=None):
    rng = np.random.default_rng(seed)
    height = width // 2
    lon = (np.arange(width, dtype=np.float32) + 0.5) / height
    x = (lon + meridian) % 2
    massivy, zalivy = (_na_polosu(gruppa, x) for gruppa in _massivy(rng, continents))
    warp_x = Shum(rng, 7, 4, x), Shum(rng, 19, 9, x)
    warp_y = Shum(rng, 8, 5, x), Shum(rng, 21, 11, x)
    detail = [
        (Shum(rng, nx, ny, x), amp)
        for nx, ny, amp in (
            (17, 9, 0.35), (33, 17, 0.23), (67, 34, 0.15),
            (137, 69, 0.095), (277, 139, 0.054), (557, 279, 0.023),
            (1117, 559, 0.011),
        )
    ]
    north_coast = _polar_coast(rng, x)
    south_coast = _polar_coast(rng, x)
    result = np.empty((height, width), dtype=np.uint8)
    lat = (np.arange(height, dtype=np.float32) + 0.5) / height
    main_lat = lat.copy()
    # Сдвигаем широты целиком, чтобы добавление полюса не срезало берег.
    half = height // 2
    if north:
        main_lat[:half] = 0.5 + (lat[:half] - 0.5) / POLAR_FIT
    if south:
        main_lat[half:] = 0.5 + (lat[half:] - 0.5) / POLAR_FIT
    np.clip(main_lat, 0, 1, out=main_lat)

    for top in range(0, height, 64):
        bottom = min(top + 64, height)
        y = main_lat[top:bottom]
        xx = 0.113 * warp_x[0](y) + 0.050 * warp_x[1](y)
        yy = y[:, None] + 0.110 * warp_y[0](y) + 0.047 * warp_y[1](y)
        shore = _obrysy(xx, yy, y, massivy)
        inlets = _obrysy(xx, yy, y, zalivy)
        shore -= 1.15 * np.maximum(inlets, 0)
        for noise, amp in detail:
            shore += amp * noise(y)

        dist = np.minimum(y - OCEAN_EDGE, 1 - OCEAN_EDGE - y)[:, None]
        taper = 2.25 * (1 - np.clip(dist / 0.107, 0, 1)) ** 2
        land = (shore > taper) & (dist > 0)
        real_lat = lat[top:bottom, None]
        if north and real_lat[0, 0] < POLAR_LIMIT:
            land |= real_lat < north_coast
        if south and real_lat[-1, 0] > 1 - POLAR_LIMIT:
            land |= 1 - real_lat < south_coast
        result[top:bottom] = land
    return result


def _maska(sid, width, north, south, counts):
    digest = blake2b(sid.encode("utf-8"), digest_size=16).digest()
    seed = int.from_bytes(digest, "little")
    # Ставим стык на океанском меридиане и держим его при смене размера или полюсов.
    chart = _raster(seed, 640, continents=counts.continents)
    columns = chart.sum(axis=0)
    cut = sum(np.roll(columns, k) for k in range(-15, 16)).argmin()
    meridian = (int(cut) + 0.5) * 2 / len(columns)
    islands, lakes = details(seed, chart, islands=counts.islands, lakes=counts.lakes)
    mapa = _raster(seed, width, north, south, meridian, counts.continents)
    return add_details(mapa, islands, lakes, meridian, POLAR_FIT if north else 1, POLAR_FIT if south else 1)


def maska(sid: str, width: int, *, north=False, south=False, counts=MapCounts()) -> np.ndarray:
    if width not in SIZES:
        raise ValueError("Недоступный размер карты")
    return _maska(sid, width, north, south, counts)


def _preview(mapa):
    # В превью сглаживаем маску, не разворачивая большую карту в RGB.
    small_mask = Image.fromarray(mapa).point([0] + [255] * 255)
    if small_mask.width != PREVIEW_WIDTH:
        small_mask = small_mask.resize((PREVIEW_WIDTH, PREVIEW_WIDTH // 2), Image.Resampling.LANCZOS)
    preview = Image.new("RGB", small_mask.size, WATER)
    preview.paste(LAND, mask=small_mask)
    small = BytesIO()
    preview.save(small, "JPEG", quality=92, subsampling=0)
    return small.getvalue()


def _png(mapa):
    img = Image.fromarray(mapa)
    img.putpalette(bytes((*WATER, *LAND)))
    full = BytesIO()
    img.save(full, "PNG", bits=1)
    return full.getvalue()


def render_map_preview(sid: str, *, north=False, south=False, counts=MapCounts()) -> bytes:
    return _preview(_maska(sid, PREVIEW_WIDTH, north, south, counts))


def render_map_png(sid: str, width: int, *, north=False, south=False, counts=MapCounts()) -> bytes:
    return _png(maska(sid, width, north=north, south=south, counts=counts))


def render_map(sid: str, width: int, *, north=False, south=False, counts=MapCounts()) -> tuple[bytes, bytes]:
    mapa = maska(sid, width, north=north, south=south, counts=counts)
    return _preview(mapa), _png(mapa)
