from __future__ import annotations

from collections import defaultdict
from math import floor

import numpy as np
from PIL import Image, ImageDraw


def _rastoyanie(mask, limit):
    """Считаем защитный отступ от берега на обзорной сетке, со стыком по X."""
    dist = np.zeros(mask.shape, dtype=np.uint8)
    active = mask.copy()
    for _ in range(limit):
        dist += active
        vertical = active.copy()
        vertical[1:] &= active[:-1]
        vertical[:-1] &= active[1:]
        vertical[[0, -1]] = False
        active = vertical & np.roll(vertical, 1, axis=1) & np.roll(vertical, -1, axis=1)
    return dist


def _kontur(rng, x, y, rx, angle, ratio):
    a = np.linspace(0, 2 * np.pi, 128, endpoint=False)
    r = np.ones_like(a)
    for n, amp in ((2, .14), (3, .15), (5, .10), (8, .067), (13, .039),
                   (21, .023), (33, .013), (49, .007)):
        r += amp * np.sin(n * a + rng.uniform(0, 2 * np.pi))
    u = rx * r * np.cos(a)
    v = rx * ratio * r * np.sin(a)
    c, s = np.cos(angle), np.sin(angle)
    return np.column_stack((x + c * u - s * v, y + s * u + c * v))


class Gruppa:
    def __init__(self, coast, margin, min_radius):
        self.coast = coast
        self.height = coast.shape[0]
        self.margin = margin
        self.min_radius = min_radius
        self.centers = []
        self.polygons = []
        self.cells = defaultdict(list)

    @staticmethod
    def _yacheiki(x, y, radius):
        r = 1.23 * radius
        for i in range(floor((x - r) * 32), floor((x + r) * 32) + 1):
            for j in range(floor((y - r) * 32), floor((y + r) * 32) + 1):
                yield i % 64, j

    def add(self, rng, x, y, size, angle, ratio):
        x %= 2
        if not .066 < y < .934:
            return False
        h = self.height
        free = (int(self.coast[int(y * h), int(x * h)]) - self.margin) / h
        radius = min(size, free / 1.55, min(y - .061, .939 - y) / 1.55)
        if radius < self.min_radius:
            return False
        cells = tuple(self._yacheiki(x, y, radius))
        for cell in cells:
            for cx, cy, r in self.cells.get(cell, ()):
                dx = (x - cx + 1) % 2 - 1
                if dx * dx + (y - cy) ** 2 < ((r + radius) * 1.23) ** 2:
                    return False
        center = (x, y, radius)
        for cell in cells:
            self.cells[cell].append(center)
        self.centers.append(center)
        self.polygons.append(_kontur(rng, x, y, radius, angle, ratio))
        return True


def _ozera(rng, land):
    dist = _rastoyanie(land, 51)
    spots = np.argwhere(dist >= 15)
    group = Gruppa(dist, margin=4, min_radius=.0044)
    h = land.shape[0]
    if not len(spots):
        return group

    systems = []
    for system in range(6):
        rift = system % 3 == 0
        for i in rng.integers(len(spots), size=16):
            py, px = spots[i]
            x, y = (px + .5) / h, (py + .5) / h
            if any(((x - sx + 1) % 2 - 1) ** 2 + (y - sy) ** 2 < .145 ** 2 for sx, sy in systems):
                continue
            a = rng.uniform(0, 2 * np.pi)
            length = rng.uniform(.037, .083)
            ratio = rng.uniform(.24, .43) if rift else rng.uniform(.49, .85)
            if group.add(rng, x, y, length, a, ratio):
                break
        else:
            continue

        systems.append((x, y))
        r = group.centers[-1][2]
        c, s = np.cos(a), np.sin(a)
        for _ in range(int(rng.integers(10, 18))):
            along = rng.normal(0, max(.039, r * 1.65))
            across = rng.normal(0, .014 if rift else .030)
            y1, x1 = y + s * along + c * across, x + c * along - s * across
            group.add(rng, x1, y1, rng.uniform(.0045, .021), a + rng.normal(0, .44), rng.uniform(.33, .91))
    return group


def _ostrova(rng, land):
    dist = _rastoyanie(~land, 60)
    shelf = np.argwhere((dist >= 4) & (dist <= 53))
    group = Gruppa(dist, margin=2, min_radius=.0028)
    h = land.shape[0]
    if not len(shelf):
        return group

    for _ in range(10):
        py, px = shelf[rng.integers(len(shelf))]
        x, y = (px + .5) / h, (py + .5) / h
        a = rng.uniform(0, 2 * np.pi)
        c, s = np.cos(a), np.sin(a)
        span = rng.uniform(.07, .175)
        bend = rng.uniform(-.09, .09)
        for t in np.linspace(-1, 1, int(rng.integers(15, 25))):
            along = t * span + rng.normal(0, .008)
            across = t * t * bend + rng.normal(0, .017)
            length = rng.uniform(.065, 1) ** 2 * .035 + .003
            group.add(rng, x + c * along - s * across, y + s * along + c * across,
                      length, a + rng.normal(0, .72), rng.uniform(.40, .96))
    return group


def _dopolnit(rng, group, count, max_clearance, size, ratio):
    ostalos = count - len(group.polygons)
    if ostalos <= 0:
        return
    lo = group.margin + 3
    spots = np.argwhere((group.coast >= lo) & (group.coast <= max_clearance))
    if not len(spots):
        return

    h = group.height
    for i in rng.integers(len(spots), size=ostalos * 40):
        y, x = spots[i]
        group.add(rng, (x + .5) / h, (y + .5) / h,
                  rng.uniform(*size), rng.uniform(0, 2 * np.pi), rng.uniform(*ratio))
        if len(group.polygons) == count:
            break


def _kolichestvo(rng, group, count, max_clearance, size, ratio, normal_count, small_size):
    polys = group.polygons
    if count is None:
        return polys
    if count <= len(polys):
        if count == 0:
            return []
        step = len(polys) / count
        return [polys[int((i + .5) * step)] for i in range(count)]

    _dopolnit(rng, group, min(count, normal_count), max_clearance, size, ratio)
    if count > normal_count:
        group.min_radius = small_size[0]
        _dopolnit(rng, group, count, max_clearance, small_size, (.58, .96))
    return polys


def details(seed, chart, *, islands=None, lakes=None):
    rng = np.random.default_rng(seed)
    land = chart.astype(bool)
    ostrova = _ostrova(rng, land)
    ozera = _ozera(rng, land)
    return (
        _kolichestvo(np.random.default_rng(seed ^ 37), ostrova, islands, 53,
                     (.003, .023), (.4, .92), 160, (.0028, .007)),
        _kolichestvo(np.random.default_rng(seed ^ 142), ozera, lakes, 51,
                     (.005, .015), (.28, .80), 70, (.0028, .0055)),
    )


def add_details(mapa, islands, lakes, meridian, north_fit, south_fit):
    img = Image.fromarray(mapa)
    draw = ImageDraw.Draw(img)
    h, w = mapa.shape
    for group, value in ((islands, 1), (lakes, 0)):
        for poly in group:
            x, y = poly.T
            x = (x - meridian) * h
            y = (.5 + (y - .5) * np.where(y < .5, north_fit, south_fit)) * h
            # Повторяем контур за стыком долгот, если он пересекает край.
            x += (x[0] % w) - x[0]
            draw.polygon(list(zip(x, y)), fill=value)
            if x.min() < 0:
                draw.polygon(list(zip(x + w, y)), fill=value)
            if x.max() >= w:
                draw.polygon(list(zip(x - w, y)), fill=value)
    return np.array(img)
