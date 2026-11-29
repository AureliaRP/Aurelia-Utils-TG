from __future__ import annotations

from heapq import heapify, heappop, heappush

import numpy as np
from PIL import Image, ImageDraw

from map_coasts import shirota
from map_details import _rastoyanie


def _relief(rng, land, lakes, distance):
    depth = distance / 85
    h, w = land.shape
    height = np.zeros(land.shape, dtype=np.float32)
    for rows, cols, amp in ((7, 13, .56), (15, 29, .37), (31, 61, .16), (57, 113, .05)):
        tile = rng.random((rows, cols))
        pad = np.concatenate((tile[:, -1:], tile, tile[:, :1]), axis=1)
        field = Image.fromarray(pad.astype(np.float32))
        field = field.resize((w, h), Image.Resampling.BICUBIC, box=(1, 0, cols + 1, rows))
        height += np.asarray(field) * amp
    height = (depth ** .63) * (.51 + height) + height * .31
    height[lakes] *= .52
    return height.ravel().tolist()


def _sosedi(p, w, h):
    y, x = divmod(p, w)
    left, right = (x - 1) % w, (x + 1) % w
    base = y * w
    yield base + left
    yield base + right
    if y:
        yield base - w + x
        yield base - w + left
        yield base - w + right
    if y + 1 < h:
        yield base + w + x
        yield base + w + left
        yield base + w + right


def reki(seed, land, lakes):
    h, w = land.shape
    rng = np.random.default_rng(seed ^ 0x54B7)
    distance = _rastoyanie(land, 85)
    elev = _relief(rng, land, lakes, distance)
    coast = distance == 1
    water = (~land).ravel().tolist()
    # Priority-Flood раздает каждому участку сток в ближайшую открытую долину.
    parent = [-1] * (w * h)
    seen = water[:]
    heap = []
    for p in np.flatnonzero(coast):
        p = int(p)
        wet = [i for i in _sosedi(p, w, h) if water[i]]
        if wet:
            parent[p] = wet[int(rng.integers(len(wet)))]
            seen[p] = True
            heap.append((elev[p], p))
    heapify(heap)
    order = []
    while heap:
        z, p = heappop(heap)
        order.append(p)
        for q in _sosedi(p, w, h):
            if seen[q]:
                continue
            seen[q] = True
            parent[q] = p
            heappush(heap, (max(elev[q], z + .000045), q))

    area = [1.0] * (w * h)
    latitude = np.linspace(-1, 1, h)
    rain = (.74 + .33*np.exp(-(latitude/.26)**2) + .21*np.sin(3.6*latitude)**2).tolist()
    for p in reversed(order):
        area[p] += rain[p // w] - 1
        q = parent[p]
        area[q] += area[p]

    mouths = sorted((area[p] for p in order if water[parent[p]]), reverse=True)
    if not mouths:
        return []
    threshold = max(39, mouths[min(len(mouths) - 1, 25)] * .31)
    streams = [p for p in order if area[p] >= threshold]
    upstream = [0] * (h * w)
    for p in streams:
        upstream[parent[p]] += 1

    paths = []
    for p in streams:
        if upstream[p] == 1:
            continue
        xy = []
        q = p
        while True:
            y, x = divmod(q, w)
            xy.append(((x + .5) / h, (y + .5) / h))
            q = parent[q]
            if water[q] or upstream[q] != 1:
                y, x = divmod(q, w)
                xy.append(((x + .5) / h, (y + .5) / h))
                break
        if len(xy) > 2 or upstream[p] >= 2 or area[p] >= threshold * 1.6:
            paths.append((_izgiby(np.asarray(xy), distance, rng), area[p] / threshold))
    return paths


def _smooth(coords):
    for _ in range(2):
        a, b = coords[:-1], coords[1:]
        mids = np.stack((a * .75 + b * .25, a * .25 + b * .75), axis=1).reshape(-1, 2)
        coords = np.vstack((coords[0], mids, coords[-1]))
    return coords


def _izgiby(coords, distance, rng):
    coords[:, 0] = np.unwrap(coords[:, 0] * np.pi) / np.pi
    coords = _smooth(coords)
    length = np.r_[0, np.linalg.norm(np.diff(coords, axis=0), axis=1).cumsum()]
    end = length[-1]
    if end < .014:
        return coords

    t = np.linspace(0, end, max(9, int(end * 2600)))
    path = np.column_stack([np.interp(t, length, data) for data in coords.T])
    bends = rng.uniform(.009, .032, int(end / .009) + 1).cumsum()
    knots = np.r_[0, bends[bends < end], end]
    sign = rng.choice((-1, 1))
    values = rng.uniform(.22, 1, len(knots)) * (-1) ** np.arange(len(knots)) * sign
    values[[0, -1]] = 0
    i = np.minimum(np.searchsorted(knots, t, side="right") - 1, len(knots) - 2)
    f = (t - knots[i]) / (knots[i + 1] - knots[i])
    curve = values[i] + (values[i + 1] - values[i]) * f * f * (3 - 2*f)
    tangent = np.gradient(path, axis=0)
    normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
    normal /= np.maximum(np.linalg.norm(normal, axis=1)[:, None], 1e-7)
    h, w = distance.shape
    i = np.clip((path[:, 1] * h).astype(int), 0, h - 1)
    j = (path[:, 0] % 2 * h).astype(int) % w
    clearance = np.maximum(0, (distance[i, j].astype(float) - 1) / h) * .59
    amplitude = np.minimum(clearance, min(.0105, end * .137))
    return path + (curve * amplitude)[:, None] * normal


def draw_rivers(mapa, paths, north, south, overview):
    img = Image.fromarray(mapa)
    h, w = mapa.shape
    draw = ImageDraw.Draw(img)
    for points, flow in paths:
        if overview and flow < 1.22:
            continue
        y = shirota(points[:, 1], north, south)
        xy = np.column_stack((points[:, 0], y)) * h
        xy[:, 0] += (xy[0, 0] % w) - xy[0, 0]
        width = min(5, max(1, round(w * .00021 * flow ** .30)))
        draw.line(list(map(tuple, xy)), fill=0, width=width, joint="curve")
        if xy[:, 0].min() < width:
            draw.line(list(map(tuple, xy + (w, 0))), fill=0, width=width, joint="curve")
        if xy[:, 0].max() > w - width:
            draw.line(list(map(tuple, xy - (w, 0))), fill=0, width=width, joint="curve")
    return np.asarray(img)
