from __future__ import annotations

from hashlib import blake2b
from io import BytesIO

import numpy as np
from PIL import Image

SIZES = (2048, 4096, 8192)
WATER = (36, 83, 143)
LAND = (255, 255, 255)
POLAR_LIMIT = 0.239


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


def _massivy(rng):
    n = int(rng.integers(4, 7))
    promezh = rng.uniform(0.58, 1.58, n)
    promezh *= 2 / promezh.sum()
    dolgoty = rng.uniform(0, 2) + np.cumsum(promezh)
    shiroty = rng.permutation(np.linspace(0.28, 0.71, n))
    scales = rng.permutation(np.linspace(0.72, 1.26, n))
    massivy = []

    def lobe(cx, cy, rx, ry, angle):
        massivy.append(tuple(float(v) for v in (cx, cy, rx, ry, np.cos(angle), np.sin(angle))))

    for cx, cy, gap, scale in zip(dolgoty, shiroty, promezh, scales):
        cy += rng.uniform(-0.069, 0.069)
        angle = rng.uniform(-np.pi, np.pi)
        rx = (rng.uniform(0.142, 0.213) + gap * 0.115) * scale
        ry = rng.uniform(0.105, 0.187) * scale ** 0.75
        lobe(cx, cy, rx, ry, angle)
        # Продолжения оси материка гнутся и сужаются к концам.
        for sign in (-1, 1):
            a = angle + rng.uniform(-0.95, 0.95)
            dist = sign * rx * rng.uniform(0.62, 1.02)
            lobe(cx + np.cos(a) * dist, cy + np.sin(a) * dist * 0.83,
                 rx * rng.uniform(0.46, 0.87), ry * rng.uniform(0.55, 0.89), a)
        if rng.random() < 0.8:
            a = angle + rng.uniform(0.9, 2.0)
            lobe(cx + np.cos(a) * ry, cy + np.sin(a) * ry,
                 rx * rng.uniform(0.44, 0.72), ry * rng.uniform(0.46, 0.77), a)

    for _ in range(3):
        cx, cy = rng.uniform(0, 2), rng.uniform(0.22, 0.78)
        angle = rng.uniform(0, 2 * np.pi)
        step = rng.uniform(0.027, 0.053)
        for _ in range(int(rng.integers(5, 9))):
            r = rng.uniform(0.013, 0.049)
            lobe(cx, cy, r * rng.uniform(1, 1.8), r * rng.uniform(0.52, 0.94), angle)
            angle += rng.uniform(-0.32, 0.32)
            cx += np.cos(angle) * step * rng.uniform(0.8, 1.3)
            cy += np.sin(angle) * step * rng.uniform(0.65, 1.05)
    return massivy


def _pole(rng, south):
    cx = rng.uniform(0.70, 1.30)
    cy = rng.uniform(0.116, 0.124)
    rx, ry = rng.uniform(0.225, 0.335), rng.uniform(0.051, 0.060)
    chastoty = (2, 3, 5, 8, 13, 21, 37, 53)
    amplitudy = (0.125, 0.098, 0.085, 0.052, 0.035, 0.022, 0.013, 0.006)
    fazy = rng.uniform(0, 2 * np.pi, len(chastoty) + 1)
    return cx, 1 - cy if south else cy, rx, ry, fazy[-1], tuple(zip(chastoty, amplitudy, fazy))


def _polar_land(x, y, pole):
    cx, cy, rx, ry, faza, waves = pole
    dx = (x[None, :] - cx) / rx
    dy = (y[:, None] - cy - 0.017 * np.sin(2.8 * dx + faza)) / ry
    a = np.arctan2(dy, dx)
    coast = np.ones_like(a)
    for n, amp, faza in waves:
        coast += amp * np.sin(n * a + faza)
    return dx * dx + dy * dy < coast * coast


def _raster(seed, width, north=False, south=False, meridian=0.0):
    rng = np.random.default_rng(seed)
    height = width // 2
    lon = (np.arange(width, dtype=np.float32) + 0.5) / height
    x = (lon + meridian) % 2
    massivy = _massivy(rng)
    massivy = [
        ((x - cx + 1) % 2 - 1, cy, rx, ry, c, s, np.hypot(rx * s, ry * c) * 1.36 + 0.137)
        for cx, cy, rx, ry, c, s in massivy
    ]
    warp_x = Shum(rng, 7, 4, x), Shum(rng, 19, 9, x)
    warp_y = Shum(rng, 8, 5, x), Shum(rng, 21, 11, x)
    detail = [
        (Shum(rng, nx, ny, x), amp)
        for nx, ny, amp in (
            (17, 9, 0.31), (33, 17, 0.20), (67, 34, 0.12),
            (137, 69, 0.073), (277, 139, 0.040), (557, 279, 0.020),
            (1117, 559, 0.010),
        )
    ]
    poles = [_pole(rng, False), _pole(rng, True)]
    result = np.empty((height, width), dtype=np.uint8)
    lat = (np.arange(height, dtype=np.float32) + 0.5) / height
    main_lat = lat.copy()
    # Сдвигаем широты целиком, чтобы добавление полюса не срезало берег.
    fit = 0.44 / (0.5 - POLAR_LIMIT)
    half = height // 2
    if north:
        main_lat[:half] = 0.5 + (lat[:half] - 0.5) * fit
    if south:
        main_lat[half:] = 0.5 + (lat[half:] - 0.5) * fit
    np.clip(main_lat, 0, 1, out=main_lat)

    for top in range(0, height, 64):
        bottom = min(top + 64, height)
        y = main_lat[top:bottom]
        xx = 0.090 * warp_x[0](y) + 0.039 * warp_x[1](y)
        yy = y[:, None] + 0.101 * warp_y[0](y) + 0.035 * warp_y[1](y)
        shore = np.full(xx.shape, -5.0, dtype=np.float32)
        for dist_x, cy, rx, ry, c, s, reach in massivy:
            if y[-1] < cy - reach or y[0] > cy + reach:
                continue
            dx = xx + dist_x
            dy = yy - cy
            u = (c * dx + s * dy) / rx
            v = (c * dy - s * dx) / ry
            np.maximum(shore, 1 - u * u - v * v, out=shore)
        for noise, amp in detail:
            shore += amp * noise(y)

        dist = np.minimum(y - 0.06, 0.94 - y)[:, None]
        taper = 2.25 * (1 - np.clip(dist / 0.107, 0, 1)) ** 2
        land = (shore > taper) & (dist > 0)
        real_lat = lat[top:bottom]
        if north and real_lat[0] < POLAR_LIMIT:
            land |= _polar_land(lon, real_lat, poles[0])
        if south and real_lat[-1] > 1 - POLAR_LIMIT:
            land |= _polar_land(lon, real_lat, poles[1])
        result[top:bottom] = land
    return result


def maska(sid: str, width: int, *, north=False, south=False) -> np.ndarray:
    if width not in SIZES:
        raise ValueError("Недоступный размер карты")

    digest = blake2b(sid.encode("utf-8"), digest_size=16).digest()
    seed = int.from_bytes(digest, "little")
    # Ставим стык на океанском меридиане и держим его при смене размера или полюсов.
    chart = _raster(seed, 256)
    columns = chart.sum(axis=0)
    cut = sum(np.roll(columns, k) for k in range(-6, 7)).argmin()
    return _raster(seed, width, north, south, (int(cut) + 0.5) * 2 / len(columns))


def render_map(sid: str, width: int, *, north=False, south=False) -> tuple[bytes, bytes]:
    img = Image.fromarray(maska(sid, width, north=north, south=south))
    # В превью сглаживаем маску, не разворачивая большую карту в RGB.
    small_mask = img.point([0] + [255] * 255).resize((1280, 640), Image.Resampling.LANCZOS)
    preview = Image.new("RGB", small_mask.size, WATER)
    preview.paste(LAND, mask=small_mask)
    small = BytesIO()
    preview.save(small, "JPEG", quality=92, subsampling=0)

    img.putpalette(bytes((*WATER, *LAND)))
    full = BytesIO()
    img.save(full, "PNG", bits=1)
    return small.getvalue(), full.getvalue()
