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


def reki(seed, land, lakes, count=None):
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

    outlets = _ustya(order, parent, water, area, w, count)
    if not outlets:
        return []
    streams = []
    basin = [-1] * (h * w)
    for p in order:
        q = parent[p]
        mouth = p if water[q] else basin[q]
        basin[p] = mouth
        if mouth in outlets and area[p] >= outlets[mouth]:
            streams.append(p)
    upstream = [0] * (h * w)
    for p in streams:
        upstream[parent[p]] += 1

    paths = []
    for p in streams:
        if upstream[p] == 1:
            continue
        threshold = outlets[basin[p]]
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
            paths.append((p, q, _izgiby(np.asarray(xy), distance, rng), area[p] / threshold))
    return _soedinit(paths, upstream, area)


def _ustya(order, parent, water, area, w, count):
    h = len(water) // w
    depth = [0] * (w * h)
    for p in reversed(order):
        q = parent[p]
        depth[q] = max(depth[q], depth[p] + 1)
    minimum = 27 if count is None else 7
    mouths = sorted((p for p in order if water[parent[p]] and depth[p] >= 5 and area[p] >= minimum),
                    key=area.__getitem__, reverse=True)
    return {p: max(4, min(40, area[p] / 6)) for p in mouths[:32 if count is None else count]}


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

    t = np.linspace(0, end, max(7, int(end * 210)))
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


def _edinichnyi(v):
    return v / max(np.linalg.norm(v), 1e-8)


def _soedinit(paths, upstream, area):
    # Главное русло сохраняет направление по обе стороны слияния.
    into = {}
    out = {}
    for p, q, xy, _ in paths:
        if upstream[q] >= 2 and (q not in into or area[p] > into[q][0]):
            into[q] = (area[p], _edinichnyi(xy[-1] - xy[-min(4, len(xy))]))
        if upstream[p] >= 2:
            out[p] = _edinichnyi(xy[min(3, len(xy) - 1)] - xy[0])
    tangent = {}
    for p in into.keys() & out.keys():
        incoming, outgoing = into[p][1], out[p]
        tangent[p] = _edinichnyi(incoming + outgoing) if incoming @ outgoing > -.75 else outgoing

    joined = []
    for p, q, xy, flow in paths:
        length = np.r_[0, np.linalg.norm(np.diff(xy, axis=0), axis=1).cumsum()]
        arm = min(.006, length[-1] * .21)
        a, b = 1, len(xy) - 1
        start, end = xy[:1], xy[-1:]
        if p in tangent:
            a = np.searchsorted(length, arm, side="right")
            start = np.vstack((xy[0], xy[0] + tangent[p] * arm * .5))
        if q in tangent:
            b = np.searchsorted(length, length[-1] - arm)
            approach = _edinichnyi(xy[-1] - xy[-min(4, len(xy))])
            turn = tangent[q] if area[p] == into[q][0] else _edinichnyi(approach + 1.35 * tangent[q])
            end = np.vstack((xy[-1] - turn * arm * .5, xy[-1]))
        joined.append((np.vstack((start, xy[a:b], end)), flow))
    return joined


def _zakrugl(coords):
    # У каждой дуги совпадают касательные с соседними прямыми участками.
    keep = np.r_[True, np.linalg.norm(np.diff(coords, axis=0), axis=1) > 1e-8]
    coords = coords[keep]
    while len(coords) > 2:
        legs = np.diff(coords, axis=0)
        length = np.linalg.norm(legs, axis=1)
        ends = (legs[:-1] * legs[1:]).sum(axis=1) < -.75 * length[:-1] * length[1:]
        if not ends.any():
            break
        coords = coords[np.r_[True, ~ends, True]]
        coords = coords[np.r_[True, np.linalg.norm(np.diff(coords, axis=0), axis=1) > 1e-8]]
    if len(coords) < 3:
        return coords
    step = np.diff(coords, axis=0)
    lengths = np.linalg.norm(step, axis=1)
    d = .47 * np.minimum(lengths[:-1], lengths[1:])
    mids = coords[1:-1]
    a = mids - step[:-1] * (d / lengths[:-1])[:, None]
    b = mids + step[1:] * (d / lengths[1:])[:, None]
    t = np.linspace(0, 1, 16)[None, :, None]
    bends = (1 - t)**2 * a[:, None] + 2*t*(1-t)*mids[:, None] + t**2 * b[:, None]
    return np.vstack((coords[0], bends.reshape(-1, 2), coords[-1]))


def draw_rivers(mapa, paths, north, south, overview):
    img = Image.fromarray(mapa)
    h, w = mapa.shape
    draw = ImageDraw.Draw(img)
    for points, flow in paths:
        y = shirota(points[:, 1], north, south)
        xy = _zakrugl(np.column_stack((points[:, 0], y))) * h
        xy[:, 0] += (xy[0, 0] % w) - xy[0, 0]
        width = min(5, max(2 if overview else 1, round(w * .00021 * flow ** .30)))
        draw.line(list(map(tuple, xy)), fill=0, width=width, joint="curve")
        if xy[:, 0].min() < width:
            draw.line(list(map(tuple, xy + (w, 0))), fill=0, width=width, joint="curve")
        if xy[:, 0].max() > w - width:
            draw.line(list(map(tuple, xy - (w, 0))), fill=0, width=width, joint="curve")
    return np.asarray(img)
