from __future__ import annotations

from collections import defaultdict
from math import floor

import numpy as np
from PIL import Image, ImageDraw

from map_coasts import zalit

RAZMAH_KONTURA = 1.55
PROLIV = .0048
POROG_OZER = 80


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
    for n, amp in ((2, .14), (3, .16), (5, .093), (8, .060), (13, .035),
                   (21, .025), (33, .012), (49, .007)):
        r += amp * np.sin(n * a + rng.uniform(0, 2 * np.pi))
    bay = (a - rng.uniform(0, 2 * np.pi) + np.pi) % (2 * np.pi) - np.pi
    r -= rng.uniform(.15, .39) * np.exp(-(bay / rng.uniform(.19, .45)) ** 2)
    u = rx * r * np.cos(a)
    v = rx * ratio * r * np.sin(a)
    c, s = np.cos(angle), np.sin(angle)
    return np.column_stack((x + c * u - s * v, y + s * u + c * v))


class Gruppa:
    def __init__(self, coast, margin, min_radius, basseiny=None):
        self.coast = coast
        self.height = coast.shape[0]
        self.margin = margin
        self.min_radius = min_radius
        self.basseiny = basseiny
        self.centers = []
        self.polygons = []
        self.cells = defaultdict(list)
        self.zones = []

    @staticmethod
    def _yacheiki(x, y, radius):
        r = RAZMAH_KONTURA * radius + PROLIV / 2
        for i in range(floor((x - r) * 32), floor((x + r) * 32) + 1):
            for j in range(floor((y - r) * 32), floor((y + r) * 32) + 1):
                yield i % 64, j

    def add(self, rng, x, y, size, angle, ratio):
        x %= 2
        if not .066 < y < .934:
            return False
        h = self.height
        free = (int(self.coast[int(y * h), int(x * h)]) - self.margin) / h
        radius = min(size, free / RAZMAH_KONTURA, min(y - .061, .939 - y) / RAZMAH_KONTURA)
        if radius < self.min_radius:
            return False
        cells = tuple(self._yacheiki(x, y, radius))
        for cell in cells:
            for cx, cy, r in self.cells.get(cell, ()):
                dx = (x - cx + 1) % 2 - 1
                if dx * dx + (y - cy) ** 2 < ((r + radius) * RAZMAH_KONTURA + PROLIV) ** 2:
                    return False
        center = (x, y, radius)
        for cell in cells:
            self.cells[cell].append(center)
        self.centers.append(center)
        self.polygons.append(_kontur(rng, x, y, radius, angle, ratio))
        return True


def _ozera(rng, land, z):
    dist = _rastoyanie(land, 51)
    spots = np.argwhere(dist >= 15)
    slope = np.hypot(*np.gradient(z))
    basseiny = .035 + np.exp(-3.6 * z - 24 * slope)
    group = Gruppa(dist, margin=3, min_radius=.0026, basseiny=basseiny)
    h = land.shape[0]
    if not len(spots):
        return group

    weights = basseiny[spots[:, 0], spots[:, 1]]
    weights /= weights.sum()
    systems = []
    for system in range(7):
        rift = system % 3 == 0
        for i in rng.choice(len(spots), size=16, p=weights):
            py, px = spots[i]
            x, y = (px + .5) / h, (py + .5) / h
            if any(((x - sx + 1) % 2 - 1) ** 2 + (y - sy) ** 2 < .145 ** 2 for sx, sy in systems):
                continue
            a = rng.uniform(0, 2 * np.pi)
            length = rng.uniform(.008, .018)
            ratio = rng.uniform(.24, .43) if rift else rng.uniform(.49, .85)
            if group.add(rng, x, y, length, a, ratio):
                break
        else:
            continue

        systems.append((x, y))
        group.zones.append((x, y, a, .095 if rift else .065, .026 if rift else .055))
        r = group.centers[-1][2]
        c, s = np.cos(a), np.sin(a)
        for _ in range(int(rng.integers(7, 14))):
            along = rng.normal(0, max(.039, r * 1.65))
            across = rng.normal(0, .014 if rift else .030)
            y1, x1 = y + s * along + c * across, x + c * along - s * across
            group.add(rng, x1, y1, rng.uniform(.0026, .008), a + rng.normal(0, .43),
                      rng.uniform(.25, .54) if rift else rng.uniform(.48, .86))
    return group


def _ostrova(rng, land):
    dist = _rastoyanie(~land, 60)
    shelf = np.argwhere((dist >= 4) & (dist <= 32))
    deep = np.argwhere(dist >= 50)
    group = Gruppa(dist, margin=2, min_radius=.0022)
    h = land.shape[0]
    if not len(shelf):
        return group

    for chain in range(12):
        sites = deep if chain >= 9 and len(deep) else shelf
        for i in rng.integers(len(sites), size=12):
            py, px = sites[i]
            x, y = (px + .5) / h, (py + .5) / h
            if .10 < y < .90 and all(
                ((x - zx + 1) % 2 - 1) ** 2 + (y - zy) ** 2 > .13 ** 2
                for zx, zy, *_ in group.zones
            ):
                break
        else:
            continue
        a = rng.uniform(0, 2 * np.pi)
        if chain < 9:
            dx = int(dist[py, (px + 4) % (2*h)]) - int(dist[py, (px - 4) % (2*h)])
            dy = int(dist[min(h - 1, py + 4), px]) - int(dist[max(0, py - 4), px])
            if dx or dy:
                a = np.arctan2(dx, -dy) + rng.uniform(-.65, .65)
        c, s = np.cos(a), np.sin(a)
        span = rng.uniform(.070, .195)
        bend = rng.uniform(-.12, .12)
        scale = rng.uniform(.011, .022) if chain < 9 else rng.uniform(.008, .017)
        group.add(rng, x, y, scale * rng.uniform(.55, .91), a, rng.uniform(.42, .79))
        for t in np.linspace(-1, 1, int(rng.integers(15, 25))):
            along = t * span + rng.normal(0, .008)
            across = t * t * bend + rng.normal(0, .013)
            length = min(.022, rng.uniform(.08, 1) ** 2.3 * scale * (1 - .63 * abs(t)) + .0022)
            x1, y1 = x + c * along - s * across, y + s * along + c * across
            group.add(rng, x1, y1, length, a + rng.normal(0, .67), rng.uniform(.39, .96))
        for t in (-.68, .10, .68):
            along, across = t * span, t * t * bend
            group.zones.append((x + c * along - s * across, y + s * along + c * across, a, .080, .031))
    return group


def _vesa(group, spots, background):
    xy = (spots.astype(float) + .5) / group.height
    weights = np.full(len(spots), background)
    for x, y, a, length, breadth in group.zones:
        dx = (xy[:, 1] - x + 1) % 2 - 1
        dy = xy[:, 0] - y
        c, s = np.cos(a), np.sin(a)
        along = (dx * c + dy * s) / length
        across = (dy * c - dx * s) / breadth
        weights += np.exp(-2 * (along * along + across * across))
    if group.basseiny is not None:
        weights *= group.basseiny[spots[:, 0], spots[:, 1]]
    return weights / weights.sum()


def _dopolnit(rng, group, count, max_clearance, size, ratio, *, dense=False, background=.0015):
    ostalos = count - len(group.polygons)
    if ostalos <= 0:
        return
    lo = group.margin + (2 if dense else 3)
    spots = np.argwhere((group.coast >= lo) & (group.coast <= max_clearance))
    if not len(spots):
        return

    h = group.height
    weights = _vesa(group, spots, background) if group.zones or group.basseiny is not None else None
    picks = rng.choice(len(spots), size=ostalos * 52, p=weights)
    if dense:
        picks = np.r_[picks, rng.permutation(len(spots))]
    for i in picks:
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
        indices = sorted(range(len(polys)), key=lambda i: group.centers[i][2], reverse=True)
        return [polys[i] for i in indices[:count]]

    _dopolnit(rng, group, min(count, normal_count), max_clearance, size, ratio)
    if count > normal_count:
        group.min_radius = small_size[0]
        _dopolnit(rng, group, count, max_clearance, small_size, (.72, .96), dense=True)
    return polys


def _ozernye_polya(rng, group, count):
    # Чередуем вытянутые долины с рассыпанными по окрестностям небольшими озерами.
    todo = count - len(group.polygons)
    if todo <= 0:
        return
    h = group.height
    cells = np.argwhere(group.coast >= 8)
    spots = (cells + .5) / h
    fields = min(29, max(3, todo // 16))
    centers = [(x, y) for x, y, *_ in group.zones]
    group.min_radius = .00162
    if len(spots):
        weights = group.basseiny[cells[:, 0], cells[:, 1]]
        weights /= weights.sum()
        for field in range(fields):
            for y, x in spots[rng.choice(len(spots), size=20, p=weights)]:
                if all(((x - cx + 1) % 2 - 1) ** 2 + (y - cy) ** 2 > .080**2 for cx, cy in centers):
                    break
            else:
                continue
            centers.append((x, y))

            valley = field % 3 == 0
            a = rng.uniform(0, 2 * np.pi)
            long = rng.uniform(.033, .081)
            wide = rng.uniform(.005, .013) if valley else rng.uniform(.017, .038)
            bend = rng.uniform(-.035, .035)
            c, s = np.cos(a), np.sin(a)
            target = max(2, round(.62 * todo / fields * rng.uniform(.53, 1.45)))
            for _ in range(target * 9):
                u = rng.uniform(-1, 1)
                along, across = u * long, u * u * bend + rng.normal(0, wide)
                ratio = rng.uniform(.33, .64) if valley else rng.uniform(.62, .94)
                size = .00178 + .0071 * rng.beta(.85, 3.4)
                angle = a + np.arctan2(2 * u * bend, long) + rng.normal(0, .31 if valley else .95)
                if group.add(rng, x + c * along - s * across, y + s * along + c * across, size, angle, ratio):
                    target -= 1
                    if target == 0 or len(group.polygons) == count:
                        break
            if len(group.polygons) == count:
                return

    _dopolnit(rng, group, count, 51, (.00162, .0036), (.62, .98), dense=True, background=.36)


def details(seed, chart, z, *, islands=None, lakes=None):
    rng = np.random.default_rng(seed)
    land = chart.astype(bool)
    ostrova = _ostrova(rng, land)
    ozera = _ozera(rng, land, z)
    oz_rng = np.random.default_rng(seed ^ 142)
    oz_count = min(lakes, POROG_OZER) if lakes is not None else None
    oz = _kolichestvo(oz_rng, ozera, oz_count, 51, (.0026, .008), (.48, .85), 45, (.00162, .00245))
    if lakes is not None and lakes > POROG_OZER:
        _ozernye_polya(oz_rng, ozera, lakes)
        oz = ozera.polygons[:lakes]
    return (
        _kolichestvo(np.random.default_rng(seed ^ 37), ostrova, islands, 60,
                     (.0022, .009), (.54, .94), 120, (.00162, .00245)),
        oz,
    )


def draw_details(img, islands, lakes, meridian, north, south):
    draw = ImageDraw.Draw(img)
    for group, value in ((islands, 1), (lakes, 0)):
        for poly in group:
            zalit(draw, poly, img.width, meridian, value, north, south)


def add_details(mapa, islands, lakes, meridian, north, south):
    img = Image.fromarray(mapa)
    draw_details(img, islands, lakes, meridian, north, south)
    return np.array(img)
